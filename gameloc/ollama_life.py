# Gameloc — 게임 폴더를 넣으면 번역해 주는 도구
# Copyright (C) 2026  하진
#
# 이 프로그램은 자유 소프트웨어입니다. 자유 소프트웨어 재단이 펴낸 GNU 일반
# 공중 사용 허가서 3판 또는 그 이후 판의 조건에 따라 재배포하거나 고칠 수
# 있습니다.
#
# 이 프로그램은 쓸모가 있기를 바라며 배포하지만 어떠한 보증도 하지 않습니다.
# 자세한 내용은 GNU 일반 공중 사용 허가서를 보세요.
# 함께 받은 LICENSE 파일에 전문이 있습니다. <https://www.gnu.org/licenses/>

"""Gameloc 과 **함께 켜지고 함께 꺼지는** Ollama (윈도우 전용).

## 왜 '잡 객체' 인가

검은 창을 X 로 닫으면 파이썬이 정리할 틈 없이 끝납니다. ``atexit`` 도, .bat 의
다음 줄도 돌지 않습니다. 그래서 윈도우에게 맡깁니다: Ollama 프로세스들을
"잡 객체(Job Object)" 에 넣고 ``KILL_ON_JOB_CLOSE`` 를 걸어 두면, 잡을 쥔 이
프로세스(Gameloc)가 **어떻게 끝나든**(X 로 닫기·Ctrl+C·강제 종료) 윈도우가 잡 안의
프로세스를 모두 끝냅니다. 잡 안의 프로세스가 새로 띄우는 자식(모델을 돌리는
llama-server)도 자동으로 같은 잡에 들어갑니다.

Gameloc 자신은 잡에 넣지 않습니다. 넣으면 Gameloc 이 여는 브라우저까지 잡에
들어가, 창을 닫을 때 브라우저도 같이 꺼질 수 있습니다.

끄고 싶으면 환경 변수 ``GAMELOC_KEEP_OLLAMA=1`` 을 두세요.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

INSTALL = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama"
EXE = INSTALL / "ollama.exe"
NAMES = {"ollama app.exe", "ollama.exe", "llama-server.exe"}
URL = "http://127.0.0.1:11434/api/version"
LOG = Path.home() / ".gameloc" / "ollama.log"

CREATE_NO_WINDOW = 0x08000000
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9

_JOB = None            # 이 손잡이가 열려 있는 동안만 Ollama 가 삽니다. 닫지 않습니다.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class _IO(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _Ext(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", _IO),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _k32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                          ctypes.c_void_p, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                             wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def installed() -> bool:
    return sys.platform == "win32" and EXE.is_file()


def running() -> bool:
    try:
        with _OPENER.open(URL, timeout=1.5) as r:
            json.loads(r.read())
        return True
    except Exception:                                   # noqa: BLE001
        return False


def _job(k):
    global _JOB
    if _JOB:
        return _JOB
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "CreateJobObject")
    info = _Ext()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k.SetInformationJobObject(job, JobObjectExtendedLimitInformation,
                                     ctypes.byref(info), ctypes.sizeof(info)):
        raise OSError(ctypes.get_last_error(), "SetInformationJobObject")
    _JOB = job
    return job


def _pids() -> list[int]:
    """Ollama 쪽 프로세스 번호들(이름으로 먼저 고르고, 경로는 붙일 때 확인)."""
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                         text=True, creationflags=CREATE_NO_WINDOW,
                         encoding="mbcs", errors="replace").stdout
    pids = []
    for line in out.splitlines():
        cells = [c.strip('"') for c in line.split('","')]
        if len(cells) >= 2 and cells[0].strip('"').lower() in NAMES:
            try:
                pids.append(int(cells[1]))
            except ValueError:
                pass
    return pids


def _attach_pid(k, job, pid: int) -> bool:
    """Ollama 설치 폴더 안의 실행 파일일 때만 잡에 넣습니다.

    llama-server.exe 는 사용자가 따로 쓰는 llama.cpp 일 수도 있어서, 경로로 가립니다.
    """
    h = k.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE
                      | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return False
        try:
            Path(buf.value).resolve().relative_to(INSTALL.resolve())
        except ValueError:
            return False
        return bool(k.AssignProcessToJobObject(job, h))
    finally:
        k.CloseHandle(h)


def _user_env() -> dict:
    """사용자 환경 변수의 OLLAMA_* (설정을 바꾼 뒤 탐색기를 다시 안 켰어도 맞게)."""
    env = dict(os.environ)
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            i = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                if name.upper().startswith("OLLAMA_"):
                    env[name] = str(val)
                i += 1
    except Exception:                                   # noqa: BLE001
        pass
    return env


LOG_MAX = 20 * 1024 * 1024


def _rotate_log() -> None:
    """기록이 20MB 를 넘으면 ``ollama.log.old`` 로 밀어 둡니다(하나만 남김).

    Ollama 는 번역 한 줄마다 내부 기록을 여러 줄 남겨서, 그냥 덧붙이면 몇 주 만에
    200MB 가 넘었습니다.
    """
    try:
        if LOG.exists() and LOG.stat().st_size > LOG_MAX:
            old = LOG.with_name(LOG.name + ".old")
            old.unlink(missing_ok=True)
            LOG.rename(old)
    except OSError:
        pass                    # 다른 프로그램이 쥐고 있으면 다음에 합니다


def _other_gameloc() -> bool:
    """이 프로그램 말고 **다른 자동번역기(또는 번역기 서버)** 가 켜져 있나.

    켜져 있으면 지금 돌고 있는 Ollama 는 그쪽 것입니다. 이쪽에도 묶으면 이쪽을 닫을 때
    그쪽이 쓰던 Ollama 까지 꺼져 번역이 끊깁니다 — 실제로 그랬습니다.
    """
    me = os.getpid()
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq '자동번역기.exe' -or "
             "($_.Name -like 'python*' -and $_.CommandLine -match 'gameloc\\.(webui|app)') } | "
             "ForEach-Object { $_.ProcessId }"],
            capture_output=True, text=True, timeout=20, creationflags=CREATE_NO_WINDOW,
            encoding="utf-8", errors="replace").stdout
    except Exception:                                   # noqa: BLE001
        return False
    pids = {int(x) for x in out.split() if x.strip().isdigit()}
    try:
        ppid = os.getppid()
    except Exception:                                   # noqa: BLE001
        ppid = -1
    return bool(pids - {me, ppid})


def attach() -> str:
    """Ollama 를 켜고(꺼져 있으면) 이 프로세스의 수명에 묶습니다. 화면에 띄울 한 줄을 돌려줍니다.

    이미 켜져 있는 Ollama 를 **다른 자동번역기가 쓰고 있으면** 묶지 않습니다(그쪽 수명을 따름).
    """
    if not installed() or os.environ.get("GAMELOC_KEEP_OLLAMA") == "1":
        return ""
    try:
        if running() and _other_gameloc():
            return ("  다른 자동번역기가 쓰는 Ollama 를 같이 씁니다(이 창을 닫아도 꺼지지 않고, "
                    "그쪽을 닫으면 꺼집니다).")
        k = _k32()
        job = _job(k)
        started = False
        if not running():
            LOG.parent.mkdir(parents=True, exist_ok=True)
            _rotate_log()
            log = open(LOG, "ab")
            proc = subprocess.Popen(
                [str(EXE), "serve"], cwd=str(INSTALL), env=_user_env(),
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                creationflags=CREATE_NO_WINDOW)
            # 모델을 돌리는 자식은 첫 번역 요청 때 생기므로, 바로 넣으면 빠짐없이 잡힙니다.
            _attach_pid(k, job, proc.pid)
            started = True
            for _ in range(40):
                if running():
                    break
                time.sleep(0.25)
        n = sum(_attach_pid(k, job, pid) for pid in _pids())
        if not n:
            return "  [!] Ollama 를 이 창에 묶지 못했습니다(창을 닫아도 계속 켜져 있습니다)."
        if started:
            return "  Ollama 를 켰습니다. 이 창을 닫으면 Ollama 도 함께 꺼집니다."
        return "  켜져 있던 Ollama 를 이 창에 묶었습니다. 이 창을 닫으면 함께 꺼집니다."
    except Exception as exc:                            # noqa: BLE001
        return f"  [!] Ollama 를 켜거나 묶지 못했습니다: {exc}"
