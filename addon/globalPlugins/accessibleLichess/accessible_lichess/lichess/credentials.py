from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Protocol


class CredentialBackend(Protocol):
	def read(self, target: str) -> str | None: ...

	def write(self, target: str, secret: str) -> None: ...

	def delete(self, target: str) -> None: ...


class WindowsCredentialStore:
	"""Persist a token in the current Windows user's Credential Manager vault."""

	def __init__(self, target: str = "ChessBeacon/Lichess/OAuth", backend: CredentialBackend | None = None):
		if not target:
			raise ValueError("credential target must not be empty")
		if backend is None:
			if os.name != "nt":
				raise RuntimeError("Windows Credential Manager is available only on Windows")
			backend = _WindowsCredentialBackend()
		self._target = target
		self._backend = backend

	def load(self) -> str | None:
		return self._backend.read(self._target)

	def save(self, token: str) -> None:
		if not token or len(token) > 512:
			raise ValueError("OAuth token must contain between 1 and 512 characters")
		self._backend.write(self._target, token)

	def clear(self) -> None:
		self._backend.delete(self._target)


if os.name == "nt":
	class _Credential(ctypes.Structure):
		_fields_ = [
			("Flags", wintypes.DWORD),
			("Type", wintypes.DWORD),
			("TargetName", wintypes.LPWSTR),
			("Comment", wintypes.LPWSTR),
			("LastWritten", wintypes.FILETIME),
			("CredentialBlobSize", wintypes.DWORD),
			("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
			("Persist", wintypes.DWORD),
			("AttributeCount", wintypes.DWORD),
			("Attributes", ctypes.c_void_p),
			("TargetAlias", wintypes.LPWSTR),
			("UserName", wintypes.LPWSTR),
		]


class _WindowsCredentialBackend:
	ERROR_NOT_FOUND = 1168
	CRED_TYPE_GENERIC = 1
	CRED_PERSIST_LOCAL_MACHINE = 2

	def __init__(self):
		if os.name != "nt":
			raise RuntimeError("Windows Credential Manager is available only on Windows")
		self._advapi = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
		self._advapi.CredReadW.argtypes = [
			wintypes.LPCWSTR,
			wintypes.DWORD,
			wintypes.DWORD,
			ctypes.POINTER(ctypes.POINTER(_Credential)),
		]
		self._advapi.CredReadW.restype = wintypes.BOOL
		self._advapi.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
		self._advapi.CredWriteW.restype = wintypes.BOOL
		self._advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
		self._advapi.CredDeleteW.restype = wintypes.BOOL
		self._advapi.CredFree.argtypes = [ctypes.c_void_p]
		self._advapi.CredFree.restype = None

	def read(self, target: str) -> str | None:
		credential = ctypes.POINTER(_Credential)()
		if not self._advapi.CredReadW(target, self.CRED_TYPE_GENERIC, 0, ctypes.byref(credential)):
			error = ctypes.get_last_error()
			if error == self.ERROR_NOT_FOUND:
				return None
			raise OSError(error, "Could not read ChessBeacon credentials")
		try:
			item = credential.contents
			secret = ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize)
			return secret.decode("utf-8")
		finally:
			self._advapi.CredFree(credential)

	def write(self, target: str, secret: str) -> None:
		blob = secret.encode("utf-8")
		buffer = ctypes.create_string_buffer(blob)
		credential = _Credential(
			0,
			self.CRED_TYPE_GENERIC,
			target,
			"ChessBeacon Lichess OAuth token",
			wintypes.FILETIME(),
			len(blob),
			ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
			self.CRED_PERSIST_LOCAL_MACHINE,
			0,
			None,
			None,
			"ChessBeacon",
		)
		if not self._advapi.CredWriteW(ctypes.byref(credential), 0):
			error = ctypes.get_last_error()
			raise OSError(error, "Could not save ChessBeacon credentials")

	def delete(self, target: str) -> None:
		if not self._advapi.CredDeleteW(target, self.CRED_TYPE_GENERIC, 0):
			error = ctypes.get_last_error()
			if error != self.ERROR_NOT_FOUND:
				raise OSError(error, "Could not delete ChessBeacon credentials")
