"""Where keys and sign-ins are kept: Windows' own Credential Manager, and nowhere else.

Windows encrypts them for this user on this PC, and the user can see and remove them there ("Credential Manager",
then "Windows Credentials"). One entry holds 2,560 bytes at most, and a sign-in can be longer, so it is cut up. The
first piece names the others and is written last: a power cut in the middle leaves the old one whole.
"""
from __future__ import annotations

import ctypes
import json
import secrets
from ctypes import wintypes
from typing import Optional

PIECE = 2400
_GENERIC, _THIS_PC, _NOT_FOUND = 1, 2, 1168


class _Credential(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.c_void_p), ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


_api = ctypes.WinDLL("advapi32", use_last_error=True)
_api.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
_api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_Credential))]
_api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
_api.CredFree.argtypes = [ctypes.c_void_p]
_api.CredFree.restype = None


def _write(target: str, data: bytes) -> None:
    blob = ctypes.create_string_buffer(data, len(data))
    entry = _Credential(Type=_GENERIC, TargetName=target, Comment="Used by Baton. Remove it here to disconnect.", CredentialBlobSize=len(data),
                        CredentialBlob=ctypes.cast(blob, ctypes.c_void_p), Persist=_THIS_PC, UserName="Baton")
    if not _api.CredWriteW(ctypes.byref(entry), 0):
        raise OSError(f"Windows did not store it (error {ctypes.get_last_error()})")


def _read(target: str) -> Optional[bytes]:
    found = ctypes.POINTER(_Credential)()
    if not _api.CredReadW(target, _GENERIC, 0, ctypes.byref(found)):
        if ctypes.get_last_error() == _NOT_FOUND:
            return None
        raise OSError(f"Windows did not give it back (error {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize)
    finally:
        _api.CredFree(found)


def _drop(target: str) -> None:
    if not _api.CredDeleteW(target, _GENERIC, 0) and ctypes.get_last_error() != _NOT_FOUND:
        raise OSError(f"Windows did not remove it (error {ctypes.get_last_error()})")


class Vault:
    """The secrets of one copy of Baton. `owner` keeps two copies on the same PC apart."""

    def __init__(self, owner: str):
        self.owner = owner

    def _name(self, what: str) -> str:
        return f"Baton/{self.owner}/{what}"

    def _head(self, what: str) -> Optional[dict]:
        raw = _read(self._name(what))
        return json.loads(raw) if raw else None

    def put(self, what: str, secret: str) -> None:
        before = self._head(what)
        data, mark = secret.encode("utf-8"), secrets.token_hex(4)
        pieces = [data[i:i + PIECE] for i in range(0, len(data), PIECE)]
        for i, piece in enumerate(pieces):
            _write(self._name(f"{what}/{mark}.{i + 1}"), piece)
        _write(self._name(what), json.dumps({"mark": mark, "pieces": len(pieces)}).encode())
        self._clear(what, before)

    def get(self, what: str) -> str:
        """"" when there is none."""
        head = self._head(what)
        if head is None:
            return ""
        pieces = [_read(self._name(f"{what}/{head['mark']}.{i + 1}")) for i in range(head["pieces"])]
        return b"".join(pieces).decode("utf-8") if all(p is not None for p in pieces) else ""

    def drop(self, what: str) -> None:
        head = self._head(what)
        _drop(self._name(what))
        self._clear(what, head)

    def _clear(self, what: str, head: Optional[dict]) -> None:
        for i in range(head["pieces"] if head else 0):
            _drop(self._name(f"{what}/{head['mark']}.{i + 1}"))
