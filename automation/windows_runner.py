"""Windows 10+ trusted-project process runner, not a security sandbox.

CreateProcessW attaches the job at creation and inherits only explicit stdio
handles. pywin32 handles job accounting and termination. No fallback launch.
"""
from contextlib import ExitStack
import ctypes as C
from ctypes import wintypes as W
import os
import logging
from pathlib import Path
import subprocess
import time

from .verification import ExecutionBlocked, ProcessResult, _hash_file


LOG = logging.getLogger(__name__)


def _await_cleanup(active, exited, drain, pipe_closed, *, timeout=5.0):
    """Do not confuse zero job accounting with a signaled process handle."""
    deadline = time.monotonic() + timeout
    while True:
        had_data = drain()
        if active() == 0 and exited() and pipe_closed():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if not had_data:
            time.sleep(min(0.025, remaining))


class STARTUPINFO(C.Structure):
    _fields_ = [
        ("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR),
        ("lpTitle", W.LPWSTR), ("dwX", W.DWORD), ("dwY", W.DWORD),
        ("dwXSize", W.DWORD), ("dwYSize", W.DWORD), ("dwXCountChars", W.DWORD),
        ("dwYCountChars", W.DWORD), ("dwFillAttribute", W.DWORD),
        ("dwFlags", W.DWORD), ("wShowWindow", W.WORD), ("cbReserved2", W.WORD),
        ("lpReserved2", C.c_void_p), ("hStdInput", W.HANDLE),
        ("hStdOutput", W.HANDLE), ("hStdError", W.HANDLE),
    ]


class STARTUPINFOEX(C.Structure):
    _fields_ = [("StartupInfo", STARTUPINFO), ("lpAttributeList", C.c_void_p)]


class PROCESS_INFORMATION(C.Structure):
    _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE),
                ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]


def available():
    if os.name != "nt":
        return False
    try:
        import sys
        import win32job
        import win32file
        import win32pipe
        import win32event
        import win32process
        import win32api
        import pywintypes
        return sys.getwindowsversion().major >= 10
    except (ImportError, OSError):
        return False


def _create_job():
    """Create a private unnamed job; pywin32's name wrapper rejects None."""
    kernel = C.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes = [C.c_void_p, W.LPCWSTR]
    create.restype = W.HANDLE
    handle = create(None, None)
    if not handle:
        raise C.WinError(C.get_last_error())
    return handle


def _spawn(executable, argv, cwd, env, job, stdin, stdout):
    k = C.WinDLL("kernel32", use_last_error=True)
    init = k.InitializeProcThreadAttributeList
    init.argtypes = [C.c_void_p, W.DWORD, W.DWORD, C.POINTER(C.c_size_t)]
    init.restype = W.BOOL
    update = k.UpdateProcThreadAttribute
    update.argtypes = [C.c_void_p, W.DWORD, C.c_size_t, C.c_void_p, C.c_size_t,
                       C.c_void_p, C.c_void_p]
    update.restype = W.BOOL
    delete = k.DeleteProcThreadAttributeList
    delete.argtypes = [C.c_void_p]
    delete.restype = None
    create = k.CreateProcessW
    create.argtypes = [W.LPCWSTR, W.LPWSTR, C.c_void_p, C.c_void_p, W.BOOL,
                       W.DWORD, C.c_void_p, W.LPCWSTR, C.POINTER(STARTUPINFOEX),
                       C.POINTER(PROCESS_INFORMATION)]
    create.restype = W.BOOL
    length = C.c_size_t()
    init(None, 2, 0, C.byref(length))
    if not length.value:
        raise C.WinError(C.get_last_error())
    buffer = C.create_string_buffer(length.value)
    attrs = C.cast(buffer, C.c_void_p)
    if not init(attrs, 2, 0, C.byref(length)):
        raise C.WinError(C.get_last_error())
    try:
        handles = (W.HANDLE * 2)(int(stdin), int(stdout))
        jobs = (W.HANDLE * 1)(int(job))
        # ProcThreadAttributeValue: input attribute, process scope.
        for key, value in ((0x00020002, handles), (0x0002000D, jobs)):
            if not update(attrs, 0, key, C.cast(value, C.c_void_p),
                          C.sizeof(value), None, None):
                raise C.WinError(C.get_last_error())
        si = STARTUPINFOEX()
        si.StartupInfo.cb = C.sizeof(si)
        si.StartupInfo.dwFlags = 0x100  # STARTF_USESTDHANDLES
        si.StartupInfo.hStdInput = int(stdin)
        si.StartupInfo.hStdOutput = int(stdout)
        si.StartupInfo.hStdError = int(stdout)
        si.lpAttributeList = attrs
        pi = PROCESS_INFORMATION()
        cmd = C.create_unicode_buffer(subprocess.list2cmdline([str(executable), *argv]))
        block = C.create_unicode_buffer("\0".join(
            f"{key}={env[key]}" for key in sorted(env, key=str.casefold)) + "\0\0")
        flags = 0x00080000 | 0x00000400 | 0x08000000  # extended info, Unicode env, no window
        if not create(str(executable), cmd, None, None, True, flags,
                      C.cast(block, C.c_void_p), str(cwd), C.byref(si), C.byref(pi)):
            raise C.WinError(C.get_last_error())
        return pi.hProcess, pi.hThread
    finally:
        delete(attrs)


def run_trusted_windows(command, cwd: Path, scratch: Path, *, timeout: int,
                        max_bytes: int, cancelled=lambda: False,
                        input_path: Path | None = None, launch_env: dict[str, str] | None = None) -> ProcessResult:
    if not available():
        raise ExecutionBlocked("Windows Job Object backend unavailable")
    if timeout <= 0 or max_bytes <= 0:
        raise ValueError("Invalid execution limits")
    if cancelled():
        return ProcessResult("cancelled", None, 0, b"", False, True)
    if command.executable.suffix.casefold() != ".exe":
        raise ExecutionBlocked("Windows runner accepts native .exe entry points only")
    if _hash_file(command.executable) != command.executable_digest:
        raise ExecutionBlocked("Approved executable changed")
    import pywintypes
    import win32api
    import win32event
    import win32file
    import win32job
    import win32pipe
    import win32process
    started = time.monotonic()
    captured = bytearray()
    truncated = False
    status = "blocked"
    code = None
    cleanup = False
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve(strict=True)
    env = {
        "SystemRoot": str(system), "WINDIR": str(system),
        "PATH": os.pathsep.join([str(command.executable.parent), str(system / "System32"), str(system)]),
        "TEMP": str(scratch), "TMP": str(scratch), "HOME": str(scratch),
        "USERPROFILE": str(scratch), "APPDATA": str(scratch), "LOCALAPPDATA": str(scratch),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
    }
    if launch_env is not None:
        env = launch_env
    with ExitStack() as stack:
        job = _create_job()
        stack.callback(win32api.CloseHandle, job)
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        sa = pywintypes.SECURITY_ATTRIBUTES()
        sa.bInheritHandle = True
        read, write = win32pipe.CreatePipe(sa, 0)
        stack.callback(read.Close)
        # PyHANDLE.Close is idempotent; only close a live handle at stack exit.
        stack.callback(lambda: write.Close() if int(write) else None)
        os.set_handle_inheritable(int(read), False)
        stdin = win32file.CreateFile(str(input_path) if input_path is not None else "NUL",
                                    0x80000000, 3, sa, 3, 0, None)
        stack.callback(stdin.Close)
        process = None
        pipe_closed = False
        exited_at = None

        def active():
            return win32job.QueryInformationJobObject(
                job, win32job.JobObjectBasicAccountingInformation)["ActiveProcesses"]

        def drain():
            nonlocal truncated, pipe_closed
            if pipe_closed:
                return False
            try:
                _, available_bytes, _ = win32pipe.PeekNamedPipe(read, 0)
                if available_bytes:
                    _, chunk = win32file.ReadFile(read, min(65536, available_bytes))
                    room = max(0, max_bytes - len(captured))
                    captured.extend(chunk[:room])
                    truncated |= len(chunk) > room
                    return True
            except pywintypes.error as exc:
                if exc.winerror not in (109, 232, 233):
                    raise
                pipe_closed = True
            return False

        try:
            process, thread = _spawn(command.executable, command.arguments, cwd, env, job, stdin, write)
            stack.callback(win32api.CloseHandle, process)
            win32api.CloseHandle(thread)
            # Close parent's inherited write endpoint before draining.
            write.Close()
            while True:
                if cancelled():
                    status = "cancelled"
                    break
                if time.monotonic() - started >= timeout:
                    status = "timeout"
                    break
                had_data = drain()
                if win32event.WaitForSingleObject(process, 0) == 0:
                    code = win32process.GetExitCodeProcess(process)
                    if exited_at is None:
                        exited_at = time.monotonic()
                    # Process signaling and job accounting may settle in either order.
                    # Require both and EOF; allow only a short accounting grace.
                    if active():
                        if time.monotonic() - exited_at >= 0.5:
                            status = "blocked"
                            break
                    elif pipe_closed:
                        status = "pass" if code == 0 else "fail"
                        break
                if not had_data:
                    time.sleep(0.02)
        except (OSError, pywintypes.error) as exc:
            LOG.warning("Windows process operation failed (%s, code=%s)",
                        type(exc).__name__, getattr(exc, "winerror", None))
            status = "blocked"
        finally:
            try:
                if active():
                    win32job.TerminateJobObject(job, 1)
                if process is None:
                    cleanup = active() == 0
                else:
                    # Termination can clear ActiveProcesses before the primary
                    # process handle signals. Wait for both, and inherited pipe EOF.
                    cleanup = _await_cleanup(
                        active, lambda: win32event.WaitForSingleObject(process, 0) == 0,
                        drain, lambda: pipe_closed)
                    if cleanup:
                        code = win32process.GetExitCodeProcess(process)
            except (OSError, pywintypes.error) as exc:
                LOG.warning("Windows process cleanup failed (%s, code=%s)",
                            type(exc).__name__, getattr(exc, "winerror", None))
                cleanup = False
            if not cleanup:
                LOG.warning("Windows job cleanup could not be confirmed")
    if not cleanup:
        status = "blocked"
    return ProcessResult(status, code, int((time.monotonic()-started)*1000),
                         bytes(captured), truncated, cleanup)
