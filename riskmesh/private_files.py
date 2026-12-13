"""
Files only their owner may read: the data, its lock, SQLite databases and sandboxes, backups, the
audit signing key and the configuration.

On POSIX the mode is 0600. On Windows the mode bits do nothing and a new file takes the rights of its
folder, which outside the user's profile (e.g. D:\\ or F:\\) usually lets every signed-in user read
and change it. There the file gets a protected access list instead: the current user and SYSTEM
(backup and the operating system), nothing inherited from the folder.
"""

import logging
import os
import sys
from typing import Optional

log = logging.getLogger(__name__)

_sid: Optional[str] = None


def make_private(path: str) -> bool:
    """Only the current user may read or change `path`. False (with a warning) if the file system cannot say."""
    try:
        if sys.platform == "win32":
            _windows(path)
        else:
            os.chmod(path, 0o600)
        return True
    except OSError as e:
        log.warning("Could not limit %s to its owner: %s. Keep it in a folder only you can open.", path, e)
        return False


def make_private_if_exists(*paths: str) -> None:
    for path in paths:
        if os.path.exists(path):
            make_private(path)


if sys.platform == "win32":  # the Windows calls exist there only
    def _user_sid() -> str:
        """The current user's SID, e.g. S-1-5-21-...; asked once."""
        global _sid
        if _sid is None:
            import ctypes
            from ctypes import wintypes
            advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                     ctypes.POINTER(wintypes.DWORD)]
            advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            token = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                size = wintypes.DWORD()
                advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser: asks for the size
                buffer = ctypes.create_string_buffer(size.value)
                if not advapi32.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
                    raise ctypes.WinError(ctypes.get_last_error())
                sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]  # TOKEN_USER starts with the SID pointer
                text = wintypes.LPWSTR()
                if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(sid), ctypes.byref(text)):
                    raise ctypes.WinError(ctypes.get_last_error())
                _sid = text.value or ""
                kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
            finally:
                kernel32.CloseHandle(token)
        return _sid


    def _windows(path: str) -> None:
        import ctypes
        from ctypes import wintypes
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # P: protected, so nothing is inherited from the folder. FA: full access. SY: SYSTEM.
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        advapi32.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        sddl = f"D:P(A;;FA;;;{_user_sid()})(A;;FA;;;SY)"
        descriptor = ctypes.c_void_p()
        if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, 1, ctypes.byref(descriptor), None):  # SDDL_REVISION_1
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            # DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION
            if not advapi32.SetFileSecurityW(os.path.abspath(path), wintypes.DWORD(0x00000004 | 0x80000000), descriptor):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel32.LocalFree(descriptor)
