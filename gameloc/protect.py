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

"""제어문자 보호.

게임 텍스트는 순수한 문장이 아닙니다. RPG Maker 대사에는 ``\\V[1]``(변수),
``\\N[1]``(주인공 이름), ``\\C[3]``(색), ``\\!``(입력 대기) 같은 코드가 박혀 있고,
전투 메시지에는 ``%1``, ``%2`` 자리표시자가 들어갑니다. 번역기에 그대로 넣으면
번역기가 이것들을 번역하거나, 띄어쓰기를 바꾸거나, 통째로 지워버립니다.
그러면 게임이 깨집니다.

그래서 보내기 전에 코드를 자리표시 토큰으로 바꾸고, 받은 뒤 되돌립니다.
되돌리다 토큰이 하나라도 사라졌으면 **그 번역은 버립니다** — 깨진 번역을
자동으로 집어넣는 것보다 사람이 손대게 두는 편이 낫습니다.
"""

from __future__ import annotations

import re

# 토큰은 번역기가 건드리지 않을 만큼 낯설고, 문장 부호로 오해하지 않을 모양이어야
# 합니다. 유니코드 홑화살괄호 + 숫자 조합이 실측상 가장 잘 살아남았습니다.
TOKEN = "\u27e6{}\u27e7"
TOKEN_RE = re.compile(r"\u27e6\s*(\d+)\s*\u27e7")

# 게임이 불러 쓰는 파일 이름. 문장 한가운데 있어도 번역되면 안 됩니다.
# 신고가 가장 많던 사고입니다 — "번역 후 그림이 안 나온다".
FILE_EXT = ("png", "jpg", "jpeg", "webp", "gif", "bmp", "tga",
            "ogg", "mp3", "wav", "m4a", "ttf", "otf", "mp4", "webm")

PATTERNS = [
    r"\\[A-Za-z]+\d*\[[^\]]*\]",   # \V[1] \N[1] \C[3] \I[64]  (이름에 숫자: \F2[x] \M2[y])
    r"\\[.|!^><$}{\\]",         # \. \| \! \^ \> \< \$ \{ \} \\
    r"\\[A-Za-z]+",             # \G \PX 등
    r"%\d+",                    # %1 %2  (RPG Maker 메시지 서식)
    # 중괄호 태그. 전에는 \w+ 만 받아서 {image=emo/happy.png}
    # {color=#ff0000} {w=1.0} 이 그대로 번역기에 갔습니다 — = / . # 이
    # 들어가면 안 걸렸기 때문입니다.
    #
    # 다만 **안에 뭐가 있든** 잡으면 JSON 덩어리까지 삼킵니다.
    # RPG Maker 의 plugins.js 는 {"nameHint":"主人公の…"} 처럼 생겼는데,
    # 그걸 통째로 가려 버리면 그 안의 대사를 영영 못 봅니다.
    # 태그에는 빈칸도 따옴표도 없습니다. 그것으로 가릅니다.
    r"\{[^{}\s\n\"']{1,60}\}",
    r"<[^<>\n]{1,60}>",          # <color=#fff> 같은 태그
    # 화자 태그 ``*[#[Reia]#]*``. 안의 이름(Player 등)이 번역되면 게임이 화자를 못 찾습니다.
    # 바로 뒤의 <?Exp=Face1> 같은 태그와 붙어 토큰 하나로 묶입니다.
    r"\*\[#\[[^\[\]\n]{1,40}\]#\]\*",
    # 확장자가 붙은 덩어리. 이름이 img 든 bg 든 상관없이 잡습니다.
    r"[^\s\"'<>{}\[\]()]*\.(?:%s)\b" % "|".join(FILE_EXT),
]

# 렌파이는 [player] 처럼 대괄호로 이름을 넣습니다. 다른 엔진에서는
# [1] 같은 평범한 글이 걸릴 수 있어 **렌파이일 때만** 켭니다.
RENPY_PATTERNS = [r"\[[^\[\]\n]{1,40}\]"]

# 줄 안에 박힌 줄바꿈. 번역기(특히 크롬 내장 번역·무료 구글 번역)가 이걸 공백으로
# 바꾸거나 지워 버립니다. RPG Maker/Tyrano 대사창은 보통 자동 줄바꿈이라 줄 수가
# 바뀌어도 크게 문제되지 않지만, 유니티 TMP 는 **자동 크기가 아닌 고정 칸에 줄마다
# 따로 그리는 UI(능력치 패널처럼)** 가 흔해서, 줄 수가 곧 화면 배치입니다. 줄이
# 뭉개지면 칸을 넘친 줄이 잘려 보입니다(RJ01700968:
# "信頼:   0\n好き:   0\nえっち:   0" 가 한 줄 "신뢰: 0 좋아요: 0 성별: 0" 로 뭉개짐).
# 그래서 **유니티일 때만** 줄바꿈도 다른 제어문자처럼 토큰으로 가리고, 사라지면
# 그 번역을 버리고 원문을 남깁니다. RPG Maker 대사에 흔한
# ``…【이름】\n본문…`` 같은 줄바꿈까지 지키라고 하면 잘 되던 번역이 쓸데없이
# 더 자주 버려집니다 — 그래서 다른 엔진은 그대로 둡니다.
UNITY_PATTERNS = [r"\r?\n"]

# 붙어 있는 제어문자는 **토큰 하나**로 묶습니다. ``\FH[ON]\F2[rand_1_1]\M2[yes]【セレナ】`` 처럼
# 대사 앞에 코드가 줄줄이 붙은 줄이 번역기를 지나면서 토큰이 합쳐지거나 지워져, 그 줄이
# 통째로 "제어문자가 사라졌습니다" 로 버려졌습니다(RJ01670083, 302줄).
CODE_RE = re.compile("(?:%s)+" % "|".join(PATTERNS))
RENPY_RE = re.compile("(?:%s)+" % "|".join(PATTERNS + RENPY_PATTERNS))
UNITY_RE = re.compile("(?:%s)+" % "|".join(PATTERNS + UNITY_PATTERNS))


def _re_for(engine: str) -> "re.Pattern[str]":
    if engine == "renpy":
        return RENPY_RE
    if engine == "unity":
        return UNITY_RE
    return CODE_RE


# ``화자*대사*명령`` 꼴 대사 (RJ01692614: ``Player*What now?*ViewMoveTo:135,3``,
# ``*Time: …*BlackScreen*``). 앞의 화자와 뒤의 명령을 번역하면 게임이 못 알아봅니다.
# 화자가 있거나 뒤에 명령이 있을 때만 걸어서, 별표가 든 평범한 문장은 그대로 둡니다.
_STAR = re.compile(
    r"^(?P<head>[A-Za-z][A-Za-z0-9_]{0,15}\*|\*)(?P<body>[^*\n].*?)"
    r"(?P<tail>(?:\*[A-Za-z][A-Za-z0-9_]*(?::[\w,.\-]+)?)+\*?)?$", re.S)


def _split_star(text: str):
    m = _STAR.match(text)
    if not m:
        return None
    head, tail = m.group("head"), m.group("tail") or ""
    if head == "*" and not tail:
        return None
    return head, m.group("body"), tail


def mask(text: str, *, engine: str = "") -> tuple[str, list[str]]:
    """제어문자를 토큰으로 바꾼 문자열과, 원래 조각들을 돌려줍니다."""
    codes: list[str] = []

    def sub(m: re.Match) -> str:
        codes.append(m.group(0))
        return TOKEN.format(len(codes) - 1)

    parts = _split_star(text) if engine == "unity" else None
    if parts:
        head, body, tail = parts
        out = ""
        if head:
            codes.append(head)
            out += TOKEN.format(len(codes) - 1)
        out += _re_for(engine).sub(sub, body)
        if tail:
            codes.append(tail)
            out += TOKEN.format(len(codes) - 1)
        return out, codes
    return _re_for(engine).sub(sub, text), codes


def unmask(text: str, codes: list[str]) -> str:
    """토큰 자리에 원래 조각을 되돌려 넣습니다."""
    def sub(m: re.Match) -> str:
        i = int(m.group(1))
        return codes[i] if 0 <= i < len(codes) else m.group(0)

    return TOKEN_RE.sub(sub, text)


def verify(translated: str, codes: list[str]) -> str | None:
    """되돌리기 전 검사. 문제가 있으면 사람이 읽을 이유를 돌려줍니다."""
    found = sorted(int(m) for m in TOKEN_RE.findall(translated))
    want = list(range(len(codes)))
    if found == want:
        return None
    missing = [i for i in want if i not in found]
    if missing:
        return f"제어문자 {len(missing)}개가 번역 과정에서 사라졌습니다"
    return "제어문자가 중복되거나 뒤엉켰습니다"


def repair_tokens(translated: str, n: int) -> str:
    """번역기가 **덧붙인** 표시만 걷어냅니다: 같은 번호가 두 번째로 나온 것, 원문에 없는 번호.

    말로 시키는 번역기(로컬 LLM 등)는 여러 줄을 묶어 받으면, 옆 줄에 있던 ``⟦0⟧`` 을
    제어문자가 하나도 없는 줄에까지 끼워 넣거나 같은 표시를 두 번 씁니다. 그 한 개 때문에
    멀쩡한 번역을 통째로 버리던 것을, 원래 표시가 모두 제자리에 있을 때만 살립니다.
    없어진 표시는 되살리지 않습니다(어디 있었는지 모르니까요).
    """
    seen: set[int] = set()

    def sub(m: re.Match) -> str:
        i = int(m.group(1))
        if i >= n or i in seen:
            return "\x00"
        seen.add(i)
        return m.group(0)

    out = TOKEN_RE.sub(sub, translated)
    # 글자(또는 쉼표·마침표 뒤)와 글자 사이였으면 빈칸 하나. ``마⟦1⟧…`` 처럼 부호 앞은 붙입니다.
    out = re.sub(r"(?<=[\w,.!?;:])\x00(?=\w)", " ", out)
    return out.replace("\x00", "")


def codes_in(text: str, *, engine: str = "") -> list[str]:
    """``text`` 안의 제어문자 덩어리들(나온 차례대로). 토큰으로 바꾸지 않고 **그대로 보내는** 번역기용."""
    return [m.group(0) for m in _re_for(engine).finditer(text)]


_LITERAL_NL = re.compile(r"\\n(?!\[)")


def fix_literal_newlines(source: str, translated: str) -> str:
    """번역기가 **줄바꿈 대신 글자 그대로 ``\\n``** 을 쓴 것을 진짜 줄바꿈으로 돌립니다.

    ``「\\n[1]さんのっ♡\\n[3]っ♡⏎奥まで…`` 처럼 이름 코드(``\\n[1]``)가 섞인 줄에서, 번역기가
    뒤쪽 진짜 줄바꿈까지 ``\\n`` 두 글자로 적어 냈습니다(→ "제어문자가 중복되거나 뒤엉켰습니다").
    원문에 그런 맨 ``\\n`` 이 없을 때만 고칩니다 — 원문이 정말 ``\\n`` 을 글자로 쓰는 게임(유니티
    텍스트 등)은 건드리지 않습니다. ``\\n[1]`` 같은 이름 코드는 그대로 둡니다.
    """
    if "\\n" not in translated or _LITERAL_NL.search(source):
        return translated
    return _LITERAL_NL.sub("\n", translated)


def roundtrip_plain(source: str, translated: str, codes: list[str], *, engine: str = "") -> tuple[str, str | None]:
    """제어문자를 그대로 보낸 번역기의 결과 검사. 코드들이 같은 차례로 남아 있어야 쓰고, 아니면 원문을 돌려줍니다."""
    translated = fix_literal_newlines(source, translated)
    got = codes_in(translated, engine=engine)
    if got == codes:
        return translated, None
    if len(got) < len(codes):
        return source, f"제어문자 {len(codes) - len(got)}개가 번역 과정에서 사라졌습니다"
    if len(got) == len(codes):
        return source, "제어문자가 번역 과정에서 사라졌거나 바뀌었습니다"
    return source, "제어문자가 중복되거나 뒤엉켰습니다"


def roundtrip(source: str, translated: str, codes: list[str]) -> tuple[str, str | None]:
    """(최종 문자열, 문제 사유). 문제가 있으면 원문을 그대로 돌려줍니다."""
    problem = verify(translated, codes)
    if problem and "사라졌" not in problem:
        fixed = repair_tokens(translated, len(codes))
        if verify(fixed, codes) is None:
            translated, problem = fixed, None
    if problem:
        return source, problem
    out = fix_literal_newlines(source, unmask(translated, codes))
    # 말로 시키는 번역기는 줄바꿈 표시 앞에 빈칸을 붙이곤 합니다(``월요일 오전 ⏎``).
    # 원문에 그런 빈칸이 없었으면 걷어냅니다 — 유니티 고정 칸에서는 한 칸도 자리를 차지합니다.
    if "\n" in out and not re.search(r"[ \t]\r?\n", source):
        out = re.sub(r"[ \t]+(?=\r?\n)", "", out)
    return out, None


def apply_glossary(text: str, glossary: dict[str, str]) -> str:
    """용어집을 강제로 적용합니다. 긴 항목부터 바꿔 부분 일치를 막습니다."""
    for src in sorted(glossary, key=len, reverse=True):
        if src:
            text = text.replace(src, glossary[src])
    return text


def parse_glossary(raw: str) -> dict[str, str]:
    """'원문=번역' 한 줄에 하나씩."""
    out: dict[str, str] = {}
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        a, b = line.split("=", 1)
        if a.strip():
            out[a.strip()] = b.strip()
    return out
