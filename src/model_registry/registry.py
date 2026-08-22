"""Versioned model registry and structural matching rules."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Tuple

from src.models import ModelProjectionVersions

from .fingerprint import SourceFingerprint


@dataclass(frozen=True)
class FieldRequirement:
    path: str
    type_name: Optional[str] = None
    allowed_values: Tuple[str, ...] = ()
    unit: Optional[str] = None

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "FieldRequirement":
        values = data.get("in", ())
        if isinstance(values, str):
            values = (values,)
        return cls(
            path=str(data["field"]),
            type_name=data.get("type"),
            allowed_values=tuple(str(value) for value in values),
            unit=data.get("unit"),
        )

    def matches(self, fingerprint: SourceFingerprint) -> bool:
        if self.type_name and fingerprint.field_type(self.path) != self.type_name:
            return False
        if not fingerprint.has_field(self.path):
            return False
        if self.allowed_values:
            observed = set(fingerprint.values_for(self.path))
            if not observed.intersection(self.allowed_values):
                return False
        if self.unit and fingerprint.timestamp_unit != self.unit:
            return False
        return True

    def evidence(self) -> str:
        parts = [self.path]
        if self.type_name:
            parts.append(self.type_name)
        if self.allowed_values:
            parts.append("in=" + ",".join(self.allowed_values))
        if self.unit:
            parts.append("unit=" + self.unit)
        return ": ".join(parts[:2]) + (" (" + ", ".join(parts[2:]) + ")" if len(parts) > 2 else "")


@dataclass(frozen=True)
class RuleMatch:
    match_level: str
    specificity: int
    evidence: Tuple[str, ...]


@dataclass(frozen=True)
class RuleAssessment:
    """Structural assessment of one applicable rule.

    ``missing`` means the bounded probe did not provide enough evidence yet;
    ``conflicts`` means it provided evidence that contradicts the rule.  The
    selector uses this distinction to avoid guessing on schema drift.
    """

    status: str
    match: Optional[RuleMatch] = None
    missing: Tuple[str, ...] = ()
    conflicts: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelRule:
    model_id: str
    tool: str
    source_kind: str
    priority: int
    required: Tuple[FieldRequirement, ...]
    forbidden: Tuple[FieldRequirement, ...]
    schema_digest: Optional[str]
    projection: ModelProjectionVersions
    status: str = "active"
    fallback: bool = False
    fallback_confidence: float = 0.2

    def __post_init__(self) -> None:
        if not 0.0 <= self.fallback_confidence <= 1.0:
            raise ValueError("fallback_confidence must be between 0 and 1")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "ModelRule":
        match = data.get("match", {})
        return cls(
            model_id=str(data["model_id"]),
            tool=str(data["tool"]),
            source_kind=str(data["source_kind"]),
            priority=int(data.get("priority", 0)),
            required=tuple(
                FieldRequirement.from_mapping(item)
                for item in match.get("all", ())
            ),
            forbidden=tuple(
                FieldRequirement.from_mapping(item)
                for item in match.get("forbids", ())
            ),
            schema_digest=match.get("schema_digest"),
            projection=ModelProjectionVersions(**data["projection"]),
            status=str(data.get("status", "active")),
            fallback=bool(data.get("fallback", False)),
            fallback_confidence=float(data.get("fallback_confidence", 0.2)),
        )

    def assess(self, fingerprint: SourceFingerprint) -> Optional[RuleAssessment]:
        """Assess this rule without treating missing evidence as a conflict."""

        if self.status != "active" or self.tool != fingerprint.tool_family:
            return None
        if self.source_kind != fingerprint.source_kind:
            return None

        missing = []
        conflicts = []
        if self.schema_digest and self.schema_digest != fingerprint.digest:
            conflicts.append("schema_digest: expected %s" % self.schema_digest)

        for requirement in self.required:
            if not fingerprint.has_field(requirement.path):
                missing.append(requirement.evidence())
                continue
            observed_type = fingerprint.field_type(requirement.path)
            if requirement.type_name and observed_type is None:
                missing.append(requirement.evidence())
                continue
            if requirement.type_name and observed_type != requirement.type_name:
                conflicts.append(
                    "%s: expected type %s, observed %s"
                    % (requirement.path, requirement.type_name, observed_type)
                )
                continue
            if requirement.allowed_values:
                observed_values = fingerprint.values_for(requirement.path)
                if not observed_values:
                    missing.append(requirement.evidence())
                elif not set(observed_values).intersection(requirement.allowed_values):
                    conflicts.append(
                        "%s: observed value is outside the allowed structural enum"
                        % requirement.path
                    )
            if requirement.unit:
                if fingerprint.timestamp_unit == "unknown":
                    missing.append(requirement.evidence())
                elif fingerprint.timestamp_unit != requirement.unit:
                    conflicts.append(
                        "%s: expected unit %s, observed %s"
                        % (
                            requirement.path,
                            requirement.unit,
                            fingerprint.timestamp_unit,
                        )
                    )

        for requirement in self.forbidden:
            if requirement.matches(fingerprint):
                conflicts.append("forbidden " + requirement.evidence())

        if conflicts:
            return RuleAssessment(
                status="incompatible",
                missing=tuple(sorted(set(missing))),
                conflicts=tuple(sorted(set(conflicts))),
            )
        if missing:
            return RuleAssessment(status="unknown", missing=tuple(sorted(set(missing))))

        level = "schema_digest" if self.schema_digest else "field_signature"
        specificity = len(self.required) + len(self.forbidden)
        if self.schema_digest:
            specificity += 1000
        evidence = tuple(item.evidence() for item in self.required)
        return RuleAssessment(
            status="matched",
            match=RuleMatch(level, specificity, evidence),
        )

    def match(self, fingerprint: SourceFingerprint) -> Optional[RuleMatch]:
        """Backward-compatible match API for callers that only need a match."""

        assessment = self.assess(fingerprint)
        if assessment is None or assessment.status != "matched":
            return None
        return assessment.match


@dataclass(frozen=True)
class ModelRegistry:
    registry_revision: str
    models: Tuple[ModelRule, ...]

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "ModelRegistry":
        return cls(
            registry_revision=str(data["registry_revision"]),
            models=tuple(ModelRule.from_mapping(item) for item in data.get("models", ())),
        )

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "ModelRegistry":
        registry_path = path or Path(__file__).with_name("registry.yaml")
        with registry_path.open("r", encoding="utf-8") as handle:
            # registry.yaml is deliberately JSON-compatible YAML so the runtime
            # remains standard-library-only and does not add a parser dependency.
            return cls.from_mapping(json.load(handle))
