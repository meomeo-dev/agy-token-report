"""macOS Security.framework backend for analysis private-key custody."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Optional

from .key_management import EncryptionError, validate_key_id


KEYCHAIN_SERVICE = "com.agy-token-report.analysis-key"
_ERR_SEC_ITEM_NOT_FOUND = -25300
_ERR_SEC_DUPLICATE_ITEM = -25299
_SECURITY_FRAMEWORK = "/System/Library/Frameworks/Security.framework/Security"
_CORE_FOUNDATION_FRAMEWORK = (
    "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
)


class KeychainUnavailable(RuntimeError):
    """The requested OS keychain backend is unavailable or locked."""


class MacOSKeychainStore:
    """Store generic-password bytes through Security.framework.

    The secret is passed to C through an in-memory buffer. It is never placed
    in a subprocess argv, shell command, or diagnostic string.
    """

    def __init__(
        self,
        service: str = KEYCHAIN_SERVICE,
        *,
        keychain_path: Optional[Path] = None,
    ) -> None:
        if sys.platform != "darwin":
            raise KeychainUnavailable("macOS Keychain is unavailable")
        if not service or "\x00" in service:
            raise KeychainUnavailable("keychain service is invalid")
        self.service = service
        self._library = _security_library()
        self._keychain_ref = ctypes.c_void_p()
        self._owns_keychain_ref = False
        if keychain_path is not None:
            path = Path(keychain_path).expanduser()
            if path.is_symlink() or not path.is_file():
                raise KeychainUnavailable("keychain is unavailable")
            status = self._library.SecKeychainOpen(
                os.fsencode(str(path)), ctypes.byref(self._keychain_ref)
            )
            if status != 0:
                raise KeychainUnavailable("keychain is unavailable")
            self._owns_keychain_ref = True
        else:
            self._keychain_ref = None
        self._closed = False

    def put(self, key_id: str, secret: bytes) -> None:
        _validate_account_key(key_id)
        if not isinstance(secret, bytes) or not secret:
            raise KeychainUnavailable("keychain value is invalid")
        service, account = _keychain_names(self.service, key_id)
        existing = self._find_item(service, account)
        buffer = ctypes.create_string_buffer(secret)
        if existing is not None:
            item_ref, _ = existing
            try:
                status = self._library.SecKeychainItemModifyAttributesAndData(
                    item_ref,
                    None,
                    len(secret),
                    ctypes.cast(buffer, ctypes.c_void_p),
                )
            finally:
                self._release(item_ref)
            if status != 0:
                raise KeychainUnavailable("keychain write failed")
            return

        item_ref = ctypes.c_void_p()
        status = self._library.SecKeychainAddGenericPassword(
            self._keychain_ref,
            len(service),
            service,
            len(account),
            account,
            len(secret),
            ctypes.cast(buffer, ctypes.c_void_p),
            ctypes.byref(item_ref),
        )
        if status == _ERR_SEC_DUPLICATE_ITEM:
            self.put(key_id, secret)
            return
        if status != 0:
            raise KeychainUnavailable("keychain write failed")
        self._release(item_ref)

    def get(self, key_id: str) -> Optional[bytes]:
        _validate_account_key(key_id)
        service, account = _keychain_names(self.service, key_id)
        found = self._find_item(service, account)
        if found is None:
            return None
        item_ref, value = found
        self._release(item_ref)
        return value

    def delete(self, key_id: str) -> bool:
        _validate_account_key(key_id)
        service, account = _keychain_names(self.service, key_id)
        found = self._find_item(service, account)
        if found is None:
            return False
        item_ref, _ = found
        try:
            status = self._library.SecKeychainItemDelete(item_ref)
        finally:
            self._release(item_ref)
        if status != 0:
            raise KeychainUnavailable("keychain delete failed")
        return True

    def close(self) -> None:
        if self._closed:
            return
        if self._owns_keychain_ref:
            self._release(self._keychain_ref)
        self._closed = True

    def _find_item(self, service: bytes, account: bytes):
        password_length = ctypes.c_uint32()
        password_data = ctypes.c_void_p()
        item_ref = ctypes.c_void_p()
        status = self._library.SecKeychainFindGenericPassword(
            self._keychain_ref,
            len(service),
            service,
            len(account),
            account,
            ctypes.byref(password_length),
            ctypes.byref(password_data),
            ctypes.byref(item_ref),
        )
        if status == _ERR_SEC_ITEM_NOT_FOUND:
            return None
        if status != 0 or not password_data.value:
            raise KeychainUnavailable("keychain read failed")
        try:
            value = ctypes.string_at(password_data, password_length.value)
        finally:
            self._library.SecKeychainItemFreeContent(None, password_data)
        return item_ref, value

    def _release(self, reference: Optional[ctypes.c_void_p]) -> None:
        if reference is None or not getattr(reference, "value", None):
            return
        try:
            core_foundation = ctypes.CDLL(_CORE_FOUNDATION_FRAMEWORK)
            core_foundation.CFRelease.argtypes = [ctypes.c_void_p]
            core_foundation.CFRelease.restype = None
            core_foundation.CFRelease(reference)
        except (OSError, AttributeError):
            pass


def _security_library():
    try:
        library = ctypes.CDLL(_SECURITY_FRAMEWORK)
    except OSError as exc:
        raise KeychainUnavailable("macOS Keychain is unavailable") from exc
    pointer = ctypes.c_void_p
    library.SecKeychainOpen.argtypes = [ctypes.c_char_p, ctypes.POINTER(pointer)]
    library.SecKeychainOpen.restype = ctypes.c_int32
    library.SecKeychainAddGenericPassword.argtypes = [
        pointer,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
        pointer,
        ctypes.POINTER(pointer),
    ]
    library.SecKeychainAddGenericPassword.restype = ctypes.c_int32
    library.SecKeychainFindGenericPassword.argtypes = [
        pointer,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(pointer),
        ctypes.POINTER(pointer),
    ]
    library.SecKeychainFindGenericPassword.restype = ctypes.c_int32
    library.SecKeychainItemModifyAttributesAndData.argtypes = [
        pointer,
        pointer,
        ctypes.c_uint32,
        pointer,
    ]
    library.SecKeychainItemModifyAttributesAndData.restype = ctypes.c_int32
    library.SecKeychainItemDelete.argtypes = [pointer]
    library.SecKeychainItemDelete.restype = ctypes.c_int32
    library.SecKeychainItemFreeContent.argtypes = [pointer, pointer]
    library.SecKeychainItemFreeContent.restype = ctypes.c_int32
    return library


def _keychain_names(service: str, key_id: str):
    return service.encode("utf-8"), ("key:" + key_id).encode("ascii")


def _validate_account_key(key_id: str) -> None:
    try:
        validate_key_id(key_id)
    except EncryptionError as exc:
        raise KeychainUnavailable("key id is invalid") from exc
