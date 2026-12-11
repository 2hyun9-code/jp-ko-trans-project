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

"""게임 치트 설치·제거 — '쯔꾸르 치트 설치기'(CheatInstaller.cs)를 그대로 옮긴 것.

지원 엔진과 치트:
  · RPG Maker MV / MZ → paramonos 치트 UI(``cheat/`` 폴더) + ``js/main.js`` 에 한 줄 삽입 (Ctrl+C)
  · RPG Maker VX Ace  → KCheat 스크립트를 넣은 ``Data/KCheatScripts.rvdata2`` + Game.ini 한 줄 (F7)
  · Unity Mono        → BepInEx 5 + UnityExplorer (F7)
  · Unity IL2CPP      → BepInEx 6 be.793 + UnityExplorer IL2CPP (F7)

파일 단위 동작은 C# 판과 **바이트까지 같게** 맞췄습니다(시험으로 대조). 다른 점은 하나:

## 번역기의 '런타임 번역'(XUnity)과 같이 쓸 때

둘 다 BepInEx 를 씁니다. 예전에는 둘 다 '내가 넣은 BepInEx 는 내가 지운다' 고만 생각해서,
  · 치트를 지우면 winhttp.dll 을 지워 BepInEx 를 꺼 버려 **번역이 소리 없이 사라졌고**,
  · 런타임 번역을 지우면 BepInEx 를 통째로 지워 **UnityExplorer 가 죽었습니다.**
이제는 한쪽을 지울 때 다른 쪽이 남아 있으면 BepInEx 는 그대로 두고 **주인 자리를 넘깁니다** —
나중에 마지막으로 지우는 쪽이 BepInEx 까지 치웁니다. (반대편은 runtime.uninstall)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path

# ── 공통 ────────────────────────────────────────────────────────────────────

MARK_BEGIN = "// [AUTO-CHEAT-INJECT] begin"
MARK_END = "// [AUTO-CHEAT-INJECT] end"
MAIN_BACKUP = "main.js.cheat_backup"
DATA_DIRNAME = "치트데이터"

ENGINE_NAMES = {
    "MZ": "RPG Maker MZ", "MV": "RPG Maker MV", "VXAce": "RPG Maker VX Ace",
    "VX": "RPG Maker VX", "XP": "RPG Maker XP", "R2k": "RPG Maker 2000/2003",
    "Packed": "패킹된 게임 (exe 안에 파일이 숨겨짐)",
}
SUPPORTED = {"MV", "MZ", "VXAce", "UnityMono", "UnityIL2CPP"}


class CheatError(Exception):
    pass


def _noop(_msg: str) -> None:
    pass


@dataclass
class Info:
    engine: str = "Unknown"      # MZ MV VXAce VX XP R2k Packed UnityMono UnityIL2CPP Unknown
    root: str = ""               # MV/MZ: index.html·js/ 가 있는 폴더(www), 그 밖: 게임 폴더
    arch: str = ""               # 유니티: x64 / x86
    detail: str = ""

    @property
    def is_unity(self) -> bool:
        return self.engine in ("UnityMono", "UnityIL2CPP")

    @property
    def supported(self) -> bool:
        return self.engine in SUPPORTED

    @property
    def open_key(self) -> str:
        return "Ctrl+C" if self.engine in ("MV", "MZ") else "F7"

    @property
    def name(self) -> str:
        if self.engine == "UnityMono":
            return f"Unity (Mono, {self.arch})"
        if self.engine == "UnityIL2CPP":
            return f"Unity (IL2CPP, {self.arch})"
        return ENGINE_NAMES.get(self.engine, "알 수 없음")


def data_dir() -> Path | None:
    """치트 묶음 폴더(``치트데이터``). exe 옆 → 소스 옆 → 번역기 폴더 순으로 찾습니다."""
    cands = []
    env = os.environ.get("GAMELOC_CHEAT_DIR")
    if env:
        cands.append(Path(env))
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).resolve().parent / DATA_DIRNAME)
    here = Path(__file__).resolve()
    cands += [here.parents[1] / DATA_DIRNAME, here.parents[2] / DATA_DIRNAME]
    for c in cands:
        if c.is_dir():
            return c
    return None


def package_status() -> dict:
    """무엇이 갖춰졌는지(화면에 보여 줄 용도)."""
    d = data_dir()
    if d is None:
        return {"dir": "", "mvmz": False, "vxace": False, "unity_missing": list(UNITY_PKGS)}
    return {"dir": str(d),
            "mvmz": (d / "mvmz" / "cheat" / "init" / "import.js").is_file(),
            "vxace": (d / "vxace" / VX_CHEAT_FILE).is_file(),
            "unity_missing": [n for n in UNITY_PKGS if not (d / "unity" / n).is_dir()]}


def _has(folder: Path, pattern: str) -> bool:
    try:
        return folder.is_dir() and any(folder.glob(pattern))
    except OSError:
        return False


def _read_text(p: Path) -> str:
    try:
        return p.read_bytes().decode("utf-8", "replace")
    except OSError:
        return ""


# ── 엔진 판별 (Core.Detect) ────────────────────────────────────────────────

def detect(path: str | os.PathLike) -> Info:
    info = Info()
    s = str(path or "").strip().strip('"')
    if not s:
        info.detail = "경로가 비어 있습니다."
        return info
    p = Path(s)
    if p.is_file():
        p = p.parent
    if not p.is_dir():
        info.detail = f"폴더를 찾을 수 없습니다: {p}"
        return info
    p = p.resolve()

    # 사용자가 js 폴더 같은 하위 폴더를 골랐을 수도 있어 위쪽도 봅니다
    cands, cur = [], p
    for _ in range(3):
        cands += [cur, cur / "www"]
        if cur.parent == cur:
            break
        cur = cur.parent
    for c in cands:
        if (c / "js" / "rmmz_core.js").is_file():
            info.engine, info.root = "MZ", str(c)
            return info
        if (c / "js" / "rpg_core.js").is_file():
            info.engine, info.root = "MV", str(c)
            return info

    if _unity_detect(p, info):
        return info

    root = p
    if _find_ini(root) is None and _find_ini(root.parent) is not None:
        root = root.parent
    info.root = str(root)
    ini = _find_ini(root) or (root / "Game.ini")
    ini_text = _read_text(ini) if ini.is_file() else ""
    low = ini_text.lower()
    data = root / "Data"
    if _has(root, "*.rgss3a") or _has(data, "*.rvdata2") or "rgss3" in low:
        info.engine = "VXAce"
    elif _has(root, "*.rgss2a") or _has(data, "*.rvdata") or "rgss2" in low:
        info.engine = "VX"
    elif _has(root, "*.rgssad") or _has(data, "*.rxdata") or "rgss1" in low:
        info.engine = "XP"
    elif (root / "RPG_RT.exe").is_file() or (root / "RPG_RT.ldb").is_file():
        info.engine = "R2k"
    elif (root / "package.nw").is_file() or (root / "nw.pak").is_file() or _has(root, "*.exe"):
        info.engine = "Packed"
    return info


def is_installed(info: Info) -> bool:
    if info.engine == "VXAce":
        return vx_is_installed(Path(info.root))
    if info.is_unity:
        return unity_is_installed(Path(info.root))
    if info.engine not in ("MV", "MZ"):
        return False
    root = Path(info.root)
    main = root / "js" / "main.js"
    if not main.is_file():
        return False
    t = _read_text(main)
    return ((MARK_BEGIN in t or "cheat/init/import.js" in t)
            and (root / "cheat" / "init" / "import.js").is_file())


def install(info: Info, log=_noop, demosaic: bool = True) -> None:
    if not info.supported:
        raise CheatError(f"{info.name}: 이 엔진용 치트는 없습니다 (쯔꾸르 MV/MZ/VX Ace, 유니티만 지원).")
    if info.engine == "VXAce":
        vx_install(Path(info.root), log)
    elif info.is_unity:
        unity_install(info, log, demosaic)
    else:
        mvmz_install(info, log)


def uninstall(info: Info, log=_noop) -> None:
    if info.engine == "VXAce":
        vx_uninstall(Path(info.root), log)
    elif info.is_unity:
        unity_uninstall(info, log)
    elif info.engine in ("MV", "MZ"):
        mvmz_uninstall(info, log)
    else:
        raise CheatError(f"{info.name}: 이 엔진용 치트는 없습니다.")


# ── MV / MZ ─────────────────────────────────────────────────────────────────

def _copy_dir(src: Path, dst: Path) -> int:
    n = 0
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file():
            shutil.copyfile(f, dst / f.name)
            n += 1
    for d in src.iterdir():
        if d.is_dir():
            n += _copy_dir(d, dst / d.name)
    return n


def _cheat_version(path: Path) -> str:
    try:
        return str(json.loads(path.read_text("utf-8-sig")).get("version") or "")
    except (OSError, ValueError, AttributeError):
        return ""


_OPEN_KEY_RE = re.compile(r"(toggleCheatModal:\{shortcut:)([`'\"])c\2")


def _ctrl_c_default(js: Path, log=_noop) -> None:
    """치트 창 여는 키의 **기본값**을 C → Ctrl+C 로 (예전 v1 처럼).

    v2 는 처음 켤 때 이 기본값으로 ``cheat-settings/shortcuts.json`` 을 만들고, 그 뒤로는 그 파일을
    읽습니다. 그래서 치트가 스스로 새 판으로 업데이트해도(cheat.js 가 바뀌어도) Ctrl+C 가 남습니다.
    이미 그 파일이 있는 게임은 사용자가 정한 키를 그대로 둡니다.
    """
    try:
        t = js.read_text("utf-8")
    except OSError:
        return
    new, n = _OPEN_KEY_RE.subn(lambda m: f"{m.group(1)}{m.group(2)}ctrl c{m.group(2)}", t, count=1)
    if n:
        js.write_text(new, "utf-8")
        log("치트 창 여는 키: Ctrl + C")


def mvmz_install(info: Info, log=_noop) -> None:
    root = Path(info.root)
    main = root / "js" / "main.js"
    if not main.is_file():
        raise CheatError(f"main.js 를 찾을 수 없습니다: {main}")
    d = data_dir()
    src = d / "mvmz" if d else None
    if src is None or not (src / "cheat" / "init" / "import.js").is_file():
        raise CheatError("치트 묶음(치트데이터\\mvmz\\cheat)을 찾지 못했습니다. "
                         "자동번역기 폴더 옆에 '치트데이터' 폴더가 있는지 확인하세요.")
    ver = src / "cheat-version-description.json"
    new_v, old_v = _cheat_version(ver), _cheat_version(root / "cheat-version-description.json")
    if (root / "cheat" / "init" / "import.js").is_file() and old_v != new_v:
        # v1 → v2 처럼 판이 바뀌면 파일 구성이 통째로 다릅니다. 덮어쓰면 옛 파일이 남아 섞이므로
        # cheat 폴더를 비우고 새로 넣습니다. 치트 설정(cheat-settings)은 폴더 밖이라 그대로입니다.
        shutil.rmtree(root / "cheat")
        log(f"치트 {old_v or '예전 판'} → {new_v} 로 바꿉니다 (예전 cheat 폴더를 비움, 설정은 그대로)")
    n = _copy_dir(src / "cheat", root / "cheat")
    log(f"cheat 폴더 복사 완료 ({n}개 파일, {new_v or '버전 모름'}) → {root / 'cheat'}")
    _ctrl_c_default(root / "cheat" / "cheat.js", log)
    if ver.is_file():
        shutil.copyfile(ver, root / "cheat-version-description.json")

    # main.js 는 통째로 바꾸지 않고 한 줄만 넣습니다(게임마다 main.js 가 달라서).
    raw = main.read_bytes()
    text = raw.decode("utf-8-sig", "replace")
    if MARK_BEGIN in text or "cheat/init/import.js" in text:
        log("main.js 는 이미 치트가 적용되어 있습니다. (cheat 파일만 갱신)")
        return
    backup = root / "js" / MAIN_BACKUP
    if not backup.is_file():
        shutil.copyfile(main, backup)
        log(f"원본 백업: {backup}")
    inject = (MARK_BEGIN + "\r\n"
              "(function(){var s=document.createElement('script');s.type='text/javascript';"
              "s.src='cheat/init/import.js';s.async=false;document.body.appendChild(s);})();\r\n"
              + MARK_END + "\r\n")
    if info.engine == "MV":
        # MV: 플러그인 로드 바로 뒤(원본 치트와 같은 순서)
        m = re.search(r"PluginManager\.setup\(\s*\$plugins\s*\)\s*;?", text)
        if m:
            patched = text[:m.end()] + "\r\n\r\n" + inject + text[m.end():]
        else:
            patched = inject + "\r\n" + text
    else:
        # MZ: 맨 앞(엔진 스크립트보다 먼저)
        patched = inject + "\r\n" + text
    main.write_bytes(patched.encode("utf-8"))
    log(f"main.js 패치 완료: {main}")


def mvmz_uninstall(info: Info, log=_noop) -> None:
    root = Path(info.root)
    main = root / "js" / "main.js"
    backup = root / "js" / MAIN_BACKUP
    if backup.is_file():
        shutil.copyfile(backup, main)
        backup.unlink()
        log("main.js 원본 복구 완료")
    elif main.is_file():
        t = main.read_bytes().decode("utf-8-sig", "replace")
        a, b = t.find(MARK_BEGIN), t.find(MARK_END)
        if a >= 0 and b > a:
            t = t[:a] + t[b + len(MARK_END):]
            main.write_bytes(t.encode("utf-8"))
            log("main.js 에서 치트 코드 제거 완료")
        elif "cheat/init/import.js" in t:
            log("※ main.js 가 다른 방식(수동 설치)으로 바뀌어 있어 자동 복구하지 못했습니다. "
                "게임 원본 main.js 로 교체하세요.")
        else:
            log("main.js 에 치트 코드가 없습니다.")
    cheat_dir = root / "cheat"
    if (cheat_dir / "init" / "import.js").is_file():
        shutil.rmtree(cheat_dir)
        log("cheat 폴더 삭제 완료")
    ver = root / "cheat-version-description.json"
    if ver.is_file():
        ver.unlink()


# ── VX Ace (원래 파이썬 설치기 '치트_설치_프로그램.py' 그대로) ─────────────────

VX_CHEAT_FILE = "치트_스크립트.rb"
VX_ENTRY_NAME = "만능 치트 (KCheat)"
VX_NEW_NAME = "KCheatScripts.rvdata2"
VX_NEW_INI = b"Data\\" + VX_NEW_NAME.encode("ascii")
VX_INI_BACKUP = ".kcheat_backup"
VX_DEFAULT_SCRIPTS = b"Data\\Scripts.rvdata2"


class _RSym:
    def __init__(self, name):
        self.name = name


class _RStr:
    def __init__(self, data):
        self.data = data


class _MarshalReader:
    def __init__(self, data: bytes):
        self.b, self.p, self.syms, self.objs = data, 0, [], []

    def byte(self):
        if self.p >= len(self.b):
            raise CheatError("스크립트 파일이 중간에 끊겨 있습니다.")
        v = self.b[self.p]
        self.p += 1
        return v

    def read(self, n):
        v = self.b[self.p:self.p + n]
        if n < 0 or len(v) != n:
            raise CheatError("스크립트 파일이 중간에 끊겨 있습니다.")
        self.p += n
        return v

    def long(self):
        c = self.byte()
        if c > 127:
            c -= 256
        if c == 0:
            return 0
        if 5 < c < 128:
            return c - 5
        if -129 < c < -5:
            return c + 5
        v = 0
        if c > 0:
            for i in range(c):
                v |= self.byte() << (8 * i)
            return v
        c = -c
        for i in range(c):
            v |= self.byte() << (8 * i)
        return v - (1 << (8 * c))

    def load(self):
        if self.read(2) != b"\x04\x08":
            raise CheatError("VX Ace 스크립트 파일이 아닙니다.")
        return self.obj()

    def obj(self):
        t = chr(self.byte())
        if t == "0":
            return None
        if t == "T":
            return True
        if t == "F":
            return False
        if t == "i":
            return self.long()
        if t == ":":
            s = self.read(self.long())
            self.syms.append(s)
            return _RSym(s)
        if t == ";":
            return _RSym(self.syms[self.long()])
        if t == '"':
            s = _RStr(self.read(self.long()))
            self.objs.append(s)
            return s
        if t == "I":
            o = self.obj()
            for _ in range(self.long()):
                self.obj()
                self.obj()
            return o
        if t == "[":
            a = []
            self.objs.append(a)
            for _ in range(self.long()):
                a.append(self.obj())
            return a
        if t == "@":
            return self.objs[self.long()]
        if t == "l":
            sign = self.byte()
            n = self.long()
            v = int.from_bytes(self.read(n * 2), "little")
            self.objs.append(v)
            return v if sign == ord("+") else -v
        raise CheatError(f"스크립트 파일에 모르는 형식이 있습니다: {t!r}")


def _w_long(v: int) -> bytes:
    if v == 0:
        return b"\x00"
    if 0 < v < 123:
        return bytes([v + 5])
    if -124 < v < 0:
        return bytes([(v - 5) & 0xFF])
    for n in range(1, 5):
        if 0 < v < (1 << (8 * n)):
            return bytes([n]) + v.to_bytes(n, "little")
        if v < 0 and v >= -(1 << (8 * n)):
            return bytes([256 - n]) + (v + (1 << (8 * n))).to_bytes(n, "little")
    raise CheatError("숫자가 너무 큽니다.")


def _w_int(v: int) -> bytes:
    if -(1 << 30) <= v < (1 << 30):
        return b"i" + _w_long(v)
    sign = b"+" if v >= 0 else b"-"
    v = abs(v)
    n = (v.bit_length() + 15) // 16
    return b"l" + sign + _w_long(n) + v.to_bytes(n * 2, "little")


def load_scripts(data: bytes) -> list:
    top = _MarshalReader(data).load()
    if not isinstance(top, list):
        raise CheatError("스크립트 파일 모양이 이상합니다.")
    out = []
    for e in top:
        if not (isinstance(e, list) and len(e) >= 3):
            raise CheatError("스크립트 파일 모양이 이상합니다.")
        sid = e[0] if isinstance(e[0], int) and not isinstance(e[0], bool) else 0
        name = e[1].data if isinstance(e[1], _RStr) else b""
        code = e[2].data if isinstance(e[2], _RStr) else zlib.compress(b"")
        out.append([sid, name, code])
    return out


def dump_scripts(entries: list) -> bytes:
    out = bytearray(b"\x04\x08[")
    out += _w_long(len(entries))
    sym_written = False
    for sid, name, code in entries:
        out += b"[" + _w_long(3)
        out += _w_int(sid)
        out += b'I"' + _w_long(len(name)) + name + _w_long(1)
        if sym_written:
            out += b";" + _w_long(0)
        else:
            out += b":" + _w_long(1) + b"E"
            sym_written = True
        out += b"T"
        out += b'"' + _w_long(len(code)) + code
    return bytes(out)


def _rgss3a_decrypt(buf: bytes, key: int) -> bytes:
    n = len(buf)
    full = n // 4
    ints = struct.unpack_from("<%dI" % full, buf, 0)
    res = []
    for v in ints:
        res.append(v ^ key)
        key = (key * 7 + 3) & 0xFFFFFFFF
    out = bytearray(struct.pack("<%dI" % full, *res))
    kb = struct.pack("<I", key)
    for i in range(n - full * 4):
        out.append(buf[full * 4 + i] ^ kb[i])
    return bytes(out)


def rgss3a_read(path: Path, want_name: str) -> bytes | None:
    data = Path(path).read_bytes()
    if len(data) < 12 or data[:6] != b"RGSSAD":
        raise CheatError("암호화 파일 모양이 이상합니다.")
    if data[7] != 3:
        raise CheatError("VX Ace 용 암호화 파일이 아닙니다.")
    key = (struct.unpack_from("<I", data, 8)[0] * 9 + 3) & 0xFFFFFFFF
    kb = struct.pack("<I", key)
    p = 12
    want = want_name.replace("/", "\\").lower()
    while p + 16 <= len(data):
        off, size, fkey, nlen = [x ^ key for x in struct.unpack_from("<IIII", data, p)]
        p += 16
        if off == 0:
            break
        nb = bytearray(data[p:p + nlen])
        p += nlen
        for i in range(len(nb)):
            nb[i] ^= kb[i % 4]
        name = nb.decode("utf-8", "replace").replace("/", "\\").lower()
        if name == want:
            return _rgss3a_decrypt(data[off:off + size], fkey)
    return None


def _find_ini(folder: Path) -> Path | None:
    try:
        files = [f for f in Path(folder).iterdir() if f.is_file() and f.suffix.lower() == ".ini"]
    except OSError:
        return None
    cands = []
    for f in files:
        try:
            if b"[game]" in f.read_bytes().lower():
                cands.append(f)
        except OSError:
            continue
    if not cands:
        return None
    for f in cands:
        if f.name.lower() == "game.ini":
            return f
    return cands[0]


def _ini_get_scripts(raw: bytes) -> bytes | None:
    for line in raw.split(b"\n"):
        s = line.strip()
        if s.lower().startswith(b"scripts="):
            return s.split(b"=", 1)[1].strip()
    return None


def _ini_set_scripts(raw: bytes, value: bytes) -> bytes:
    nl = b"\r\n" if b"\r\n" in raw else b"\n"
    lines = raw.split(nl)
    for i, line in enumerate(lines):
        if line.strip().lower().startswith(b"scripts="):
            lines[i] = b"Scripts=" + value
            return nl.join(lines)
    for i, line in enumerate(lines):
        if line.strip().lower() == b"[game]":
            lines.insert(i + 1, b"Scripts=" + value)
            return nl.join(lines)
    return raw + nl + b"[Game]" + nl + b"Scripts=" + value + nl


class _VxGame:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        ini = _find_ini(self.folder)
        if ini is None:
            raise CheatError("이 폴더에서 Game.ini 를 찾지 못했습니다.")
        self.ini_path = ini
        self.backup_path = Path(str(ini) + VX_INI_BACKUP)
        stem = ini.stem.lower()
        arcs = sorted(f for f in self.folder.iterdir() if f.is_file() and f.suffix.lower() == ".rgss3a")
        self.archive = next((a for a in arcs if a.stem.lower() == stem), arcs[0] if arcs else None)
        self.ini_raw = ini.read_bytes()
        self.new_scripts_path = self.folder / "Data" / VX_NEW_NAME

    def installed(self) -> bool:
        cur = _ini_get_scripts(self.ini_raw) or b""
        return VX_NEW_NAME.lower().encode() in cur.lower()

    def original_scripts_value(self) -> bytes:
        if self.backup_path.is_file():
            return _ini_get_scripts(self.backup_path.read_bytes()) or VX_DEFAULT_SCRIPTS
        v = _ini_get_scripts(self.ini_raw)
        if v and VX_NEW_NAME.lower().encode() in v.lower():
            return VX_DEFAULT_SCRIPTS
        return v or VX_DEFAULT_SCRIPTS

    def read_original_scripts(self) -> tuple[bytes, str]:
        value = self.original_scripts_value().decode("utf-8", "replace")
        if self.archive is not None:
            d = rgss3a_read(self.archive, value)
            if d is not None:
                return d, f"암호화 파일({self.archive.name}) 안"
        parts = [x for x in re.split(r"[\\/]", value) if x]
        p = self.folder.joinpath(*parts)
        if p.is_file():
            return p.read_bytes(), value
        raise CheatError(f"게임 스크립트 파일({value})을 찾지 못했습니다.")

    def write_ini(self, raw: bytes) -> None:
        self.ini_path.write_bytes(raw)
        self.ini_raw = raw


def _vx_cheat_code() -> bytes:
    d = data_dir()
    path = d / "vxace" / VX_CHEAT_FILE if d else None
    if path is None or not path.is_file():
        raise CheatError(f"'{VX_CHEAT_FILE}'(치트데이터\\vxace)를 찾지 못했습니다.")
    code = path.read_bytes()
    if code.startswith(b"\xef\xbb\xbf"):
        code = code[3:]
    return code.replace(b"\r\n", b"\n")


def build_vx_scripts(original: bytes, cheat_code: bytes) -> tuple[bytes, int, int]:
    entries = load_scripts(original)
    entries = [e for e in entries if e[1].decode("utf-8", "replace") != VX_ENTRY_NAME]
    pos = None
    for i, e in enumerate(entries):
        try:
            code = zlib.decompress(e[2])
        except zlib.error:
            continue
        # 게임을 시작하는 첫 스크립트(rgss_main) 바로 위에
        if re.search(rb"^\s*rgss_main\b", code, re.M) or re.search(rb"\$scene\.main\s+until", code):
            pos = i
            break
    if pos is None:
        pos = max(len(entries) - 1, 0)
    used = {e[0] for e in entries}
    sid = 31415926
    while sid in used:
        sid += 1
    entries.insert(pos, [sid, VX_ENTRY_NAME.encode("utf-8"), zlib.compress(cheat_code)])
    return dump_scripts(entries), pos, len(entries)


# 같은 새 스크립트 파일(KCheatScripts.rvdata2)에 함께 들어가는 것들. 순서대로 rgss_main 위에 끼웁니다.
VX_KONAME_ENTRY = "한글 이름 입력 (자동번역기)"
VX_EXTRA_ORDER = (VX_ENTRY_NAME, VX_KONAME_ENTRY)


def vx_extras(folder: Path) -> dict[str, bytes]:
    """지금 새 스크립트 파일에 들어 있는 우리 것들 {이름: 코드}."""
    try:
        g = _VxGame(folder)
        if not (g.installed() and g.new_scripts_path.is_file()):
            return {}
        out = {}
        for _sid, name, code in load_scripts(g.new_scripts_path.read_bytes()):
            n = name.decode("utf-8", "replace")
            if n in VX_EXTRA_ORDER:
                out[n] = zlib.decompress(code)
        return out
    except Exception:                                   # noqa: BLE001
        return {}


def build_vx_scripts_multi(original: bytes, extras: dict[str, bytes]) -> tuple[bytes, int, int]:
    entries = load_scripts(original)
    entries = [e for e in entries if e[1].decode("utf-8", "replace") not in VX_EXTRA_ORDER]
    pos = None
    for i, e in enumerate(entries):
        try:
            code = zlib.decompress(e[2])
        except zlib.error:
            continue
        if re.search(rb"^\s*rgss_main\b", code, re.M) or re.search(rb"\$scene\.main\s+until", code):
            pos = i
            break
    if pos is None:
        pos = max(len(entries) - 1, 0)
    used = {e[0] for e in entries}
    sid = 31415926
    at = pos
    for name in VX_EXTRA_ORDER:
        if name not in extras:
            continue
        while sid in used:
            sid += 1
        used.add(sid)
        entries.insert(at, [sid, name.encode("utf-8"), zlib.compress(extras[name])])
        at += 1
    return dump_scripts(entries), pos, len(entries)


def vx_rebuild(folder: Path, extras: dict[str, bytes], log=_noop) -> None:
    """우리 것들(extras)만 넣은 새 스크립트 파일을 다시 만듭니다. 비면 원래대로 돌립니다."""
    if not extras:
        _vx_restore(folder, log)
        return
    game = _VxGame(folder)
    if game.archive is not None:
        log(f"암호화 파일: {game.archive.name} (그대로 두고 스크립트만 꺼내 씀)")
    original, where = game.read_original_scripts()
    new_data, pos, total = build_vx_scripts_multi(original, extras)
    check = {n.decode("utf-8", "replace"): zlib.decompress(c) for _s, n, c in load_scripts(new_data)
             if n.decode("utf-8", "replace") in VX_EXTRA_ORDER}
    if check != extras:
        raise CheatError("새 스크립트 파일을 확인하다 문제가 생겼습니다.")
    game.new_scripts_path.parent.mkdir(parents=True, exist_ok=True)
    game.new_scripts_path.write_bytes(new_data)
    if not game.backup_path.is_file():
        shutil.copy2(game.ini_path, game.backup_path)
        log(f"Game.ini 백업: {game.backup_path}")
    game.write_ini(_ini_set_scripts(game.ini_raw, VX_NEW_INI))
    log(f"스크립트 생성 완료 (원래 스크립트: {where}, {total}개 중 {pos + 1}번째부터 "
        + " · ".join(n for n in VX_EXTRA_ORDER if n in extras) + " 삽입)")


def vx_is_installed(folder: Path) -> bool:
    return VX_ENTRY_NAME in vx_extras(folder)


def vx_install(folder: Path, log=_noop) -> None:
    extras = vx_extras(folder)
    extras[VX_ENTRY_NAME] = _vx_cheat_code()
    vx_rebuild(folder, extras, log)
    log("Game.ini 의 Scripts= 를 Data\\KCheatScripts.rvdata2 로 변경")


def vx_uninstall(folder: Path, log=_noop) -> None:
    extras = vx_extras(folder)
    extras.pop(VX_ENTRY_NAME, None)
    if extras:
        vx_rebuild(folder, extras, log)
        log("치트만 뺐습니다 (한글 이름 입력은 그대로 둡니다).")
        return
    _vx_restore(folder, log)
    log("(게임 폴더의 KCheat.dat / KCheatQuick.rvdata2 는 치트 설정·빠른저장 파일이라 남겨 둡니다. "
        "필요 없으면 지워도 됩니다)")


def _vx_restore(folder: Path, log=_noop) -> None:
    game = _VxGame(folder)
    if game.backup_path.is_file():
        orig = _ini_get_scripts(game.backup_path.read_bytes())
        if orig is None:
            nl = b"\r\n" if b"\r\n" in game.ini_raw else b"\n"
            new_ini = nl.join(l for l in game.ini_raw.split(nl)
                              if not l.strip().lower().startswith(b"scripts="))
        else:
            new_ini = _ini_set_scripts(game.ini_raw, orig)
    else:
        new_ini = _ini_set_scripts(game.ini_raw, VX_DEFAULT_SCRIPTS)
    game.write_ini(new_ini)
    log("Game.ini 원래대로 복구")
    if game.new_scripts_path.is_file():
        game.new_scripts_path.unlink()
        log(f"{VX_NEW_NAME} 삭제")
    if game.backup_path.is_file():
        game.backup_path.unlink()


# ── Unity (BepInEx + UnityExplorer) ─────────────────────────────────────────

MANIFEST_REL = "BepInEx\\cheat_installer_manifest.txt"
UE_PLUGIN_REL = "BepInEx\\plugins\\sinai-dev-UnityExplorer"
UNITY_PKGS = ("BepInEx5_x64", "BepInEx5_x86", "BepInEx6_IL2CPP_x64", "BepInEx6_IL2CPP_x86",
              "UnityExplorer_Mono", "UnityExplorer_IL2CPP", "Demosaic_Mono", "Demosaic_IL2CPP")
# 모자이크 제거 플러그인(소스: 소스코드\demosaic). 설정 파일은 플러그인이 2초마다 다시 읽습니다.
DEMOSAIC_REL = "BepInEx\\plugins\\Gameloc-Demosaic"
DEMOSAIC_CFG = "BepInEx\\config\\gameloc_demosaic.txt"
DEMOSAIC_KEYS = ("mosaic", "mozaic", "mozaiku", "mosaik", "モザイク", "censor",
                 "pixelate", "pixelation", "pixelize")
SKIP_ROOT_FILES = {"changelog.txt"}      # 게임 자체 파일과 겹칠 수 있어 생략
RUNTIME_ADDED = "__gameloc_runtime__.txt"   # 번역기의 런타임 번역(XUnity)이 넣은 것 목록


def _p(root: Path, rel: str) -> Path:
    return Path(root).joinpath(*[x for x in re.split(r"[\\/]", rel) if x])


def _pe_arch(f: Path) -> str | None:
    try:
        with open(f, "rb") as fh:
            fh.seek(0x3C)
            pe = struct.unpack("<i", fh.read(4))[0]
            fh.seek(pe + 4)
            m = struct.unpack("<H", fh.read(2))[0]
        return {0x8664: "x64", 0x14C: "x86"}.get(m)
    except (OSError, struct.error):
        return None


def _unity_detect(path: Path, info: Info) -> bool:
    roots = [path] + ([path.parent] if path.parent != path else [])
    for root in roots:
        try:
            data_dirs = [d for d in root.iterdir() if d.is_dir() and d.name.endswith("_Data")]
        except OSError:
            continue
        for data in sorted(data_dirs):
            stem = data.name[:-len("_Data")]
            exe = root / (stem + ".exe")
            if not exe.is_file():
                continue
            ga = root / "GameAssembly.dll"
            il2 = ga.is_file() or (data / "il2cpp_data").is_dir()
            managed = data / "Managed"
            mono = any((managed / n).is_file() for n in
                       ("Assembly-CSharp.dll", "UnityEngine.dll", "UnityEngine.CoreModule.dll"))
            if not il2 and not mono:
                continue
            info.engine = "UnityIL2CPP" if il2 else "UnityMono"
            info.root = str(root)
            info.arch = (_pe_arch(ga if il2 else root / "UnityPlayer.dll")
                         or _pe_arch(exe) or "x64")
            return True
    return False


def _pkg(name: str) -> Path | None:
    d = data_dir()
    p = d / "unity" / name if d else None
    return p if p is not None and p.is_dir() else None


def _existing_bepinex(root: Path) -> str | None:
    core = root / "BepInEx" / "core"
    if (core / "BepInEx.Unity.IL2CPP.dll").is_file() or (core / "BepInEx.IL2CPP.dll").is_file():
        return "6il2cpp"
    if (core / "BepInEx.Unity.Mono.dll").is_file():
        return "6mono"
    if (core / "BepInEx.Preloader.dll").is_file() or (core / "BepInEx.dll").is_file():
        return "5"
    return None


def _copy_tree(src: Path, dst_root: Path, rel: str, record: list, top: bool) -> None:
    frm = _p(src, rel) if rel else src
    to = _p(dst_root, rel) if rel else dst_root
    to.mkdir(parents=True, exist_ok=True)
    for f in sorted(frm.iterdir()):
        if f.is_file():
            if top and f.name.lower() in SKIP_ROOT_FILES:
                continue
            shutil.copyfile(f, to / f.name)
            record.append((rel + "\\" if rel else "") + f.name)
    for d in sorted(frm.iterdir()):
        if d.is_dir():
            _copy_tree(src, dst_root, (rel + "\\" if rel else "") + d.name, record, False)


def _read_manifest(root: Path) -> tuple[bool, list]:
    m = _p(root, MANIFEST_REL)
    if not m.is_file():
        return False, []
    lines = m.read_text("utf-8-sig", errors="replace").splitlines()
    by_us = bool(lines) and lines[0].strip() == "bepinex=1"
    return by_us, [l for l in lines[1:] if l.strip()]


def _write_manifest(root: Path, by_us: bool, files: list) -> None:
    seen, out = set(), []
    for f in files:
        k = f.lower()
        if k not in seen:
            seen.add(k)
            out.append(f)
    _p(root, MANIFEST_REL).write_bytes(
        ("\r\n".join(["bepinex=1" if by_us else "bepinex=0"] + out) + "\r\n").encode("utf-8"))


def unity_is_installed(root: Path) -> bool:
    return _p(root, UE_PLUGIN_REL).is_dir() and (Path(root) / "winhttp.dll").is_file()


def demosaic_status(root: Path) -> dict:
    """모자이크 제거: 설치 여부와 설정(켜짐·키·찾을 단어)."""
    root = Path(root)
    st = {"installed": _p(root, DEMOSAIC_REL).is_dir(), "enabled": True, "key": "F8",
          "keywords": list(DEMOSAIC_KEYS)}
    cfg = _p(root, DEMOSAIC_CFG)
    if cfg.is_file():
        words = []
        for line in cfg.read_text("utf-8-sig", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if "=" in s and s.split("=", 1)[0].strip().lower() in ("enabled", "key"):
                k, v = (x.strip() for x in s.split("=", 1))
                if k.lower() == "enabled":
                    st["enabled"] = v not in ("0", "false", "False")
                else:
                    st["key"] = v or "F8"
                continue
            words.append(s)
        st["keywords"] = words
    return st


def demosaic_write(root: Path, enabled: bool = True, keywords=None, key: str = "F8") -> None:
    """설정 파일을 씁니다. 게임이 켜져 있으면 2초 안에 반영됩니다."""
    words = [w.strip() for w in (keywords if keywords is not None else DEMOSAIC_KEYS)]
    words = [w for w in words if w and not w.startswith("#") and "=" not in w]
    key = re.sub(r"[^A-Za-z0-9]", "", key or "") or "F8"
    lines = ["# 자동번역기 모자이크 제거 설정 (번역기 치트 창에서 바꿀 수 있습니다)",
             "# enabled=1 이면 켜짐, 0 이면 꺼짐. 게임 안에서는 key 로 켜고 끕니다.",
             f"enabled={1 if enabled else 0}", f"key={key}",
             "# 이름·재질·셰이더·텍스처에 이 말이 들어가면 숨깁니다 (한 줄에 하나).",
             "# 앞에 - 를 붙이면 그 말이 들어간 것은 건드리지 않습니다 (예: -sensor)."] + words
    cfg = _p(root, DEMOSAIC_CFG)
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))


def _demosaic_remove(root: Path) -> bool:
    d = _p(root, DEMOSAIC_REL)
    had = d.is_dir()
    if had:
        shutil.rmtree(d)
    cfg = _p(root, DEMOSAIC_CFG)
    if cfg.is_file():
        cfg.unlink()
    return had


def unity_install(info: Info, log=_noop, demosaic: bool = True) -> None:
    root = Path(info.root)
    il2 = info.engine == "UnityIL2CPP"
    if (root / "MelonLoader").is_dir():
        raise CheatError("이 게임에는 MelonLoader 가 설치되어 있습니다. BepInEx 와 같이 쓸 수 없으니 "
                         "MelonLoader 를 먼저 지워 주세요.")
    bep_name = ("BepInEx6_IL2CPP_" if il2 else "BepInEx5_") + info.arch
    ue_name = "UnityExplorer_IL2CPP" if il2 else "UnityExplorer_Mono"
    bep_pkg, ue_pkg = _pkg(bep_name), _pkg(ue_name)
    if ue_pkg is None:
        raise CheatError(f"치트데이터\\unity\\{ue_name} 폴더를 찾지 못했습니다.")

    by_us, old_files = _read_manifest(root)
    record: list = []
    existing = _existing_bepinex(root)
    if existing is None:
        if (root / "winhttp.dll").is_file() or (root / "doorstop_config.ini").is_file():
            raise CheatError("게임 폴더에 이미 winhttp.dll / doorstop_config.ini 가 있습니다.\n"
                             "다른 모드 로더가 설치된 것 같아 덮어쓰지 않았습니다.")
        if bep_pkg is None:
            raise CheatError(f"치트데이터\\unity\\{bep_name} 폴더를 찾지 못했습니다.")
        _copy_tree(bep_pkg, root, "", record, True)
        by_us = True
        log(f"BepInEx 설치 완료 ({bep_name}, {len(record)}개 파일)")
    else:
        need = "6il2cpp" if il2 else "5"
        if existing != need:
            raise CheatError(f"게임에 이미 설치된 BepInEx({existing})가 이 게임 방식("
                             f"{'IL2CPP → BepInEx 6' if il2 else 'Mono → BepInEx 5'})과 맞지 않습니다.")
        log("BepInEx 가 이미 설치되어 있어 그대로 사용합니다 ("
            + ("BepInEx 5" if existing == "5" else "BepInEx 6 IL2CPP") + ")")
        if (root / RUNTIME_ADDED).is_file():
            log("  (번역기의 런타임 번역이 넣은 BepInEx 입니다. 둘이 함께 씁니다)")
        if not (root / "winhttp.dll").is_file():
            log("※ winhttp.dll 이 없어 BepInEx 가 꺼져 있습니다. BepInEx 를 다시 켜야 UnityExplorer 가 동작합니다.")

    before = len(record)
    _copy_tree(ue_pkg, root / "BepInEx", "", [], False)
    plugins = ue_pkg / "plugins"
    for f in sorted(plugins.rglob("*")):
        if f.is_file():
            record.append("BepInEx\\" + str(f.relative_to(ue_pkg)).replace("/", "\\"))
    log(f"UnityExplorer 설치 완료 ({len(record) - before}개 파일) → {_p(root, UE_PLUGIN_REL)}")

    demo_pkg = _pkg("Demosaic_IL2CPP" if il2 else "Demosaic_Mono")
    if not demosaic:
        if _demosaic_remove(root):
            log("모자이크 제거를 뺐습니다.")
    elif demo_pkg is None:
        log("※ 치트데이터\\unity 에 모자이크 제거 묶음이 없어 건너뜁니다.")
    else:
        keep = demosaic_status(root) if _p(root, DEMOSAIC_CFG).is_file() else None
        dst = _p(root, DEMOSAIC_REL)
        if dst.is_dir():
            shutil.rmtree(dst)
        _copy_tree(demo_pkg, root / "BepInEx", "", [], False)
        for f in sorted((demo_pkg / "plugins").rglob("*")):
            if f.is_file():
                record.append("BepInEx\\" + str(f.relative_to(demo_pkg)).replace("/", "\\"))
        if keep:            # 다시 설치해도 고쳐 둔 단어·키는 그대로
            demosaic_write(root, keep["enabled"], keep["keywords"], keep["key"])
        else:
            demosaic_write(root)
        record.append(DEMOSAIC_CFG)
        st = demosaic_status(root)
        log(f"모자이크 제거 설치 ({'켜짐' if st['enabled'] else '꺼짐'} · 게임 안에서 {st['key']} 로 켜고 끔)")
    _write_manifest(root, by_us, old_files + record)
    if il2:
        log("※ IL2CPP 게임은 첫 실행 때 BepInEx 준비로 몇 분 걸릴 수 있고, 유니티 기본 파일을 인터넷에서 한 번 받습니다.")


def _norm(rel: str) -> str:
    return rel.replace("/", "\\").strip().lower()


def unity_uninstall(info: Info, log=_noop) -> None:
    root = Path(info.root)
    by_us, files = _read_manifest(root)
    ue = _p(root, UE_PLUGIN_REL)
    if ue.is_dir():
        shutil.rmtree(ue)
        log("UnityExplorer 삭제")
    if _demosaic_remove(root):
        log("모자이크 제거 삭제")
    manifest = _p(root, MANIFEST_REL)
    if not by_us:
        if manifest.is_file():
            manifest.unlink()
        log("BepInEx 는 원래 있던 것이라 그대로 두었습니다.")
        return

    runtime = root / RUNTIME_ADDED
    if runtime.is_file():
        # 번역기의 런타임 번역(XUnity)이 이 BepInEx 위에서 돌고 있습니다. 끄면 번역이 사라지므로
        # 그대로 두고, BepInEx 의 '주인' 을 런타임 번역 쪽으로 넘깁니다(나중에 그쪽을 지울 때 함께 치움).
        gone = (_norm(UE_PLUGIN_REL) + "\\", _norm(DEMOSAIC_REL) + "\\", _norm(DEMOSAIC_CFG))
        mine = [f for f in files if not _norm(f).startswith(gone)]
        listed = runtime.read_text("utf-8", errors="replace").splitlines()
        have = {_norm(x) for x in listed}
        add = [f.replace("\\", "/") for f in mine if _norm(f) not in have]
        runtime.write_text("\n".join(listed + add), "utf-8")
        if manifest.is_file():
            manifest.unlink()
        log("번역기의 런타임 번역이 BepInEx 를 쓰고 있어 BepInEx 는 그대로 두었습니다 "
            "(런타임 번역을 지울 때 함께 지워집니다).")
        return

    plugins = root / "BepInEx" / "plugins"
    others = plugins.is_dir() and any(plugins.iterdir())
    for rel in files:
        if "\\" in rel or "/" in rel:
            continue                    # 게임 폴더 바로 아래 파일(winhttp.dll 등)만
        p = root / rel
        if p.is_file():
            p.unlink()
    if others:
        log("BepInEx\\plugins 에 다른 모드가 있어 BepInEx 폴더는 남겨 두고 winhttp.dll 만 지웠습니다 (BepInEx 꺼짐).")
        if manifest.is_file():
            manifest.unlink()
    else:
        if any(_norm(f).startswith("dotnet\\") for f in files) and (root / "dotnet").is_dir():
            shutil.rmtree(root / "dotnet")
        if (root / "BepInEx").is_dir():
            shutil.rmtree(root / "BepInEx")
        log("BepInEx 완전 삭제 (winhttp.dll, doorstop 설정, BepInEx 폴더)")


def hand_over_from_runtime(root: Path, runtime_files: list[str], log=_noop) -> list[str]:
    """런타임 번역을 지울 때 치트(UnityExplorer)가 남아 있으면, BepInEx 는 남기고 주인을 치트 쪽으로 넘깁니다.

    ``runtime_files`` 는 런타임 번역이 넣은 파일 목록(``/`` 구분). 지워도 되는 것(XUnity 쪽)만 돌려줍니다.
    """
    root = Path(root)
    manifest = _p(root, MANIFEST_REL)
    if not (manifest.is_file() and _p(root, UE_PLUGIN_REL).is_dir()):
        return runtime_files
    xunity, base = [], []
    for rel in runtime_files:
        k = _norm(rel)
        if ("xunity" in k or "autotranslator" in k or k.startswith("bepinex\\translation")
                or k == _norm(RUNTIME_ADDED)):
            xunity.append(rel)
        else:
            base.append(rel)
    if not base:
        return xunity          # BepInEx 는 원래 치트 쪽 것 — 넘길 것이 없습니다
    _by_us, files = _read_manifest(root)
    _write_manifest(root, True, files + [b.replace("/", "\\") for b in base])
    log(f"치트(UnityExplorer)가 BepInEx 를 쓰고 있어 BepInEx 파일 {len(base)}개는 남겼습니다 "
        "(치트를 지울 때 함께 지워집니다).")
    return xunity


def status(path: str) -> dict:
    """화면용: 판별 결과와 설치 상태."""
    info = detect(path)
    return {"engine": info.engine, "name": info.name, "root": info.root, "arch": info.arch,
            "supported": info.supported, "installed": info.supported and is_installed(info),
            "openKey": info.open_key, "detail": info.detail, "packages": package_status(),
            "demosaic": demosaic_status(Path(info.root)) if info.is_unity and info.root else None,
            "koname": _koname_status(path, info)}


def _koname_status(path: str, info: Info) -> dict | None:
    if info.engine not in ("MV", "MZ", "VXAce") or not info.root:
        return None
    try:
        from . import koname
        return koname.status(path)
    except Exception:                                   # noqa: BLE001
        return None
