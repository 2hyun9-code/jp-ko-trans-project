"""쯔꾸르 게임 이름 입력 화면에서 한글을 쓸 수 있게 합니다.

· MV / MZ : ``js/plugins/GamelocHangulName.js`` 를 넣고 ``js/plugins.js`` 목록에 한 줄 답니다.
            키보드(한글 입력기)로 바로 치기 + 화면 자판 첫 쪽을 한글 자모로.
· VX Ace  : 치트와 같은 새 스크립트 파일(Data\\KCheatScripts.rvdata2)에 스크립트 하나를 더 넣습니다.
            VX Ace 는 윈도우 입력기를 못 받아 화면 자판만. 한글 글꼴이 없으면 한글만 윈도우 글꼴로.

엔진 파일(rpg_*.js, rmmz_*.js, 원래 Scripts)은 건드리지 않습니다.
소스: ``gameloc/bundled/GamelocHangulName.js``, ``gameloc/bundled/gameloc_hangul_name.rb``.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import cheat

MV_NAME = "GamelocHangulName"            # plugins.js 의 name (확장자 없음)
MV_FILE = MV_NAME + ".js"
VX_FILE = "gameloc_hangul_name.rb"
BUNDLED = Path(__file__).resolve().parent / "bundled"
ENGINES = {"MV", "MZ", "VXAce"}


def _noop(_m: str) -> None:
    pass


def _source(name: str) -> bytes:
    p = BUNDLED / name
    if not p.is_file():
        raise cheat.CheatError(f"한글 이름 입력 파일({name})을 찾지 못했습니다.")
    data = p.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.replace(b"\r\n", b"\n")


# ── MV / MZ ──────────────────────────────────────────────────────────────
def mv_targets(root: Path) -> tuple[Path, Path]:
    """(플러그인 파일, plugins.js)."""
    for base in (Path(root), Path(root) / "www"):
        js = base / "js"
        if (js / "plugins.js").is_file():
            return js / "plugins" / MV_FILE, js / "plugins.js"
    raise cheat.CheatError("js/plugins.js 를 찾지 못했습니다.")


def register(text: str) -> str:
    """plugins.js 목록 맨 뒤에 한 줄. 이미 있으면 그대로."""
    if re.search(r'"name"\s*:\s*"%s"' % MV_NAME, text):
        return text
    entry = ('{"name":"%s","status":true,"description":"한글 이름 입력 (자동번역기)",'
             '"parameters":{}}' % MV_NAME)
    at = text.rfind("]")
    if at < 0:
        raise cheat.CheatError("plugins.js 에서 플러그인 목록을 찾지 못했습니다.")
    head = text[:at].rstrip()
    comma = "" if head.endswith("[") else ","
    return f"{head}{comma}\n{entry}\n{text[at:]}"


def unregister(text: str) -> str:
    out = [ln for ln in text.splitlines() if f'"{MV_NAME}"' not in ln]
    body = "\n".join(out)
    body = re.sub(r",(\s*\])", r"\1", body)
    return body + ("\n" if text.endswith("\n") else "")


_HANGUL_HINT = re.compile(r"ㄱ\s*['\",]?\s*['\"]?ㄲ|hangul|한글|jamo|자모|\\u3131|0x3131|0xAC00|\\uac00",
                          re.I)


def other_hangul_plugin(root: Path) -> str | None:
    """이미 켜져 있는 **다른** 한글 이름 입력 플러그인의 이름(있으면).

    한국어 패치가 된 게임에는 ``한글이름입력창1MZ.js`` 같은 것이 이미 들어 있는 경우가 많습니다.
    우리 것까지 넣으면 둘이 같은 화면을 고쳐서 글자가 깨졌습니다(``마undefined``).
    """
    try:
        _plugin, host = mv_targets(root)
    except cheat.CheatError:
        return None
    text = host.read_text("utf-8", errors="replace")
    folder = host.parent / "plugins"
    for m in re.finditer(r'"name"\s*:\s*"([^"]+)"\s*,\s*"status"\s*:\s*true', text):
        name = m.group(1)
        if name == MV_NAME:
            continue
        f = folder / (name + ".js")
        try:
            src = f.read_text("utf-8", errors="replace")
        except OSError:
            continue
        if ("Window_NameInput" in src or "Window_NameEdit" in src) and _HANGUL_HINT.search(src):
            return name
    return None


def vx_other_hangul(root: Path) -> str | None:
    """VX Ace 원래 스크립트 안에 이미 있는 한글 이름 입력 스크립트의 이름(있으면)."""
    import zlib
    try:
        original, _where = cheat._VxGame(Path(root)).read_original_scripts()
        entries = cheat.load_scripts(original)
    except Exception:                                   # noqa: BLE001
        return None
    for _sid, name, code in entries:
        n = name.decode("utf-8", "replace")
        if n in cheat.VX_EXTRA_ORDER:
            continue
        try:
            src = zlib.decompress(code).decode("utf-8", "replace")
        except zlib.error:
            continue
        if ("Window_NameInput" in src or "Window_NameEdit" in src) and _HANGUL_HINT.search(src):
            return n or "(이름 없는 스크립트)"
    return None


def mv_installed(root: Path) -> bool:
    try:
        plugin, host = mv_targets(root)
    except cheat.CheatError:
        return False
    return plugin.is_file() and f'"{MV_NAME}"' in host.read_text("utf-8", errors="replace")


def mv_install(root: Path, log=_noop, *, before_write=None) -> list[Path]:
    """넣습니다. ``before_write(path)`` 는 plugins.js 를 고치기 전에 불립니다(번역 적용의 백업용).
    새로 만든 파일 목록을 돌려줍니다."""
    plugin, host = mv_targets(root)
    other = other_hangul_plugin(root)
    if other:
        log(f"이 게임에는 이미 한글 이름 입력 플러그인({other})이 있어 넣지 않았습니다.")
        if plugin.is_file() or f'"{MV_NAME}"' in host.read_text("utf-8", errors="replace"):
            mv_uninstall(root, _noop)          # 예전에 넣은 우리 것은 빼 둡니다(둘이 부딪힘)
        return []
    text = host.read_text("utf-8", errors="replace")
    wired = register(text)
    plugin.parent.mkdir(parents=True, exist_ok=True)
    plugin.write_bytes(_source(MV_FILE))
    if wired != text:
        if before_write:
            before_write(host)
        host.write_text(wired, "utf-8")
    log(f"한글 이름 입력 추가 → {plugin.relative_to(root)}")
    return [plugin]


def mv_uninstall(root: Path, log=_noop) -> None:
    plugin, host = mv_targets(root)
    text = host.read_text("utf-8", errors="replace")
    clean = unregister(text)
    if clean != text:
        host.write_text(clean, "utf-8")
    if plugin.is_file():
        plugin.unlink()
    log("한글 이름 입력을 뺐습니다.")


# ── 공통 ─────────────────────────────────────────────────────────────────
def status(path: str) -> dict:
    info = cheat.detect(path)
    ok = info.engine in ENGINES and bool(info.root)
    installed = False
    if ok:
        root = Path(info.root)
        installed = (cheat.VX_KONAME_ENTRY in cheat.vx_extras(root)) if info.engine == "VXAce" \
            else mv_installed(root)
    other = None
    if ok:
        other = vx_other_hangul(Path(info.root)) if info.engine == "VXAce" \
            else other_hangul_plugin(Path(info.root))
    return {"supported": ok, "installed": installed, "engine": info.engine,
            "keyboard": False, "other": other}


def install(path: str, log=_noop) -> None:
    info = cheat.detect(path)
    if info.engine not in ENGINES:
        raise cheat.CheatError("한글 이름 입력은 쯔꾸르 MV · MZ · VX Ace 게임에만 넣을 수 있습니다.")
    root = Path(info.root)
    if info.engine == "VXAce":
        extras = cheat.vx_extras(root)
        other = vx_other_hangul(root)
        if other:
            log(f"이 게임에는 이미 한글 이름 입력 스크립트({other})가 있어 넣지 않았습니다.")
            if extras.pop(cheat.VX_KONAME_ENTRY, None) is not None:
                cheat.vx_rebuild(root, extras, _noop)
            return
        extras[cheat.VX_KONAME_ENTRY] = _source(VX_FILE)
        cheat.vx_rebuild(root, extras, log)
        log("한글 이름 입력 추가 (VX Ace · 화면 자판)")
    else:
        mv_install(root, log)


def uninstall(path: str, log=_noop) -> None:
    info = cheat.detect(path)
    if info.engine not in ENGINES:
        return
    root = Path(info.root)
    if info.engine == "VXAce":
        extras = cheat.vx_extras(root)
        if extras.pop(cheat.VX_KONAME_ENTRY, None) is None:
            log("한글 이름 입력이 들어 있지 않습니다.")
            return
        cheat.vx_rebuild(root, extras, log)
        log("한글 이름 입력을 뺐습니다.")
    else:
        mv_uninstall(root, log)
