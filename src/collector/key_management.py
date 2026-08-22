"""Client-side recipient keys and authenticated encryption envelopes."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Tuple

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


FORMAT_VERSION = 1
ALGORITHM = "x25519-hkdf-sha256-chacha20poly1305"
_KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class EncryptionError(ValueError):
    """Raised for invalid recipients, envelopes, or authentication failures."""


def validate_key_id(value: str) -> str:
    if not isinstance(value, str) or not _KEY_ID_RE.fullmatch(value):
        raise EncryptionError("invalid key id")
    return value


@dataclass(frozen=True)
class RecipientKey:
    """Public encryption recipient; no private key is accepted or retained."""

    key_id: str
    public_key: str

    def __post_init__(self) -> None:
        validate_key_id(self.key_id)
        _decode_public_key(self.public_key)

    @classmethod
    def from_public_key(cls, key_id: str, key: X25519PublicKey) -> "RecipientKey":
        raw = key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return cls(key_id, "x25519:" + _encode(raw))

    @classmethod
    def parse(cls, value: str) -> "RecipientKey":
        if not isinstance(value, str) or ":" not in value:
            raise EncryptionError("invalid recipient")
        key_id, public_key = value.split(":", 1)
        return cls(key_id, public_key)

    def as_string(self) -> str:
        return self.key_id + ":" + self.public_key

    def public_key_object(self) -> X25519PublicKey:
        return X25519PublicKey.from_public_bytes(_decode_public_key(self.public_key))


@dataclass(frozen=True)
class AnalysisPrivateKey:
    """Analysis-only private key paired with a recipient key."""

    key_id: str
    private_key: str

    def __post_init__(self) -> None:
        validate_key_id(self.key_id)
        raw = _decode(self.private_key)
        if len(raw) != 32:
            raise EncryptionError("invalid private key")

    @classmethod
    def generate(cls, key_id: str) -> Tuple["AnalysisPrivateKey", RecipientKey]:
        private = X25519PrivateKey.generate()
        private_raw = private.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        recipient = RecipientKey.from_public_key(key_id, private.public_key())
        return cls(key_id, _encode(private_raw)), recipient

    def private_key_object(self) -> X25519PrivateKey:
        return X25519PrivateKey.from_private_bytes(_decode(self.private_key))

    @classmethod
    def from_private_bytes(
        cls, key_id: str, private_key: bytes
    ) -> "AnalysisPrivateKey":
        if not isinstance(private_key, bytes) or len(private_key) != 32:
            raise EncryptionError("invalid private key")
        return cls(key_id, _encode(private_key))

    def private_key_bytes(self) -> bytes:
        return _decode(self.private_key)


@dataclass(frozen=True)
class KeyRing:
    """Explicit key rotation set; historical envelopes retain their key id."""

    recipients: Mapping[str, RecipientKey]
    active_key_id: str

    def __post_init__(self) -> None:
        if self.active_key_id not in self.recipients:
            raise EncryptionError("active key is not configured")
        for key_id, recipient in self.recipients.items():
            if key_id != recipient.key_id:
                raise EncryptionError("recipient key id mismatch")

    @property
    def active(self) -> RecipientKey:
        return self.recipients[self.active_key_id]


def encrypt_envelope(
    plaintext: bytes,
    recipient: RecipientKey,
    *,
    payload_hash: str,
    aad: bytes = b"",
) -> Mapping[str, Any]:
    """Encrypt bytes with an ephemeral X25519 key and AEAD payload."""

    if not isinstance(plaintext, bytes) or not plaintext:
        raise EncryptionError("plaintext must be non-empty bytes")
    if not _is_sha256(payload_hash):
        raise EncryptionError("payload hash is invalid")
    ephemeral = X25519PrivateKey.generate()
    ephemeral_public = ephemeral.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    shared = ephemeral.exchange(recipient.public_key_object())
    wrap_key = _derive_key(shared, ephemeral_public, recipient.key_id)
    data_key = _random_bytes(32)
    wrap_nonce = _random_bytes(12)
    payload_nonce = _random_bytes(12)
    envelope_aad = _aad(recipient.key_id, payload_hash, aad)
    wrapped_key = ChaCha20Poly1305(wrap_key).encrypt(
        wrap_nonce,
        data_key,
        envelope_aad + b"\x00key",
    )
    ciphertext = ChaCha20Poly1305(data_key).encrypt(
        payload_nonce,
        plaintext,
        envelope_aad + b"\x00payload",
    )
    return {
        "format_version": FORMAT_VERSION,
        "algorithm": ALGORITHM,
        "key_id": recipient.key_id,
        "payload_hash": payload_hash,
        "ephemeral_public_key": _encode(ephemeral_public),
        "wrap_nonce": _encode(wrap_nonce),
        "wrapped_key": _encode(wrapped_key),
        "payload_nonce": _encode(payload_nonce),
        "ciphertext": _encode(ciphertext),
    }


def decrypt_envelope(
    envelope: Mapping[str, Any],
    private_key: AnalysisPrivateKey,
    *,
    aad: bytes = b"",
) -> bytes:
    """Decrypt and authenticate an envelope in the analysis environment."""

    try:
        if envelope.get("format_version") != FORMAT_VERSION:
            raise EncryptionError("unsupported envelope version")
        if envelope.get("algorithm") != ALGORITHM:
            raise EncryptionError("unsupported envelope algorithm")
        key_id = envelope["key_id"]
        payload_hash = envelope["payload_hash"]
        if key_id != private_key.key_id or not _is_sha256(payload_hash):
            raise EncryptionError("envelope key mismatch")
        ephemeral_public = _decode(envelope["ephemeral_public_key"])
        if len(ephemeral_public) != 32:
            raise EncryptionError("invalid ephemeral key")
        wrap_nonce = _decode(envelope["wrap_nonce"])
        payload_nonce = _decode(envelope["payload_nonce"])
        wrapped_key = _decode(envelope["wrapped_key"])
        ciphertext = _decode(envelope["ciphertext"])
        if len(wrap_nonce) != 12 or len(payload_nonce) != 12:
            raise EncryptionError("invalid envelope nonce")
        shared = private_key.private_key_object().exchange(
            X25519PublicKey.from_public_bytes(ephemeral_public)
        )
        wrap_key = _derive_key(shared, ephemeral_public, key_id)
        envelope_aad = _aad(key_id, payload_hash, aad)
        data_key = ChaCha20Poly1305(wrap_key).decrypt(
            wrap_nonce,
            wrapped_key,
            envelope_aad + b"\x00key",
        )
        plaintext = ChaCha20Poly1305(data_key).decrypt(
            payload_nonce,
            ciphertext,
            envelope_aad + b"\x00payload",
        )
        if hashlib.sha256(plaintext).hexdigest() != payload_hash:
            raise EncryptionError("payload hash mismatch")
        return plaintext
    except EncryptionError:
        raise
    except Exception as exc:
        raise EncryptionError("envelope authentication failed") from exc


def serialize_envelope(envelope: Mapping[str, Any]) -> bytes:
    """Canonical JSON bytes for a ciphertext-only repository file."""

    _validate_envelope_shape(envelope)
    return json.dumps(
        dict(envelope), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def parse_envelope(value: bytes) -> Mapping[str, Any]:
    if not isinstance(value, bytes) or len(value) > 64 * 1024 * 1024:
        raise EncryptionError("envelope size is invalid")
    try:
        parsed = json.loads(value.decode("ascii"))
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise EncryptionError("envelope is not valid JSON") from exc
    if not isinstance(parsed, Mapping):
        raise EncryptionError("envelope is not an object")
    _validate_envelope_shape(parsed)
    return parsed


def _validate_envelope_shape(envelope: Mapping[str, Any]) -> None:
    required = {
        "format_version",
        "algorithm",
        "key_id",
        "payload_hash",
        "ephemeral_public_key",
        "wrap_nonce",
        "wrapped_key",
        "payload_nonce",
        "ciphertext",
    }
    if set(envelope) != required:
        raise EncryptionError("envelope fields are invalid")
    if (
        envelope.get("format_version") != FORMAT_VERSION
        or envelope.get("algorithm") != ALGORITHM
    ):
        raise EncryptionError("envelope version is invalid")
    if not isinstance(envelope.get("key_id"), str) or not _KEY_ID_RE.fullmatch(
        envelope["key_id"]
    ):
        raise EncryptionError("envelope key id is invalid")
    if not _is_sha256(envelope.get("payload_hash")):
        raise EncryptionError("envelope payload hash is invalid")
    for field in (
        "ephemeral_public_key",
        "wrap_nonce",
        "wrapped_key",
        "payload_nonce",
        "ciphertext",
    ):
        if not isinstance(envelope.get(field), str):
            raise EncryptionError("envelope binary field is invalid")


def _derive_key(shared: bytes, ephemeral_public: bytes, key_id: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=ephemeral_public,
        info=b"agy-token-report/" + key_id.encode("ascii"),
    ).derive(shared)


def _aad(key_id: str, payload_hash: str, aad: bytes) -> bytes:
    return (
        b"agy-token-report/envelope/v1\x00"
        + key_id.encode("ascii")
        + b"\x00"
        + payload_hash.encode("ascii")
        + b"\x00"
        + bytes(aad)
    )


def _random_bytes(length: int) -> bytes:
    import secrets

    return secrets.token_bytes(length)


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode(value: Any) -> bytes:
    if not isinstance(value, str) or not value or len(value) > 128 * 1024 * 1024:
        raise EncryptionError("encoded value is invalid")
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, TypeError) as exc:
        raise EncryptionError("encoded value is invalid") from exc


def _decode_public_key(value: str) -> bytes:
    if not isinstance(value, str) or not value.startswith("x25519:"):
        raise EncryptionError("invalid public recipient")
    raw = _decode(value.split(":", 1)[1])
    if len(raw) != 32:
        raise EncryptionError("invalid public recipient")
    return raw


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))
