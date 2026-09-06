"""Run the replay suite on a private Win32 desktop.

The Simple Autoreply suite restarts Jimmy once per scenario, each with a
different settings file. On the operator's own desktop that means ~19 windows
appearing, taking focus and vanishing again -- the machine is unusable for the
length of a run, and every appearance is announced by a screen reader.

A Win32 desktop is the isolation boundary that fixes this properly: windows
created on one are simply not present on another. No focus to steal, no taskbar
button, nothing for a screen reader to see. The suite keeps driving Jimmy the
same way, because the reads it does -- EnumWindows plus WM_GETTEXT/LB_GETTEXT --
enumerate the *calling thread's* desktop, and every thread of a process created
with STARTUPINFO.lpDesktop starts there.

That last part is why this relaunches the whole runner rather than just the
Jimmy processes: a child process with no explicit lpDesktop inherits its
parent's desktop, so putting the runner there puts every Jimmy it spawns there
too, and leaves the runner's own window handles on the same desktop it is
reading from.

Synthetic keyboard input (keybd_event/SendInput) is delivered only to the
interactive input desktop, never to a private one. Nothing here may depend on
it -- see JIMMY_TEST_TX_MODE in WsjtxClient.CheckActive, which replaced the
suite's Alt+C injection for exactly this reason.

Isolation is best-effort: if the desktop cannot be created the runner carries on
where it is, with a warning, rather than refusing to test.
"""

import ctypes
import os
import sys
from ctypes import wintypes

DESKTOP_NAME = "JimmyReplayTest"

# Set in the relaunched child so it does not relaunch itself forever.
_GUARD_VAR = "JIMMY_TEST_DESKTOP"

GENERIC_ALL = 0x10000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESHOWWINDOW = 0x00000001
SW_HIDE = 0
INFINITE = 0xFFFFFFFF


class _StartupInfoW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _quote(arg):
    """Windows command-line quoting for a single argument."""
    if arg and not any(c in arg for c in ' \t"'):
        return arg
    out = '"'
    backslashes = 0
    for ch in arg:
        if ch == "\\":
            backslashes += 1
            continue
        if ch == '"':
            out += "\\" * (backslashes * 2 + 1) + '"'
        else:
            out += "\\" * backslashes + ch
        backslashes = 0
    out += "\\" * (backslashes * 2) + '"'
    return out


def relaunch_on_private_desktop():
    """Re-run this process on a private desktop; returns an exit code, or None.

    None means "carry on here": either we are already the relaunched child, or
    the desktop could not be set up and running visibly beats not running. A
    number means the child ran to completion and the caller should exit with it.
    """
    if os.name != "nt":
        return None
    if os.environ.get(_GUARD_VAR):
        return None

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR,
                                      ctypes.c_void_p, wintypes.DWORD,
                                      wintypes.DWORD, ctypes.c_void_p]

    hdesk = user32.CreateDesktopW(DESKTOP_NAME, None, None, 0, GENERIC_ALL, None)
    if not hdesk:
        print(f"  ! Could not create the private desktop "
              f"(error {ctypes.get_last_error()}); running on this desktop instead.")
        return None

    cmdline = " ".join(_quote(a) for a in [sys.executable] + sys.argv)

    si = _StartupInfoW()
    si.cb = ctypes.sizeof(si)
    si.lpDesktop = DESKTOP_NAME
    # The runner itself is a console program with no windows of its own; hiding
    # is belt and braces in case Python ever shows one.
    si.dwFlags = STARTF_USESHOWWINDOW
    si.wShowWindow = SW_HIDE
    pi = _ProcessInformation()

    env = dict(os.environ)
    env[_GUARD_VAR] = DESKTOP_NAME
    block = "".join(f"{k}={v}\0" for k, v in env.items()) + "\0"
    env_buf = ctypes.create_unicode_buffer(block)

    # bInheritHandles=True so the child writes to this console: console
    # attachment is per-process and independent of which desktop a process runs
    # on, so the operator still sees the output in real time.
    ok = kernel32.CreateProcessW(None, ctypes.create_unicode_buffer(cmdline),
                                 None, None, True, CREATE_UNICODE_ENVIRONMENT,
                                 ctypes.byref(env_buf), None,
                                 ctypes.byref(si), ctypes.byref(pi))
    if not ok:
        print(f"  ! Could not start the runner on the private desktop "
              f"(error {ctypes.get_last_error()}); running on this desktop instead.")
        user32.CloseDesktop(hdesk)
        return None

    print(f"  Running on private desktop '{DESKTOP_NAME}' -- Jimmy's windows will not")
    print("  appear on your desktop and will not take focus.")
    print()

    kernel32.WaitForSingleObject(pi.hProcess, INFINITE)
    code = wintypes.DWORD()
    kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
    kernel32.CloseHandle(pi.hThread)
    kernel32.CloseHandle(pi.hProcess)
    # The desktop goes away once its last window and thread are gone; closing
    # our handle is what lets that happen.
    user32.CloseDesktop(hdesk)
    return int(code.value)
