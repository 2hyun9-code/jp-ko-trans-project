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

"""**프로그램 창**으로 여는 입구(``자동번역기.exe``).

브라우저 탭 대신 전용 창(WebView2)에 같은 화면을 띄웁니다. 창을 닫으면 프로그램이
끝나고, 함께 켠 Ollama 도 꺼집니다(ollama_life 의 잡 객체).

같은 exe 가 두 가지로 돕니다:
  · 그냥 실행          → 서버 + 창
  · ``--isolate-worker`` → 유니티 파일을 읽는 일꾼(isolate.Worker 가 띄움)
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

APP_NAME = "자동번역기"
LOG = Path.home() / ".gameloc" / "app.log"


def _reopen_stdio() -> None:
    """창 프로그램(콘솔 없음)은 sys.stdin/stdout 이 비어 있습니다. 부모가 넘긴 통로에 다시 붙입니다.

    일꾼은 부모와 표준 입출력으로 말을 주고받으므로 이게 없으면 아무 말도 못 합니다.
    """
    if os.name != "nt":
        return
    import ctypes
    import msvcrt

    k32 = ctypes.WinDLL("kernel32")
    k32.GetStdHandle.restype = ctypes.c_void_p
    for which, attr, flags, mode in ((-10, "stdin", os.O_RDONLY, "r"),
                                     (-11, "stdout", os.O_WRONLY, "w")):
        if getattr(sys, attr) is not None:
            continue
        handle = k32.GetStdHandle(which)
        if not handle or handle == ctypes.c_void_p(-1).value:
            continue
        fd = msvcrt.open_osfhandle(handle, flags)
        setattr(sys, attr, open(fd, mode, encoding="utf-8", errors="replace",
                                buffering=1 if mode == "w" else -1))


def _log_to_file() -> None:
    """창 프로그램에서는 print 가 갈 곳이 없습니다. 기록 파일로 보냅니다(문제 생기면 여기를 봅니다)."""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 5 * 1024 * 1024:
            LOG.replace(LOG.with_suffix(".log.old"))
        f = open(LOG, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    if sys.stdout is None:
        sys.stdout = f
    if sys.stderr is None:
        sys.stderr = f


def _hide_child_consoles() -> None:
    """창 프로그램이 띄우는 powershell·tasklist 같은 명령에 **검은 창이 번쩍이지 않게** 합니다.

    폴더 고르기 대화상자는 powershell 로 띄우는데, 콘솔 없는 프로그램에서 그걸 부르면
    빈 검은 창이 잠깐씩 뜹니다. 대화상자 자체는 그대로 보입니다.
    """
    if os.name != "nt":
        return
    import subprocess

    no_window = 0x08000000
    original = subprocess.Popen.__init__

    def patched(self, *args, **kwargs):
        if not kwargs.get("creationflags"):
            kwargs["creationflags"] = no_window
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = patched


def _message(text: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x40)
    except Exception:                                   # noqa: BLE001
        pass


def _worker() -> None:
    _reopen_stdio()
    # 부모와 주고받는 말은 언제나 UTF-8. 그대로 두면 윈도우 기본(cp949)으로 쓰다가
    # 일본어·특수문자(BOM 등)에서 멈춰, 사용자 화면에 오류 창이 떴습니다.
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                               # noqa: BLE001
            pass
    try:
        from gameloc import isolate
        isolate._serve()
    except BaseException:                               # noqa: BLE001
        # 일꾼은 화면이 없습니다. 오류 창을 띄우지 말고 조용히 끝납니다
        # (부모가 '일꾼이 멈췄다' 로 알아보고 그 파일만 건너뜁니다).
        os._exit(1)


def _gui() -> None:
    frozen = getattr(sys, "frozen", False)
    if frozen:
        _log_to_file()
        _hide_child_consoles()

    from gameloc import webui, ollama_life

    httpd, url, _port = webui.start_server()
    print(f"[{APP_NAME}] {url}", flush=True)
    msg = ollama_life.attach()
    if msg:
        print(msg.strip(), flush=True)
    server = threading.Thread(target=httpd.serve_forever, daemon=True)
    server.start()

    try:
        import webview
    except ImportError:
        webview = None
    if webview is None:
        # 창을 띄울 부품이 없으면 브라우저로라도 엽니다(프로그램은 계속 돕니다).
        import webbrowser
        webbrowser.open(url)
        _message("프로그램 창을 띄우는 부품을 찾지 못해 브라우저로 열었습니다.\n"
                 "다 쓰셨으면 작업 관리자에서 자동번역기를 끄세요.")
        server.join()
        return

    window = webview.create_window(APP_NAME, url, width=1360, height=900,
                                   min_size=(900, 600), text_select=True)
    try:
        webview.start(private_mode=False)
    except Exception as exc:                            # noqa: BLE001
        # WebView2 가 없는 PC 등. 브라우저로 넘깁니다.
        import webbrowser
        print(f"[{APP_NAME}] 창을 못 띄움: {exc}", flush=True)
        webbrowser.open(url)
        _message("프로그램 창(WebView2)을 띄우지 못해 브라우저로 열었습니다.\n"
                 "다 쓰셨으면 작업 관리자에서 자동번역기를 끄세요.")
        server.join()
        return
    finally:
        del window
    # 창을 닫았습니다 — 저장하고 끝냅니다(함께 켠 Ollama 는 프로그램이 끝나면 꺼집니다).
    try:
        webui.STATE.save()
    finally:
        httpd.shutdown()


def main() -> None:
    if "--isolate-worker" in sys.argv:
        _worker()
    else:
        _gui()


if __name__ == "__main__":
    main()
