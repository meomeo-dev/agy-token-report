"""Deterministic source fingerprint to model selection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Tuple

from src.models import ModelProjectionVersions

from .fingerprint import SourceFingerprint
from .registry import ModelRegistry, RuleAssessment, RuleMatch


SELECTION_STATUSES = (
    "matched",
    "ambiguous",
    "unknown",
    "incompatible",
    "fallback",
)


@dataclass(frozen=True)
class ModelSelection:
    """Explainable model selection safe to attach to an event envelope."""

    status: str
    registry_revision: str
    model_id: Optional[str] = None
    model_versions: ModelProjectionVersions = field(
        default_factory=ModelProjectionVersions
    )
    match_level: str = "none"
    confidence: float = 0.0
    matched_evidence: Tuple[str, ...] = ()
    missing_evidence: Tuple[str, ...] = ()
    conflicting_evidence: Tuple[str, ...] = ()
    candidate_model_ids: Tuple[str, ...] = ()
    source_fingerprint_digest: str = ""

    def __post_init__(self) -> None:
        if self.status not in SELECTION_STATUSES:
            raise ValueError("unknown model selection status: %s" % self.status)
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")


class ModelSelector:
    """Select a model without inspecting vendor release versions."""

    def __init__(self, registry: ModelRegistry) -> None:
        self.registry = registry

    def select(
        self,
        fingerprint: SourceFingerprint,
        *,
        allow_fallback: bool = False,
    ) -> ModelSelection:
        assessments = []
        for rule in self.registry.models:
            assessment = rule.assess(fingerprint)
            if assessment is not None:
                assessments.append((rule, assessment))

        candidates = [
            (rule, assessment.match)
            for rule, assessment in assessments
            if assessment.status == "matched" and not rule.fallback
        ]

        if not candidates:
            incompatible = [
                (rule, assessment)
                for rule, assessment in assessments
                if assessment.status == "incompatible"
            ]
            if incompatible:
                rule, assessment = self._rank_diagnostics(incompatible)[0]
                return ModelSelection(
                    status="incompatible",
                    registry_revision=self.registry.registry_revision,
                    model_id=rule.model_id,
                    conflicting_evidence=assessment.conflicts,
                    missing_evidence=assessment.missing,
                    candidate_model_ids=tuple(item.model_id for item, _ in incompatible),
                    source_fingerprint_digest=fingerprint.digest,
                )

            if allow_fallback:
                fallback_candidates = [
                    (rule, assessment.match)
                    for rule, assessment in assessments
                    if rule.fallback and assessment.status == "matched"
                ]
                if fallback_candidates:
                    rule, match = self._rank_matches(fallback_candidates)[0]
                    return ModelSelection(
                        status="fallback",
                        registry_revision=self.registry.registry_revision,
                        model_id=rule.model_id,
                        model_versions=rule.projection,
                        match_level=match.match_level,
                        confidence=min(rule.fallback_confidence, 1.0),
                        matched_evidence=match.evidence,
                        candidate_model_ids=tuple(
                            item.model_id for item, _ in fallback_candidates
                        ),
                        source_fingerprint_digest=fingerprint.digest,
                    )

            missing = sorted(
                {
                    evidence
                    for _, assessment in assessments
                    for evidence in assessment.missing
                }
            )
            return ModelSelection(
                status="unknown",
                registry_revision=self.registry.registry_revision,
                missing_evidence=tuple(missing),
                source_fingerprint_digest=fingerprint.digest,
            )

        ranked = self._rank_matches(candidates)
        top_rule, top_match = ranked[0]
        tied = [
            rule
            for rule, match in ranked
            if rule.priority == top_rule.priority
            and match.specificity == top_match.specificity
        ]
        candidate_ids = tuple(rule.model_id for rule, _ in ranked)
        if len(tied) > 1:
            return ModelSelection(
                status="ambiguous",
                registry_revision=self.registry.registry_revision,
                match_level=top_match.match_level,
                confidence=0.0,
                candidate_model_ids=candidate_ids,
                source_fingerprint_digest=fingerprint.digest,
            )

        confidence = 1.0 if top_match.match_level == "schema_digest" else 0.9
        return ModelSelection(
            status="matched",
            registry_revision=self.registry.registry_revision,
            model_id=top_rule.model_id,
            model_versions=top_rule.projection,
            match_level=top_match.match_level,
            confidence=confidence,
            matched_evidence=top_match.evidence,
            candidate_model_ids=candidate_ids,
            source_fingerprint_digest=fingerprint.digest,
        )

    @staticmethod
    def _rank_matches(candidates):
        return sorted(
            candidates,
            key=lambda item: (-item[0].priority, -item[1].specificity, item[0].model_id),
        )

    @staticmethod
    def _rank_diagnostics(candidates):
        return sorted(
            candidates,
            key=lambda item: (-item[0].priority, item[0].model_id),
        )
