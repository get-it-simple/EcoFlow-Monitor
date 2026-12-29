import ctypes
from ctypes import wintypes
import hashlib
import logging
from pathlib import Path
import sys
from typing import Literal

from ecoflow_monitor.adapters.elevation_windows import ShellExecuteInfo, close_handle, kernel32


PerformanceCounterSetupStatus = Literal["registered", "unregistered", "cancelled", "unavailable", "setup_missing"]

_HELPER = "EcoFlowMonitorCounterSetup.exe"
_BUNDLE_DIRECTORY = "performance-counters"
_SOURCE_DIRECTORY = Path("build") / _BUNDLE_DIRECTORY
_ERROR_CANCELLED = 1223
_INVALID_HANDLE = wintypes.HANDLE(-1).value
logger = logging.getLogger(__name__)


def _setup_package() -> tuple[Path, str]:
    if getattr(sys, "frozen", False):
        root = getattr(sys, "_MEIPASS", None)
        digest = getattr(sys, "_ecoflow_counter_setup_sha256", None)
        if root is None or digest is None:
            raise FileNotFoundError("Packaged counter setup resources are missing")
        return Path(root) / _BUNDLE_DIRECTORY / _HELPER, digest
    directory = Path(__file__).resolve().parents[2] / _SOURCE_DIRECTORY
    helper = directory / _HELPER
    return helper, helper.with_suffix(".sha256").read_text(encoding="ascii").strip()


def _open_readonly(path: Path):
    api = kernel32()
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    handle = api.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


def _run_setup(executable: Path, unregister: bool = False) -> int:
    ole = ctypes.WinDLL("ole32")
    ole.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole.CoInitializeEx.restype = ctypes.c_long
    result = ole.CoInitializeEx(None, 0x6)
    if result < 0:
        raise OSError(result, "Initialize counter setup COM apartment")
    try:
        return _launch_setup(executable, "--unregister" if unregister else None)
    finally:
        ole.CoUninitialize()


def _launch_setup(executable: Path, parameters: str | None = None) -> int:
    api = kernel32()
    api.GetSystemDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    api.GetSystemDirectoryW.restype = wintypes.UINT
    system_directory = ctypes.create_unicode_buffer(32768)
    if not 0 < api.GetSystemDirectoryW(system_directory, len(system_directory)) < len(system_directory):
        raise ctypes.WinError(ctypes.get_last_error())
    info = ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40 | 0x100 | 0x400
    info.lpVerb = "runas"
    info.lpFile = str(executable)
    info.lpParameters = parameters
    info.lpDirectory = system_directory.value
    info.nShow = 0
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell.ShellExecuteExW.restype = wintypes.BOOL
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not info.hProcess:
        raise OSError("Counter setup returned no process handle")
    try:
        api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        api.WaitForSingleObject.restype = wintypes.DWORD
        if api.WaitForSingleObject(info.hProcess, 0xFFFFFFFF) != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        exit_code = wintypes.DWORD()
        api.GetExitCodeProcess.argtypes = [wintypes.HANDLE, wintypes.LPDWORD]
        api.GetExitCodeProcess.restype = wintypes.BOOL
        if not api.GetExitCodeProcess(info.hProcess, ctypes.byref(exit_code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return exit_code.value
    finally:
        close_handle(info.hProcess)


def _run_counter_setup(unregister: bool) -> PerformanceCounterSetupStatus:
    if sys.platform != "win32":
        return "unavailable"
    try:
        helper, digest = _setup_package()
        handle = _open_readonly(helper)
        try:
            with helper.open("rb") as binary:
                if hashlib.file_digest(binary, "sha256").hexdigest() != digest:
                    logger.warning("Performance counter setup binary failed integrity validation")
                    return "unavailable"
            result = _run_setup(helper, unregister=True) if unregister else _run_setup(helper)
        finally:
            close_handle(handle)
    except FileNotFoundError:
        return "setup_missing"
    except (OSError, UnicodeError) as exc:
        if getattr(exc, "winerror", None) == _ERROR_CANCELLED:
            return "cancelled"
        logger.warning("Performance counter setup failed (%s)", getattr(exc, "winerror", None))
        return "unavailable"
    if result == 0:
        return "unregistered" if unregister else "registered"
    logger.warning("Performance counter setup exited with code %d", result)
    return "unavailable"


def register_performance_counters() -> PerformanceCounterSetupStatus:
    return _run_counter_setup(unregister=False)


def unregister_performance_counters() -> PerformanceCounterSetupStatus:
    return _run_counter_setup(unregister=True)
