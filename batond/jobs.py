"""No strays: every helper process Baton starts dies with Baton.

Windows can tie processes to a "job" that is killed when its last handle closes. Baton holds
the only handle, so if Baton exits for any reason (stopped, crashed, killed from Task Manager)
the overlay and any command it runs for the user go with it. Programs Baton opens for the user
(Notepad, Settings) are deliberately not in the job.
"""
from __future__ import annotations

import ctypes
import logging
import subprocess
from ctypes import wintypes

log = logging.getLogger("baton")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll")

CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _Io(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("Io", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]

_job = None


def _get_job():
    global _job
    if _job is None:
        job = kernel32.CreateJobObjectW(None, None)
        info = _Extended()
        info.Basic.LimitFlags = 0x2000      # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            log.warning("could not create the clean-up job (error %s)", ctypes.get_last_error())
            job = 0
        _job = job
    return _job


def end(proc: subprocess.Popen | None) -> None:
    """Stop a helper and everything it started, and wait until it is really gone."""
    if proc is None or proc.poll() is not None:
        return
    try:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10,
                       creationflags=CREATE_NO_WINDOW)
        proc.wait(5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def spawn(cmd, **kw) -> subprocess.Popen:
    """Popen, but the child (and everything it starts) cannot outlive Baton. The child is created
    paused, put in the job, then let go, so nothing it starts can slip out first."""
    job = _get_job()
    flags = kw.pop("creationflags", 0) | CREATE_NO_WINDOW
    if not job:
        return subprocess.Popen(cmd, creationflags=flags, **kw)
    proc = subprocess.Popen(cmd, creationflags=flags | CREATE_SUSPENDED, **kw)
    handle = int(proc._handle)
    if not kernel32.AssignProcessToJobObject(job, handle):
        log.warning("could not tie process %s to Baton (error %s)", proc.pid, ctypes.get_last_error())
    ntdll.NtResumeProcess(handle)
    return proc
