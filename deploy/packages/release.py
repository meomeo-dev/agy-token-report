#!/usr/bin/env python3
"""Build and verify release artifacts without embedding credentials."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


PROJECT_NAME = "agy-token-report"
PACKAGE_PREFIX = "agy_token_report-"
SPDX_VERSION = "SPDX-2.3"
PROVENANCE_TYPE = "https://slsa.dev/provenance/v1"
CHECKSUM_NAME = "SHA256SUMS"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="agy-release")
    subparsers = parser.add_subparsers(dest="command", required=True)
    build = subparsers.add_parser("build")
    build.add_argument("--source-dir", type=Path, default=Path("."))
    build.add_argument("--output-dir", type=Path, default=Path("dist"))
    build.add_argument("--python", default=sys.executable)
    verify = subparsers.add_parser("verify")
    verify.add_argument("--artifact-dir", type=Path, default=Path("dist"))
    args = parser.parse_args(argv)
    if args.command == "build":
        build_release(args.source_dir, args.output_dir, args.python)
        return 0
    verify_release(args.artifact_dir)
    return 0


def build_release(source_dir: Path, output_dir: Path, python_executable: str) -> None:
    source_dir = source_dir.expanduser().resolve()
    output_dir = output_dir.expanduser().resolve()
    if not (source_dir / "pyproject.toml").is_file():
        raise SystemExit("pyproject.toml is missing")
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".agy-release-", dir=str(output_dir)
    ) as temporary_directory:
        staging_dir = Path(temporary_directory)
        command = [
            python_executable,
            "-m",
            "build",
            "--sdist",
            "--wheel",
            "--outdir",
            str(staging_dir),
            str(source_dir),
        ]
        subprocess.run(command, check=True)
        artifacts = _artifact_paths(staging_dir)
        _require_artifact_pair(artifacts)
        versions = {_artifact_version(path) for path in artifacts}
        if len(versions) != 1:
            raise SystemExit("wheel and sdist versions do not match")
        version = versions.pop()
        sbom_path = staging_dir / (
            PROJECT_NAME + "-" + version + ".sbom.spdx.json"
        )
        provenance_path = staging_dir / (
            PROJECT_NAME + "-" + version + ".provenance.json"
        )
        _write_json(sbom_path, _build_sbom(source_dir, version, artifacts))
        _write_json(
            provenance_path,
            _build_provenance(source_dir, artifacts, sbom_path),
        )
        checksum_paths = artifacts + (sbom_path, provenance_path)
        checksum_path = staging_dir / CHECKSUM_NAME
        checksum_path.write_text(
            "".join(
                "%s  %s\n" % (_sha256(path), path.name)
                for path in checksum_paths
            ),
            encoding="ascii",
        )
        verify_release(staging_dir)
        _replace_release_outputs(staging_dir, output_dir)


def verify_release(artifact_dir: Path) -> None:
    artifact_dir = artifact_dir.expanduser().resolve()
    checksum_path = artifact_dir / CHECKSUM_NAME
    if not checksum_path.is_file():
        raise SystemExit("SHA256SUMS is missing")
    entries = _read_checksums(checksum_path)
    expected_artifacts = _artifact_paths(artifact_dir)
    _require_artifact_pair(expected_artifacts)
    expected_names = {path.name for path in expected_artifacts}
    metadata_paths = _metadata_paths(artifact_dir)
    if len(metadata_paths) != 2:
        raise SystemExit("release metadata count is invalid")
    sbom_paths = tuple(
        path for path in metadata_paths if path.name.endswith(".sbom.spdx.json")
    )
    provenance_paths = tuple(
        path for path in metadata_paths if path.name.endswith(".provenance.json")
    )
    if len(sbom_paths) != 1 or len(provenance_paths) != 1:
        raise SystemExit("release metadata count is invalid")
    expected_names.update(path.name for path in metadata_paths)
    if set(entries) != expected_names:
        raise SystemExit("checksum manifest does not match release contents")
    for name, expected in entries.items():
        path = artifact_dir / name
        if not path.is_file() or _sha256(path) != expected:
            raise SystemExit("artifact checksum mismatch: " + name)
    versions = {_artifact_version(path) for path in expected_artifacts}
    if len(versions) != 1:
        raise SystemExit("wheel and sdist versions do not match")
    version = versions.pop()
    expected_sbom_name = PROJECT_NAME + "-" + version + ".sbom.spdx.json"
    expected_provenance_name = PROJECT_NAME + "-" + version + ".provenance.json"
    if sbom_paths[0].name != expected_sbom_name:
        raise SystemExit("SBOM version does not match release artifacts")
    if provenance_paths[0].name != expected_provenance_name:
        raise SystemExit("provenance version does not match release artifacts")
    sbom = json.loads(sbom_paths[0].read_text(encoding="utf-8"))
    if sbom.get("spdxVersion") != SPDX_VERSION:
        raise SystemExit("unsupported SBOM version")
    artifact_digests = sbom.get("artifactDigests")
    expected_digests = {
        path.name: _sha256(path) for path in expected_artifacts
    }
    if artifact_digests != expected_digests:
        raise SystemExit("SBOM artifact digest mismatch")
    provenance = json.loads(provenance_paths[0].read_text(encoding="utf-8"))
    if provenance.get("predicateType") != PROVENANCE_TYPE:
        raise SystemExit("unsupported provenance type")
    subjects = provenance.get("subject")
    if not isinstance(subjects, list):
        raise SystemExit("provenance subjects are missing")
    subject_digests = {}
    for item in subjects:
        if not isinstance(item, Mapping):
            raise SystemExit("provenance subject is invalid")
        name = item.get("name")
        digest = item.get("digest")
        if not isinstance(name, str) or not isinstance(digest, Mapping):
            raise SystemExit("provenance subject is invalid")
        value = digest.get("sha256")
        if not isinstance(value, str):
            raise SystemExit("provenance subject digest is invalid")
        if name in subject_digests:
            raise SystemExit("provenance subject is duplicated")
        subject_digests[name] = value
    if subject_digests != expected_digests:
        raise SystemExit("provenance subject mismatch")
    predicate = provenance.get("predicate")
    sbom_digest = (
        predicate.get("sbom", {}).get("sha256")
        if isinstance(predicate, Mapping)
        and isinstance(predicate.get("sbom"), Mapping)
        else None
    )
    if sbom_digest != _sha256(sbom_paths[0]):
        raise SystemExit("provenance SBOM digest mismatch")


def _artifact_paths(directory: Path) -> Tuple[Path, ...]:
    return tuple(
        sorted(
            path
            for path in directory.iterdir()
            if path.is_file()
            and path.name.startswith(PACKAGE_PREFIX)
            and (path.suffix == ".whl" or path.name.endswith(".tar.gz"))
        )
    )


def _metadata_paths(directory: Path) -> Tuple[Path, ...]:
    return tuple(
        sorted(
            path
            for path in directory.iterdir()
            if path.is_file()
            and path.name.startswith(PROJECT_NAME + "-")
            and (
                path.name.endswith(".sbom.spdx.json")
                or path.name.endswith(".provenance.json")
            )
        )
    )


def _require_artifact_pair(artifacts: Sequence[Path]) -> None:
    wheels = tuple(path for path in artifacts if path.suffix == ".whl")
    sdists = tuple(path for path in artifacts if path.name.endswith(".tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise SystemExit("release must contain exactly one wheel and one sdist")


def _replace_release_outputs(staging_dir: Path, output_dir: Path) -> None:
    for path in _artifact_paths(output_dir) + _metadata_paths(output_dir):
        path.unlink()
    checksum_path = output_dir / CHECKSUM_NAME
    if checksum_path.exists():
        checksum_path.unlink()
    managed_paths = _artifact_paths(staging_dir) + _metadata_paths(staging_dir)
    managed_paths += (staging_dir / CHECKSUM_NAME,)
    for path in managed_paths:
        shutil.copy2(path, output_dir / path.name)


def _build_sbom(source_dir: Path, version: str, artifacts: Sequence[Path]) -> Mapping[str, Any]:
    dependencies = _project_dependencies(source_dir)
    packages = [
        {
            "SPDXID": "SPDXRef-Package",
            "name": PROJECT_NAME,
            "versionInfo": version,
            "downloadLocation": "NOASSERTION",
            "filesAnalyzed": False,
            "licenseConcluded": "MIT",
            "licenseDeclared": "MIT",
        }
    ]
    relationships = []
    for index, dependency in enumerate(dependencies, start=1):
        dependency_name = _dependency_name(dependency)
        package_id = "SPDXRef-Dependency-%d" % index
        packages.append(
            {
                "SPDXID": package_id,
                "name": dependency_name,
                "versionInfo": dependency,
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "NOASSERTION",
                "licenseDeclared": "NOASSERTION",
            }
        )
        relationships.append(
            {
                "spdxElementId": "SPDXRef-Package",
                "relationshipType": "DEPENDS_ON",
                "relatedSpdxElement": package_id,
            }
        )
    return {
        "spdxVersion": SPDX_VERSION,
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": PROJECT_NAME + "-" + version,
        "documentNamespace": "https://meomeo-dev.github.io/agy-token-report/spdx/" + version,
        "creationInfo": {
            "created": _now(),
            "creators": ["Tool: agy-release-builder"],
        },
        "packages": packages,
        "relationships": relationships,
        "externalDocumentRefs": [],
        "artifactDigests": {path.name: _sha256(path) for path in artifacts},
    }


def _build_provenance(
    source_dir: Path,
    artifacts: Sequence[Path],
    sbom_path: Path,
) -> Mapping[str, Any]:
    commit = _git_output(source_dir, "rev-parse", "HEAD")
    dirty_digest = _git_diff_digest(source_dir)
    materials = []
    if commit:
        materials.append({"uri": "git:" + commit, "digest": {"sha1": commit}})
    if dirty_digest:
        materials.append(
            {
                "uri": "git-working-tree-diff",
                "digest": {"sha256": dirty_digest},
            }
        )
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [
            {"name": path.name, "digest": {"sha256": _sha256(path)}}
            for path in artifacts
        ],
        "predicateType": PROVENANCE_TYPE,
        "predicate": {
            "buildDefinition": {
                "buildType": "https://meomeo-dev.github.io/agy-token-report/python-package",
                "externalParameters": {
                    "project": PROJECT_NAME,
                    "python": sys.version.split()[0],
                },
                "resolvedDependencies": materials,
            },
            "runDetails": {
                "builder": {"id": "local://agy-release-builder"},
                "metadata": {
                    "invocationId": hashlib.sha256(os.urandom(32)).hexdigest(),
                    "startedOn": _now(),
                    "finishedOn": _now(),
                },
            },
            "materials": materials,
            "sbom": {"sha256": _sha256(sbom_path)},
        },
    }


def _project_dependencies(source_dir: Path) -> Tuple[str, ...]:
    data = _read_toml(source_dir / "pyproject.toml")
    project = data.get("project", {}) if isinstance(data, Mapping) else {}
    dependencies = project.get("dependencies", ()) if isinstance(project, Mapping) else ()
    if not isinstance(dependencies, list):
        return ()
    return tuple(value for value in dependencies if isinstance(value, str) and value)


def _read_toml(path: Path) -> Mapping[str, Any]:
    try:
        import tomllib

        with path.open("rb") as handle:
            return tomllib.load(handle)
    except ImportError:
        try:
            import tomli
        except ImportError as exc:
            raise SystemExit("Python 3.11+ or tomli is required to read pyproject.toml") from exc
        with path.open("rb") as handle:
            return tomli.load(handle)


def _artifact_version(path: Path) -> str:
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as archive:
            metadata = next(
                name for name in archive.namelist()
                if name.endswith(".dist-info/METADATA")
            )
            text = archive.read(metadata).decode("utf-8", "replace")
    else:
        with tarfile.open(path, "r:gz") as archive:
            metadata = next(
                member for member in archive.getmembers()
                if member.name.endswith("/PKG-INFO")
            )
            stream = archive.extractfile(metadata)
            if stream is None:
                raise SystemExit("sdist metadata is missing")
            text = stream.read().decode("utf-8", "replace")
    match = re.search(r"^Version:\s*([^\s]+)\s*$", text, re.MULTILINE)
    if not match:
        raise SystemExit("artifact version is missing")
    return match.group(1)


def _dependency_name(value: str) -> str:
    match = re.match(r"^([A-Za-z0-9_.-]+)", value)
    return match.group(1) if match else value[:80]


def _read_checksums(path: Path) -> Mapping[str, str]:
    result = {}
    for line in path.read_text(encoding="ascii").splitlines():
        parts = line.split()
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            raise SystemExit("invalid checksum manifest")
        if Path(parts[1]).name != parts[1]:
            raise SystemExit("invalid checksum filename")
        if parts[1] in result:
            raise SystemExit("duplicate checksum filename")
        result[parts[1]] = parts[0]
    return result


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _git_output(source_dir: Path, *arguments: str) -> Optional[str]:
    try:
        value = subprocess.check_output(
            ["git", "-C", str(source_dir), *arguments],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return value or None


def _git_diff_digest(source_dir: Path) -> Optional[str]:
    try:
        value = subprocess.check_output(
            ["git", "-C", str(source_dir), "diff", "--binary", "--no-ext-diff"],
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return hashlib.sha256(value).hexdigest() if value else None


if __name__ == "__main__":
    raise SystemExit(main())
