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

"""대사를 읽혀 **용어집을 뽑습니다** (엔진을 가리지 않음).

이름 칸으로 만드는 용어집(webui 의 ``_auto_glossary``)은 쯔꾸르에서만 통합니다.
유니티·울프·티라노는 이름 칸이 따로 없어서 비어 버리고, 이름 칸이 있어도
``姐姐`` ``お兄ちゃん`` 같은 **호칭**은 못 잡습니다. 그러면 같은 호칭이 줄마다
"누나" "언니" 로 갈립니다(Gemma 4 26B 실측: 같은 6줄을 두 번 돌리니 한 번은
누나·언니가 섞이고, 한 번은 전부 언니).

그래서 번역 전에 대사 표본을 '말로 시키는' 번역기(로컬 LLM·GPT 등)에 보여 주고
이름·호칭·고유명사와 그 번역을 뽑게 합니다. 모델이 지어낸 것은 버립니다:

  · 원문이 대사에 **두 줄 이상** 실제로 나와야 합니다.
  · 두 글자 이상. ``我=나`` 같은 한 글자 항목은 다른 낱말 속까지 굳힙니다.
  · 제어문자 안에 든 글자(``*[#[Luna]#]*`` 의 Luna 등)는 넣지 않습니다.
    용어집은 번역문에 글자 그대로 바꿔 넣기도 해서, 태그 속 이름까지 바뀌면
    게임이 화자를 못 찾습니다.
"""

from __future__ import annotations

import json
import re

from . import protect

CHUNK_CHARS = 2500       # 한 번에 보여 줄 표본 글자 수(문맥 8192 토큰 안에 넉넉히)
CHUNKS = 3               # 표본 묶음 수. 묶음마다 따로 묻고 표로 합칩니다.
MAX_TERMS = 40
MIN_LINES = 2            # 원문이 이만큼의 서로 다른 줄에 나와야 받습니다

_TOKEN = re.compile(r"⟦\s*(\d+)\s*⟧")
_LETTER = re.compile(r"[^\W\d_]")

# 제어문자 속 화자 이름. 걷어 낼 때 이름만은 ``이름: `` 으로 남깁니다 — 누가 누구를
# 부르는지 보여야 호칭과 주인공 성별을 짐작합니다(``*[#[Player]#]*大姐姐……``).
_SPEAKER = (
    re.compile(r"\*\[#\[([^\[\]\n]{1,40})\]#\]\*"),      # 유니티 *[#[Reia]#]*
    re.compile(r"^([A-Za-z][A-Za-z0-9_]{0,15})\*$"),      # 유니티 Player*대사*명령 의 머리
)

GENDERS = {"남자": "male", "여자": "female"}

# 모델은 성별을 맞게 판단하고도 호칭은 따로 놉니다(Gemma 4 실측: '남자' 라고 답하고
# 같은 답에 莉莉姐姐=리리 언니). 그래서 한국어 호칭은 판단한 성별에 맞춰 **코드로** 고칩니다.
# 손윗사람을 부르는 말만 — 부르는 사람의 성별에 따라 갈리는 것이 이것뿐입니다.
_HONORIFIC_FIX = {
    "male": (("언니", "누나"), ("오빠", "형")),
    "female": (("누나", "언니"), ("형님", "오빠"), ("형", "오빠")),
}


def fit_honorifics(text: str, gender: str) -> str:
    """``리리 언니`` → ``리리 누나`` (남자 주인공). 두 글자 호칭은 붙여 쓴 꼴(루나언니)도
    고치고, 한 글자 ``형`` 은 낱말 속(인형·형태)을 건드리지 않게 앞뒤가 끊긴 것만."""
    for a, b in _HONORIFIC_FIX.get(gender, ()):
        head = r"(?<![가-힣])" if len(a) == 1 else ""
        text = re.sub(head + a + r"(?=$|[^가-힣]|님|들|이|가|는|도|한|께|의|야|아)", b, text)
    return text

PROMPT = (
    "당신은 게임 현지화 책임자입니다. 아래 JSON 배열은 한 게임의 대사 표본입니다"
    "({src} → {dst}). '이름: ' 으로 시작하면 그 인물이 한 말입니다.\n"
    "1) 주인공(플레이어가 조작하는 인물. 흔히 Player·主人公·主角 이라 불리거나 "
    "다른 인물들이 '너'라고 부르는 상대)의 성별을 대사의 근거로 판단하세요. "
    "근거 예: 남들이 부르는 말(my boy·弟弟·少年·お兄ちゃん / my girl·妹妹·少女·お姉ちゃん), "
    "주인공을 가리키는 대명사(他/她, he/she), 주인공 자신의 1인칭(僕·俺 / あたし). "
    "근거가 없으면 \"모름\".\n"
    "2) 번역 전체에서 **늘 같은 말로 옮겨야 하는 용어**를 뽑으세요:\n"
    "- 인물·장소·단체·아이템 같은 고유명사\n"
    "- 인물끼리 부르는 호칭(예: 姐姐, お兄ちゃん, 先輩, 主人). 이름이 붙은 꼴(莉莉姐姐)만 "
    "있어도 호칭만 떼어 낸 꼴(姐姐)도 따로 뽑으세요. 주로 주인공이 부르는 호칭이면 "
    "1)의 성별에 맞추세요(예: 姐姐 — 남자 주인공이면 누나, 여자 주인공이면 언니).\n"
    "뽑지 말 것: 흔한 낱말, 대명사(我·俺·あなた 등), 감탄사, 한 글자짜리, 화자 이름표.\n"
    '답은 JSON 객체 하나만: {{"protagonist": "남자|여자|모름", "evidence": "근거가 된 '
    '원문 한두 개", "terms": [["원문 그대로", "번역"], ...]}} — 원문은 표본에 나온 글자 '
    "그대로, 용어는 최대 {n}개, 설명 없이."
)


def _speaker(code: str) -> str | None:
    for rx in _SPEAKER:
        m = rx.search(code)
        if m:
            return m.group(1).strip()
    return None


def _plain(text: str, engine: str) -> tuple[str, list[str]]:
    """제어문자를 걷어 낸 글(화자가 있으면 ``이름: `` 을 앞에)과, 걷어 낸 조각들."""
    masked, codes = protect.mask(text, engine=engine)
    who = next((n for n in (_speaker(c) for c in codes) if n), None)
    body = _TOKEN.sub(" ", masked).strip()
    return (f"{who}: {body}" if who else body), codes


def sample(texts: list[str], engine: str = "") -> tuple[list[list[str]], list[str], list[str]]:
    """(표본 묶음들, 걷어 낸 대사 전부, 제어문자 조각 전부).

    게임 처음·중간·끝이 고루 들어가게 **같은 간격으로** 고릅니다. 앞에서부터 자르면
    프롤로그만 보고 정해 버립니다.
    """
    lines, codes = [], []
    seen = set()
    for t in texts:
        plain, cs = _plain(t, engine)
        codes.extend(cs)
        body = plain.split(": ", 1)[1] if any(_speaker(c) for c in cs) else plain
        if len(_LETTER.findall(body)) < 4 or plain in seen:
            continue
        seen.add(plain)
        lines.append(plain)
    if not lines:
        return [], [], codes
    budget = CHUNK_CHARS * CHUNKS
    total = sum(len(x) for x in lines)
    step = max(1, round(total / budget)) if total > budget else 1
    picked = lines[::step]
    chunks, cur, size = [], [], 0
    for x in picked:
        x = x[:200]
        if cur and size + len(x) > CHUNK_CHARS:
            chunks.append(cur)
            if len(chunks) >= CHUNKS:
                cur = []
                break
            cur, size = [], 0
        cur.append(x)
        size += len(x)
    if cur:
        chunks.append(cur)
    return chunks, lines, codes


def _parse(raw: str) -> tuple[str, str, list[tuple[str, str]]]:
    """(주인공 성별 'male'/'female'/'', 근거, 용어 짝들)."""
    raw = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S)
    got = None
    for a, b in ((raw.find("{"), raw.rfind("}")), (raw.find("["), raw.rfind("]"))):
        if 0 <= a < b:
            try:
                got = json.loads(raw[a:b + 1])
                break
            except Exception:                           # noqa: BLE001
                continue
    gender, why = "", ""
    if isinstance(got, dict):
        g = str(got.get("protagonist") or "").strip().lower()
        gender = GENDERS.get(g, g if g in ("male", "female") else "")
        why = str(got.get("evidence") or "").strip()[:120]
        got = got.get("terms")
    out = []
    for row in got if isinstance(got, list) else []:
        if isinstance(row, dict):
            vals = [v for v in row.values() if isinstance(v, str)]
            row = vals[:2]
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            s, d = str(row[0]).strip(), str(row[1]).strip()
            if s and d:
                out.append((s, d))
    return gender, why, out


def usable(provider) -> bool:
    """말로 시키는 번역기인가. 번역 전용 모델(원문만 보내는 것)·구글·DeepL 은 못 합니다."""
    return callable(getattr(provider, "_ask", None)) and not getattr(provider, "plain_codes", False)


class Mined(dict):
    """``{원문: 번역}`` 에 주인공 성별 판단을 곁들인 것."""
    gender = ""          # 'male' / 'female' / '' (모름)
    evidence = ""


def mine(provider, texts: list[str], src: str, dst: str, *, engine: str = "",
         known: dict | None = None, log=lambda m: None, stop=lambda: False) -> Mined:
    """대사에서 용어집을 뽑아 ``{원문: 번역}`` 으로 돌려줍니다(``known`` 에 있는 것은 뺌).

    주인공 성별도 묻습니다. 묶음마다 따로 판단하게 해서 **다수결**로 정하고, 호칭이
    묶음마다 갈리면(姐姐=누나 / 姐姐=언니) 다수결 성별과 같은 판단을 한 묶음의 답을
    더 믿습니다.
    """
    from .translate import _LANG_NAME                   # 순환 import 를 피합니다
    known = known or {}
    res = Mined()
    chunks, lines, codes = sample(texts, engine)
    if not chunks:
        return res
    s = _LANG_NAME.get(src, src) if src and src != "auto" else "원어"
    d = _LANG_NAME.get(dst, dst)
    prompt = PROMPT.format(src=s, dst=d, n=MAX_TERMS)

    answers = []
    for i, chunk in enumerate(chunks):
        # 답 모양이 깨져 오면(빈 답·JSON 아님) 한 번 더 묻습니다. 실측에서 가끔 있습니다.
        for _ in range(2):
            if stop():
                break
            try:
                raw = provider._ask(prompt, json.dumps(chunk, ensure_ascii=False))
            except Exception as exc:                    # noqa: BLE001
                log(f"  · 용어 뽑기 {i + 1}/{len(chunks)} 실패: {exc}")
                break
            got = _parse(raw)
            if got[0] or got[2]:
                answers.append(got)
                break

    tally = {"male": 0, "female": 0}
    for g, why, _ in answers:
        if g in tally:
            tally[g] += 1
    if tally["male"] != tally["female"]:
        res.gender = max(tally, key=tally.get)
        res.evidence = next((why for g, why, _ in answers if g == res.gender and why), "")

    votes: dict[str, dict[str, float]] = {}
    for g, _, pairs in answers:
        w = 2.0 if (g and g == res.gender) else (1.0 if not g or not res.gender else 0.5)
        for a, b in pairs:
            votes.setdefault(a, {}).setdefault(b, 0.0)
            votes[a][b] += w

    code_text = "\n".join(codes)
    out: dict[str, str] = {}
    for a, ds in votes.items():
        if a in known or len(a) < 2 or len(a) > 20 or "\n" in a or _TOKEN.search(a):
            continue
        if not _LETTER.search(a) or a in code_text:
            continue
        b = fit_honorifics(max(ds, key=ds.get), res.gender)
        # '언니/누나' 처럼 못 정한 답은 버립니다(성별을 모를 때 실측). 굳히느니 줄마다 맡깁니다.
        if b == a or "=" in b or "\n" in b or "/" in b:
            continue
        if sum(1 for x in lines if a in x) < MIN_LINES:
            continue                                    # 모델이 지어냈거나 한 번만 나오는 말
        out[a] = b
    # 긴 원문이 짧은 원문을 품으면(大姐姐 ⊃ 姐姐) 둘 다 두되, 많이 나오는 것부터.
    ranked = sorted(out, key=lambda a: -sum(1 for x in lines if a in x))
    res.update({a: out[a] for a in ranked[:MAX_TERMS]})
    return res
