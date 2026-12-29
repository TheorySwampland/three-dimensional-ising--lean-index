"""Bound a single Lake search, including native allocation and compressed memory."""

import os
import signal
import sys


def guard_project():
    if sys.platform == "linux":
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = 384 * 1024**2
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    elif sys.platform == "darwin":
        supervise(192)


def supervise(limit_mib):
    # Darwin's RLIMIT_AS does not enforce an address space cap. A separate
    # observer also runs while the interpreter is inside a native extension.
    import ctypes
    import time

    usage = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pid_rusage
    words = (ctypes.c_uint64 * 12)()  # rusage_info_v0, ri_phys_footprint at word 9
    if usage(os.getpid(), 0, ctypes.byref(words)) != 0:
        raise SystemExit("lean-find: cannot read process memory usage")
    # Fork before opening any SQLite database or lock, in this single-threaded CLI.
    pid = os.fork()
    if pid == 0:
        return

    def interrupted(signum, frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, interrupted)
    reaped = False
    try:
        while True:
            finished, status = os.waitpid(pid, os.WNOHANG)
            if finished:
                reaped = True
                code = os.waitstatus_to_exitcode(status)
                raise SystemExit(code if code >= 0 else 128 - code)
            if usage(pid, 0, ctypes.byref(words)) == 0 and words[9] > limit_mib * 1024**2:
                raise SystemExit(f"lean-find: project memory exceeded {limit_mib} MiB. "
                                 "Try --cached or narrow the search.")
            time.sleep(0.025)
    finally:
        if not reaped:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
