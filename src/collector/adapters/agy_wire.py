"""Bounded protobuf-wire helpers for Antigravity metadata envelopes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, Optional, Tuple, Union


MAX_BLOB_BYTES = 8 * 1024 * 1024
MAX_FIELDS = 2048
MAX_VARINT_BYTES = 10

WireScalar = Union[int, bytes]
WireValue = Tuple[int, WireScalar]
WireMessage = Dict[int, Tuple[WireValue, ...]]


class WireDecodeError(ValueError):
    """The bounded wire envelope is malformed or outside supported limits."""


def _read_varint(buffer: memoryview, position: int) -> Tuple[int, int]:
    value = 0
    for shift_index in range(MAX_VARINT_BYTES):
        if position >= len(buffer):
            raise WireDecodeError("truncated varint")
        byte = int(buffer[position])
        position += 1
        value |= (byte & 0x7F) << (shift_index * 7)
        if not byte & 0x80:
            return value, position
    raise WireDecodeError("varint exceeds supported width")


def parse_message(blob: bytes) -> WireMessage:
    """Parse only protobuf wire primitives with strict size and field bounds."""

    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise WireDecodeError("wire payload must be bytes")
    if len(blob) > MAX_BLOB_BYTES:
        raise WireDecodeError("wire payload exceeds size limit")

    buffer = memoryview(blob)
    position = 0
    field_count = 0
    mutable: Dict[int, list] = {}
    while position < len(buffer):
        field_count += 1
        if field_count > MAX_FIELDS:
            raise WireDecodeError("wire field count exceeds limit")
        key, position = _read_varint(buffer, position)
        field_number = key >> 3
        wire_type = key & 7
        if field_number < 1:
            raise WireDecodeError("wire field number must be positive")
        value, position = _read_value(buffer, position, wire_type)
        mutable.setdefault(field_number, []).append((wire_type, value))
    return {key: tuple(values) for key, values in mutable.items()}


def _read_value(
    buffer: memoryview,
    position: int,
    wire_type: int,
) -> Tuple[WireScalar, int]:
    if wire_type == 0:
        return _read_varint(buffer, position)
    if wire_type == 1:
        return _read_fixed(buffer, position, 8)
    if wire_type == 2:
        length, position = _read_varint(buffer, position)
        return _read_fixed(buffer, position, length)
    if wire_type == 5:
        return _read_fixed(buffer, position, 4)
    raise WireDecodeError("unsupported protobuf wire type")


def _read_fixed(
    buffer: memoryview,
    position: int,
    length: int,
) -> Tuple[bytes, int]:
    end = position + length
    if length < 0 or end > len(buffer):
        raise WireDecodeError("truncated wire value")
    return bytes(buffer[position:end]), end


def first_varint(message: WireMessage, field_number: int) -> Optional[int]:
    for wire_type, value in message.get(field_number, ()):
        if wire_type == 0 and isinstance(value, int):
            return value
    return None


def first_bytes(message: WireMessage, field_number: int) -> Optional[bytes]:
    for wire_type, value in message.get(field_number, ()):
        if wire_type == 2 and isinstance(value, bytes):
            return value
    return None


def nested_messages(
    message: WireMessage,
    field_number: int,
) -> Tuple[WireMessage, ...]:
    nested = []
    for wire_type, value in message.get(field_number, ()):
        if wire_type == 2 and isinstance(value, bytes):
            nested.append(parse_message(value))
    return tuple(nested)


def parse_timestamp(message: WireMessage, field_number: int) -> Optional[datetime]:
    raw = first_bytes(message, field_number)
    if raw is None:
        return None
    timestamp = parse_message(raw)
    seconds = first_varint(timestamp, 1)
    nanos = first_varint(timestamp, 2) or 0
    if seconds is None or nanos >= 1_000_000_000:
        raise WireDecodeError("invalid seconds/nanos timestamp")
    try:
        return datetime.fromtimestamp(seconds + nanos / 1e9, timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise WireDecodeError("timestamp is outside supported range") from exc


def decode_text(value: Optional[bytes], *, max_chars: int = 4096) -> Optional[str]:
    if value is None:
        return None
    if len(value) > max_chars * 4:
        raise WireDecodeError("text field exceeds local parse bound")
    try:
        text = value.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WireDecodeError("text field is not UTF-8") from exc
    if len(text) > max_chars:
        raise WireDecodeError("text field exceeds character bound")
    return text or None
