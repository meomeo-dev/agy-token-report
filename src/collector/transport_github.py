"""GitHub Contents/Git Database transport for ciphertext-only batches."""

from __future__ import annotations

import base64
import datetime as _datetime
import hashlib
import hmac
import json
import re
import email.utils
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .batch import BatchError, BatchLedgerItem, EncryptedBatch, decrypt_batch
from .contracts import MAX_ENVELOPE_BYTES, MAX_HTTP_REQUEST_BYTES, MAX_HTTP_RESPONSE_BYTES
from .cursor import derive_device_key
from .key_management import decrypt_envelope, parse_envelope
from .transport import (
    BatchTransport,
    RepositoryRejected,
    TransportConflict,
    TransportError,
    TransportReceipt,
)


_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class RepositoryInfo:
    full_name: str
    private: bool
    default_branch: str


@dataclass(frozen=True)
class RemoteBatchFiles:
    batch_id: str
    branch: str
    repository: str
    payload_envelope: bytes
    manifest_envelope: bytes
    payload_hash: str
    ciphertext_hash: str
    manifest_hash: str


def decrypt_remote_batch(
    remote: RemoteBatchFiles,
    private_key,
):
    """Decrypt a read-only clone after obtaining the encrypted manifest."""

    if (
        len(remote.payload_envelope) > MAX_ENVELOPE_BYTES
        or len(remote.manifest_envelope) > MAX_ENVELOPE_BYTES
    ):
        raise BatchError("remote envelope exceeds limit")
    if hashlib.sha256(remote.payload_envelope).hexdigest() != remote.ciphertext_hash:
        raise BatchError("remote payload ciphertext mismatch")
    manifest_envelope = parse_envelope(remote.manifest_envelope)
    try:
        manifest_bytes = decrypt_envelope(
            manifest_envelope,
            private_key,
            aad=(remote.batch_id + ":manifest").encode("ascii"),
        )
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if not isinstance(manifest, Mapping) or manifest.get("batch_id") != remote.batch_id:
            raise BatchError("remote manifest mismatch")
        payload_hash = manifest.get("payload_hash")
        event_count = manifest.get("event_count")
        created_at = _datetime.datetime.fromisoformat(manifest["created_at"])
        if not isinstance(payload_hash, str) or not isinstance(event_count, int):
            raise BatchError("remote manifest fields are invalid")
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise BatchError("remote manifest is malformed") from exc
    if hashlib.sha256(remote.manifest_envelope).hexdigest() != remote.manifest_hash:
        raise BatchError("remote manifest ciphertext mismatch")
    batch = EncryptedBatch(
        batch_id=remote.batch_id,
        device_branch=remote.branch,
        payload_hash=payload_hash,
        ciphertext_hash=remote.ciphertext_hash,
        manifest_hash=remote.manifest_hash,
        payload_envelope=remote.payload_envelope,
        manifest_envelope=remote.manifest_envelope,
        event_count=event_count,
        item_refs=(),
        created_at=created_at,
    )
    return decrypt_batch(batch, private_key)


class GitHubApi(Protocol):
    """Minimal API needed by the transport; tests inject an in-memory fake."""

    def repository(self, repository: str) -> RepositoryInfo:
        ...

    def ref(self, repository: str, branch: str) -> Optional[str]:
        ...

    def create_ref(self, repository: str, branch: str, commit_sha: str) -> None:
        ...

    def read_file(self, repository: str, branch: str, path: str) -> Optional[bytes]:
        ...

    def commit_files(
        self,
        repository: str,
        branch: str,
        base_commit_sha: str,
        files: Mapping[str, bytes],
        message: str,
    ) -> str:
        ...


@dataclass(frozen=True)
class GitHubTransportConfig:
    repository: str
    data_repository: bool
    code_repository: Optional[str] = None
    expected_repository: Optional[str] = None
    commit_message: str = "encrypted batch"

    def __post_init__(self) -> None:
        if not _REPOSITORY_RE.fullmatch(self.repository):
            raise ValueError("repository must be owner/name")
        if not self.data_repository:
            raise ValueError("data_repository gate must be true")
        if self.code_repository and self.repository.lower() == self.code_repository.lower():
            raise ValueError("data repository must differ from code repository")
        if self.expected_repository and self.expected_repository.lower() != self.repository.lower():
            raise ValueError("repository does not match expected data repository")
        if self.commit_message != "encrypted batch":
            raise ValueError("commit message must not carry business metadata")


class GitHubTransport(BatchTransport):
    """Push only encrypted files to a pre-authorized private repository."""

    receipt_version = 2

    def __init__(
        self,
        api: GitHubApi,
        config: GitHubTransportConfig,
        *,
        device_key: str,
        branch_secret: bytes,
    ) -> None:
        if not device_key or not branch_secret:
            raise ValueError("device_key and branch_secret must not be empty")
        self.api = api
        self.config = config
        self.branch_secret = bytes(branch_secret)
        self.device_key = derive_device_key(self.branch_secret, device_key)
        self._repository_info: Optional[RepositoryInfo] = None

    @property
    def device_branch(self) -> str:
        return opaque_device_branch(self.branch_secret, self.device_key)

    def preflight(self) -> RepositoryInfo:
        info = self.api.repository(self.config.repository)
        if not info.private:
            raise RepositoryRejected("repository_not_private")
        if info.full_name.lower() != self.config.repository.lower():
            raise RepositoryRejected("repository_identity_mismatch")
        if self.config.code_repository and info.full_name.lower() == self.config.code_repository.lower():
            raise RepositoryRejected("repository_is_code_repository")
        if not info.default_branch:
            raise RepositoryRejected("repository_default_branch_missing")
        if self.api.ref(info.full_name, info.default_branch) is None:
            raise RepositoryRejected("repository_default_ref_missing")
        self._repository_info = info
        return info

    def push(self, batch: BatchLedgerItem) -> TransportReceipt:
        if batch.device_branch != self.device_branch or not _valid_device_branch(
            batch.device_branch
        ):
            raise RepositoryRejected("batch_branch_not_owned")
        info = self._repository_info or self.preflight()
        branch = self.device_branch
        payload_path = "batches/" + batch.batch_id + ".enc"
        manifest_path = "manifests/" + batch.batch_id + ".enc"
        existing_payload = self.api.read_file(
            info.full_name, branch, payload_path
        )
        existing_manifest = self.api.read_file(
            info.full_name, branch, manifest_path
        )
        if existing_payload is not None or existing_manifest is not None:
            if existing_payload is None or existing_manifest is None:
                raise TransportConflict()
            if hashlib.sha256(existing_payload).hexdigest() != batch.ciphertext_hash:
                raise TransportConflict()
            if hashlib.sha256(existing_manifest).hexdigest() != batch.manifest_hash:
                raise TransportConflict()
            revision = self.api.ref(info.full_name, branch)
            return TransportReceipt(
                batch_id=batch.batch_id,
                repository=info.full_name,
                branch=branch,
                payload_hash=batch.payload_hash,
                ciphertext_hash=batch.ciphertext_hash,
                manifest_hash=batch.manifest_hash,
                remote_revision=revision,
                idempotent=True,
            )
        base = self.api.ref(info.full_name, branch)
        if base is None:
            default_ref = self.api.ref(info.full_name, info.default_branch)
            if default_ref is None:
                raise TransportError("repository_default_ref_missing", retryable=False)
            try:
                self.api.create_ref(info.full_name, branch, default_ref)
            except TransportConflict:
                # Another device process created this opaque branch; re-read it.
                pass
            base = self.api.ref(info.full_name, branch)
        if base is None:
            raise TransportError("repository_branch_unavailable")
        try:
            revision = self.api.commit_files(
                info.full_name,
                branch,
                base,
                {
                    payload_path: batch.payload_envelope,
                    manifest_path: batch.manifest_envelope,
                },
                self.config.commit_message,
            )
        except TransportConflict:
            # The caller retries. A subsequent push first checks the exact
            # ciphertext paths and turns the race into idempotent success.
            raise
        verified_payload = self.api.read_file(info.full_name, branch, payload_path)
        verified_manifest = self.api.read_file(info.full_name, branch, manifest_path)
        if (
            verified_payload is None
            or verified_manifest is None
            or hashlib.sha256(verified_payload).hexdigest() != batch.ciphertext_hash
            or hashlib.sha256(verified_manifest).hexdigest() != batch.manifest_hash
        ):
            raise TransportConflict("remote_ciphertext_mismatch")
        return TransportReceipt(
            batch_id=batch.batch_id,
            repository=info.full_name,
            branch=branch,
            payload_hash=batch.payload_hash,
            ciphertext_hash=batch.ciphertext_hash,
            manifest_hash=batch.manifest_hash,
            remote_revision=revision,
            idempotent=False,
        )

    def download(self, batch_id: str, *, branch: Optional[str] = None) -> RemoteBatchFiles:
        """Read ciphertext for an analysis-only clone; no write API is used."""

        if not _valid_batch_id(batch_id):
            raise ValueError("batch id is invalid")
        info = self._repository_info or self.preflight()
        branch = branch or self.device_branch
        if branch != self.device_branch:
            raise RepositoryRejected("download_branch_not_owned")
        if not _valid_device_branch(branch):
            raise ValueError("branch is invalid")
        payload = self.api.read_file(info.full_name, branch, "batches/" + batch_id + ".enc")
        manifest = self.api.read_file(info.full_name, branch, "manifests/" + batch_id + ".enc")
        if payload is None or manifest is None:
            raise TransportError("batch_not_found", retryable=False)
        if len(payload) > MAX_ENVELOPE_BYTES or len(manifest) > MAX_ENVELOPE_BYTES:
            raise TransportError("remote_envelope_too_large", retryable=False)
        return RemoteBatchFiles(
            batch_id=batch_id,
            branch=branch,
            repository=info.full_name,
            payload_envelope=payload,
            manifest_envelope=manifest,
            payload_hash="",
            ciphertext_hash=hashlib.sha256(payload).hexdigest(),
            manifest_hash=hashlib.sha256(manifest).hexdigest(),
        )


class UrllibGitHubApi:
    """Small standard-library GitHub API client with credential redaction."""

    def __init__(
        self,
        token_provider: Callable[[], str],
        *,
        api_base: str = "https://api.github.com",
        user_agent: str = "agy-token-report-collector",
        timeout: float = 15.0,
    ) -> None:
        if not api_base.startswith("https://") or not user_agent:
            raise ValueError("GitHub API configuration is invalid")
        self.token_provider = token_provider
        self.api_base = api_base.rstrip("/")
        self.user_agent = user_agent
        self.timeout = timeout

    def repository(self, repository: str) -> RepositoryInfo:
        data = self._request("GET", "/repos/" + _repo_path(repository))
        return RepositoryInfo(
            full_name=_string(data.get("full_name")),
            private=bool(data.get("private")),
            default_branch=_string(data.get("default_branch")),
        )

    def ref(self, repository: str, branch: str) -> Optional[str]:
        try:
            data = self._request(
                "GET",
                "/repos/" + _repo_path(repository) + "/git/ref/heads/" + quote(branch, safe="-_."),
            )
        except TransportError as exc:
            if exc.code == "github_http_404":
                return None
            raise
        value = data.get("object", {}).get("sha") if isinstance(data, Mapping) else None
        return value if isinstance(value, str) and value else None

    def create_ref(self, repository: str, branch: str, commit_sha: str) -> None:
        self._request(
            "POST",
            "/repos/" + _repo_path(repository) + "/git/refs",
            {"ref": "refs/heads/" + branch, "sha": commit_sha},
        )

    def read_file(self, repository: str, branch: str, path: str) -> Optional[bytes]:
        try:
            data = self._request(
                "GET",
                "/repos/" + _repo_path(repository) + "/contents/" + _content_path(path)
                + "?ref=" + quote(branch, safe="-_."),
            )
        except TransportError as exc:
            if exc.code == "github_http_404":
                return None
            raise
        encoded = data.get("content") if isinstance(data, Mapping) else None
        if not isinstance(encoded, str):
            raise TransportError("github_content_invalid", retryable=False)
        try:
            return base64.b64decode(encoded.replace("\n", ""), validate=True)
        except (ValueError, TypeError) as exc:
            raise TransportError("github_content_invalid", retryable=False) from exc

    def commit_files(
        self,
        repository: str,
        branch: str,
        base_commit_sha: str,
        files: Mapping[str, bytes],
        message: str,
    ) -> str:
        commit_data = self._request(
            "GET",
            "/repos/" + _repo_path(repository) + "/git/commits/" + quote(base_commit_sha, safe=""),
        )
        base_tree = commit_data.get("tree", {}).get("sha")
        if not isinstance(base_tree, str) or not base_tree:
            raise TransportError("github_tree_missing", retryable=False)
        blobs = []
        for path, content in files.items():
            blob = self._request(
                "POST",
                "/repos/" + _repo_path(repository) + "/git/blobs",
                {"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"},
            )
            sha = blob.get("sha") if isinstance(blob, Mapping) else None
            if not isinstance(sha, str) or not sha:
                raise TransportError("github_blob_missing", retryable=False)
            blobs.append({"path": path, "mode": "100644", "type": "blob", "sha": sha})
        tree = self._request(
            "POST",
            "/repos/" + _repo_path(repository) + "/git/trees",
            {"base_tree": base_tree, "tree": blobs},
        )
        tree_sha = tree.get("sha") if isinstance(tree, Mapping) else None
        if not isinstance(tree_sha, str) or not tree_sha:
            raise TransportError("github_tree_missing", retryable=False)
        commit = self._request(
            "POST",
            "/repos/" + _repo_path(repository) + "/git/commits",
            {"message": message, "tree": tree_sha, "parents": [base_commit_sha]},
        )
        commit_sha = commit.get("sha") if isinstance(commit, Mapping) else None
        if not isinstance(commit_sha, str) or not commit_sha:
            raise TransportError("github_commit_missing", retryable=False)
        self._request(
            "PATCH",
            "/repos/" + _repo_path(repository) + "/git/refs/heads/" + quote(branch, safe="-_."),
            {"sha": commit_sha, "force": False},
        )
        return commit_sha

    def _request(self, method: str, path: str, body: Optional[Mapping[str, Any]] = None):
        try:
            token = self.token_provider()
        except Exception as exc:
            raise TransportError("github_credential_unavailable", retryable=False) from exc
        if not isinstance(token, str) or not token:
            raise TransportError("github_credential_missing", retryable=False)
        if len(token) > 4096 or any(ord(character) < 0x20 for character in token):
            raise TransportError("github_credential_invalid", retryable=False)
        data = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
        if data is not None and len(data) > MAX_HTTP_REQUEST_BYTES:
            raise TransportError("github_request_too_large", retryable=False)
        request = Request(self.api_base + path, data=data, method=method)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("User-Agent", self.user_agent)
        request.add_header("Authorization", "Bearer " + token)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read(MAX_HTTP_RESPONSE_BYTES + 1)
                if len(raw) > MAX_HTTP_RESPONSE_BYTES:
                    raise TransportError("github_response_too_large", retryable=False)
        except HTTPError as exc:
            code = "github_http_%d" % exc.code
            if exc.code in (401, 403):
                raise TransportError(code, retryable=False) from exc
            if exc.code == 409:
                raise TransportConflict() from exc
            retryable = exc.code >= 500 or exc.code == 429
            retry_after = _retry_after_seconds(exc)
            raise TransportError(
                code,
                retryable=retryable,
                retry_after_seconds=retry_after,
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise TransportError("github_network_error") from exc
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise TransportError("github_response_invalid", retryable=False) from exc
        if not isinstance(parsed, Mapping):
            raise TransportError("github_response_invalid", retryable=False)
        return parsed


def opaque_device_branch(secret: bytes, device_key: str) -> str:
    if not secret or not device_key:
        raise ValueError("branch inputs must not be empty")
    digest = hmac.new(
        secret,
        b"github-device-branch\x1f" + device_key.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return "device-" + digest


def _repo_path(repository: str) -> str:
    if not _REPOSITORY_RE.fullmatch(repository):
        raise ValueError("repository is invalid")
    return quote(repository, safe="/.-_")


def _content_path(path: str) -> str:
    if not path or path.startswith("/") or ".." in path.split("/"):
        raise ValueError("content path is invalid")
    return quote(path, safe="/.-_")


def _valid_batch_id(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"batch-[0-9a-f]{64}", value))


def _valid_device_branch(value: str) -> bool:
    return isinstance(value, str) and bool(
        re.fullmatch(r"device-[0-9a-f]{64}", value)
    )


def _string(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise TransportError("github_repository_response_invalid", retryable=False)
    return value


def _retry_after_seconds(error: HTTPError) -> Optional[float]:
    value = error.headers.get("Retry-After") if error.headers else None
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0.0, min(seconds, 86400.0))
    except ValueError:
        try:
            target = email.utils.parsedate_to_datetime(value)
            now = _datetime.datetime.now(_datetime.timezone.utc)
            return max(0.0, min((target - now).total_seconds(), 86400.0))
        except (TypeError, ValueError, OverflowError):
            return None
