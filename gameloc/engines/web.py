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

"""웹 기술로 직접 만든 게임(Vite·webpack 등으로 묶은 JS + index.html, 흔히 Electron 포장).

정해진 엔진이 없어서 대사는 **묶인 JS 안의 문자열**로 들어 있습니다::

    {k:"say", who:"まゆ", text:"このスカート、…"}          ← 대사
    p.who==="まゆ" … Rs[p.who] …                           ← 같은 이름을 코드가 비교·열쇠로 씀
    `art/stand/${t}_笑顔`                                  ← 그림 파일 이름도 일본어
    JSON.parse('[{"id":"序章","title":"…"}]')               ← JS 문자열 안의 JSON

그래서 **두 겹**으로 옮깁니다.

1. **제자리 바꾸기(webjs)** — 화면에만 쓰이는 게 분명한 칸(``text`` ``title`` …)의 값은 JS 안에서
   **그 자리만** 바꿉니다. 대사는 한 글자씩 찍혀 나오므로 미리 바꿔 둬야 합니다.
   같은 글자가 코드의 비교(``=== "…"``·``case "…"``)에도 나오면 바꾸지 않고 2번으로 보냅니다.
2. **화면에서 바꾸기(webdom)** — 이름·메뉴·방 이름처럼 **코드의 열쇠이기도 한** 글자는 JS 는 그대로
   두고, 화면(DOM)에 그 글자가 통째로 뜰 때만 한국어로 바꿔 보이는 작은 스크립트를 넣습니다.
   게임 논리는 원래 글자를 보므로 깨지지 않습니다. (캔버스에 그리는 글자는 못 바꿉니다)

``${…}`` 가 든 템플릿 문자열(``好感度${n}``)은 코드라 건드리지 않고 개수만 알립니다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .. import jslex
from ..model import Location

CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿]")
# 값이 화면에만 쓰이는 칸 이름(제자리 바꾸기). 소문자로 비교합니다.
STATIC_KEYS = {"text", "title", "desc", "description", "message", "msg", "caption", "hint",
               "help", "tooltip", "subtitle", "summary", "body", "content", "detail", "explain",
               "explanation", "comment", "flavor", "note", "line", "lines", "dialog", "dialogue",
               "say", "speech", "narration", "choice", "choices", "label", "placeholder"}
_PROP_BEFORE = re.compile(r"([A-Za-z_$][\w$]*|\"[^\"\\]{1,40}\"|'[^'\\]{1,40}')\s*:\s*\[?\s*$")
_PATHLIKE = re.compile(r"[/\\]|\.(?:webp|png|jpe?g|gif|svg|ogg|mp3|wav|m4a|mp4|webm|json|js|css|woff2?|ttf|otf)\b", re.I)
SKIP_DIRS = {"node_modules", "__gameloc_backup__", ".git", "electron", "locales", "save"}
DOM_SCRIPT = "gameloc_dom.js"
MARK = "<!-- gameloc:dom -->"


# ── 판별 ────────────────────────────────────────────────────────────────────

def _index_htmls(root: Path) -> list[Path]:
    out = []
    for cand in (root / "index.html", root / "dist" / "index.html", root / "build" / "index.html",
                 root / "www" / "index.html", root / "public" / "index.html"):
        if cand.is_file():
            out.append(cand)
    return out


def _script_srcs(html: Path) -> list[Path]:
    try:
        text = html.read_text("utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for m in re.finditer(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"'?#]+)", text, re.I):
        src = m.group(1)
        if re.match(r"^[a-z]+:", src, re.I):
            continue                        # http: 같은 바깥 주소
        p = (html.parent / src.lstrip("/")).resolve()
        if p.is_file() and p.suffix.lower() in (".js", ".mjs", ".cjs"):
            out.append(p)
    return out


def is_web(root: Path) -> Path | None:
    """``index.html`` 이 자기 폴더의 JS 를 불러오는 웹 게임이면 그 html 이 든 폴더.

    **실제로 있는 JS 를 불러오는 html 을 먼저** 고릅니다. Vite 로 만든 게임은 바깥에 개발용
    ``index.html``(``/src/main.ts`` 를 부름 — 배포본엔 없음)이 남아 있고 진짜는 ``dist/index.html``
    입니다. 개발용을 고르면 화면 바꾸기 스크립트가 쓰이지도 않는 파일에 들어갑니다(실제로 그랬음).
    """
    htmls = _index_htmls(Path(root))
    for html in htmls:
        if _script_srcs(html):
            return html.parent
    for html in htmls:
        if any(html.parent.rglob("*.js")):
            return html.parent
    return None


def js_files(base: Path) -> list[Path]:
    """번역 대상 JS — html 이 불러오는 것 + 같은 폴더 아래의 것(기계용 폴더 제외)."""
    base = Path(base)
    seen, out = set(), []
    for html in [base / "index.html"]:
        for p in _script_srcs(html):
            if p not in seen:
                seen.add(p); out.append(p)
    for p in sorted(base.rglob("*.js")) + sorted(base.rglob("*.mjs")):
        if any(part in SKIP_DIRS for part in p.relative_to(base).parts[:-1]):
            continue
        if p.name == DOM_SCRIPT or p.stat().st_size > 40 * 1024 * 1024:
            continue
        if p.resolve() not in seen:
            seen.add(p.resolve()); out.append(p)
    return out


# ── 뽑기 ────────────────────────────────────────────────────────────────────

def _prop(body: str, lit) -> str | None:
    m = _PROP_BEFORE.search(body[max(0, lit.start - 60):lit.start])
    if not m:
        return None
    return m.group(1).strip("\"'").lower()


def _compared(body: str) -> set[str]:
    """코드가 비교·분기에 쓰는 글자(``=== "x"``, ``"x" ===``, ``case "x":``, ``[“x”]`` 꺼내기)."""
    out = set()
    q = r"([\"'])((?:\\.|(?!\1).){1,80})\1"
    for pat in (r"[!=]==?\s*" + q, q + r"\s*[!=]==?", r"\bcase\s+" + q, r"\[\s*" + q + r"\s*\]",
                r"\.(?:includes|indexOf|startsWith|endsWith|has|get)\(\s*" + q):
        for m in re.finditer(pat, body):
            try:
                out.add(jslex.decode(m.group(2)))
            except Exception:                           # noqa: BLE001
                out.add(m.group(2))
    return out


def _json_strings(obj, path=()):
    """JSON 안의 (경로, 열쇠, 글자) 를 모두."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str):
                yield path + (k,), str(k), v
            else:
                yield from _json_strings(v, path + (k,))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, str):
                yield path + (i,), "", v
            else:
                yield from _json_strings(v, path + (i,))


def _wanted(text: str) -> bool:
    return bool(CJK.search(text)) and not _PATHLIKE.search(text) and len(text) <= 4000


# 화면에 안 나오는 기계용 칸(그림·소리 이름, 번호표). 화면 바꾸기 표에도 넣지 않습니다 — 번역할 시간만 듭니다.
MACHINE_KEYS = {"id", "cg", "bg", "bgm", "se", "sfx_file", "pos", "img", "image", "src", "file", "path",
                "sound", "voice", "anim", "animation", "key", "kind", "type", "sprite", "icon", "face",
                "pose", "expr", "expression", "layer", "class", "classname", "font"}


def _asset_stems(base: Path) -> set[str]:
    """게임 폴더의 그림·소리 파일 이름(확장자 뺀 것). 이 이름 그대로인 글자는 화면 글이 아닙니다."""
    out = set()
    for p in base.rglob("*"):
        if p.suffix.lower() in (".webp", ".png", ".jpg", ".jpeg", ".gif", ".ogg", ".mp3", ".wav",
                                ".m4a", ".mp4", ".webm"):
            out.add(p.stem)
    return out


def _dom_ok(text: str, key: str | None, stems: set[str]) -> bool:
    """화면 바꾸기 표에 넣을 만한가: 기계용 칸·파일 이름·``_`` 이음 이름은 뺍니다."""
    if key and key.lower() in MACHINE_KEYS:
        return False
    return "_" not in text and text not in stems


def extract_entries(base: Path, root: Path, stats: dict | None = None) -> list:
    """``[(글자, Location)]``. ``root`` 는 프로젝트 기준 폴더(위치 경로의 기준)."""
    base, root = Path(base), Path(root)
    stats = stats if stats is not None else {}
    html_rel = str((base / "index.html").relative_to(root)).replace("\\", "/")
    stems = _asset_stems(base)
    out: list = []
    for js in js_files(base):
        try:
            body = js.read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = str(js.relative_to(root)).replace("\\", "/")
        compared = _compared(body)
        for lit in jslex.literals(body):
            text = lit.text
            if not CJK.search(text):
                continue
            if lit.subst:
                stats["web_template_skipped"] = stats.get("web_template_skipped", 0) + 1
                continue
            t = text.strip()
            if t[:1] in "[{" and len(t) > 20:
                try:
                    data = json.loads(t)
                except ValueError:
                    data = None
                if data is not None:
                    for path, key, val in _json_strings(data):
                        if not _wanted(val):
                            continue
                        if key.lower() in STATIC_KEYS and val not in compared:
                            ptr = f"{lit.start}#" + json.dumps(list(path), ensure_ascii=False)
                            out.append((val, Location(file=rel, kind="webjs", fmt="webjs", ptr=ptr,
                                                      asset=f"JSON.{key}")))
                            stats["web_static"] = stats.get("web_static", 0) + 1
                        elif _dom_ok(val, key, stems):
                            out.append((val, Location(file=html_rel, kind="webdom", fmt="webdom",
                                                      ptr=val, asset=f"화면 · JSON.{key or '목록'}")))
                            stats["web_dom"] = stats.get("web_dom", 0) + 1
                        else:
                            stats["web_machine_skipped"] = stats.get("web_machine_skipped", 0) + 1
                    continue
            if not _wanted(text):
                stats["web_path_skipped"] = stats.get("web_path_skipped", 0) + 1
                continue
            prop = _prop(body, lit)
            if prop in STATIC_KEYS and text not in compared:
                out.append((text, Location(file=rel, kind="webjs", fmt="webjs", ptr=str(lit.start),
                                           asset=prop)))
                stats["web_static"] = stats.get("web_static", 0) + 1
            elif _dom_ok(text, prop, stems):
                out.append((text, Location(file=html_rel, kind="webdom", fmt="webdom", ptr=text,
                                           asset="화면" + (f" · {prop}" if prop else ""))))
                stats["web_dom"] = stats.get("web_dom", 0) + 1
            else:
                stats["web_machine_skipped"] = stats.get("web_machine_skipped", 0) + 1
    return out


# ── 넣기 ────────────────────────────────────────────────────────────────────

def _set_path(obj, path, value):
    cur = obj
    for k in path[:-1]:
        cur = cur[k]
    old = cur[path[-1]]
    if not isinstance(old, str):
        raise jslex.Unsafe(f"JSON 경로 {path} 가 글자가 아닙니다")
    cur[path[-1]] = value


def patch_js(text: str, edits: dict[str, str]) -> tuple[str, int]:
    """``{ptr: 새 글자}`` 를 **그 자리에만** 넣습니다. ptr 은 ``시작위치`` 또는 ``시작위치#[JSON경로]``.

    바꾼 뒤 다시 읽어 문자열 개수와 바꾼 자리의 값을 확인하고, 하나라도 어긋나면 ``Unsafe``.
    """
    lits = {l.start: l for l in jslex.literals(text)}
    plain: dict[int, str] = {}
    nested: dict[int, list] = {}
    for ptr, new in edits.items():
        head, _, tail = ptr.partition("#")
        start = int(head)
        if start not in lits or lits[start].subst:
            raise jslex.Unsafe(f"{start} 자리에 문자열이 없습니다(원본이 바뀌었나요?)")
        if tail:
            nested.setdefault(start, []).append((json.loads(tail), new))
        else:
            plain[start] = new
    expect: dict[int, str] = {}
    for start, new in plain.items():
        expect[start] = new
    for start, items in nested.items():
        lit = lits[start]
        data = json.loads(lit.text)
        for path, new in items:
            _set_path(data, path, new)
        expect[start] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    pieces, last = [], 0
    for start in sorted(expect):
        lit = lits[start]
        pieces.append(text[last:lit.start])
        pieces.append(lit.quote + jslex.encode(expect[start], lit.quote) + lit.quote)
        last = lit.end
    pieces.append(text[last:])
    out = "".join(pieces)
    # 확인: 문자열 개수가 같고, 바꾼 자리는 바꾼 값, 나머지는 그대로
    before = jslex.literals(text)
    after = jslex.literals(out)
    if len(before) != len(after):
        raise jslex.Unsafe("문자열 개수가 바뀌었습니다")
    want = iter(sorted(expect))
    nxt = next(want, None)
    for b, a in zip(before, after):
        if b.start == nxt:
            if a.text != expect[nxt]:
                raise jslex.Unsafe("바꾼 자리를 다시 읽으니 값이 다릅니다")
            nxt = next(want, None)
        elif a.text != b.text:
            raise jslex.Unsafe("바꾸지 않은 문자열이 달라졌습니다")
    for start, items in nested.items():
        json.loads(expect[start])
    return out, sum(len(v) for v in nested.values()) + len(plain)


_DOM_JS = r"""/* gameloc: 화면에 뜨는 글자만 바꿔 보입니다(게임 코드는 원래 글자를 그대로 씁니다). */
(function () {
  var M = __MAP__;
  function tr(s) {
    if (!s) return s;
    var t = s.trim();
    if (!t || !Object.prototype.hasOwnProperty.call(M, t)) return s;
    return s.replace(t, M[t]);
  }
  var ATTRS = ["title", "placeholder", "aria-label", "alt", "value"];
  function walk(n) {
    if (!n) return;
    if (n.nodeType === 3) {
      var v = tr(n.nodeValue);
      if (v !== n.nodeValue) n.nodeValue = v;
      return;
    }
    if (n.nodeType !== 1) return;
    var tag = n.tagName;
    if (tag === "SCRIPT" || tag === "STYLE" || tag === "TEXTAREA") return;
    for (var i = 0; i < ATTRS.length; i++) {
      var a = n.getAttribute && n.getAttribute(ATTRS[i]);
      if (a && (ATTRS[i] !== "value" || tag === "BUTTON" || (tag === "INPUT" && /^(button|submit)$/i.test(n.type)))) {
        var b = tr(a);
        if (b !== a) n.setAttribute(ATTRS[i], b);
      }
    }
    for (var c = n.firstChild; c; c = c.nextSibling) walk(c);
  }
  var obs = new MutationObserver(function (ms) {
    for (var i = 0; i < ms.length; i++) {
      var m = ms[i];
      if (m.type === "characterData") walk(m.target);
      else if (m.type === "attributes") walk(m.target);
      else for (var j = 0; j < m.addedNodes.length; j++) walk(m.addedNodes[j]);
    }
  });
  function start() {
    walk(document.body);
    obs.observe(document.documentElement, { childList: true, subtree: true, characterData: true,
      attributes: true, attributeFilter: ATTRS });
    var tt = tr(document.title);
    if (tt !== document.title) document.title = tt;
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
"""


def dom_script(mapping: dict[str, str]) -> str:
    return _DOM_JS.replace("__MAP__", json.dumps(mapping, ensure_ascii=False))


def inject_html(html: str) -> str:
    """``index.html`` 맨 앞쪽(다른 스크립트보다 먼저)에 화면 바꾸기 스크립트를 붙입니다."""
    if MARK in html:
        return html
    tag = f'{MARK}<script src="./{DOM_SCRIPT}"></script>'
    m = re.search(r"<head\b[^>]*>", html, re.I)
    if m:
        return html[:m.end()] + "\n" + tag + html[m.end():]
    return tag + "\n" + html
