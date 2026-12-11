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

"""자동 번역 엔진.

엔진은 갈아끼울 수 있습니다. ``Provider`` 를 상속해 ``_translate`` 하나만
구현하고 ``register`` 하면 화면 목록에 뜹니다.

공통으로 처리하는 것:
  · 제어문자 보호 (protect.py)   · 같은 문장 재사용 캐시
  · 동시 요청 제한 + 재시도       · 용어집 강제 적용
  · 깨진 결과는 버리고 사유 기록
"""

from __future__ import annotations

import inspect
import json
import re
import ssl
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import protect, throttle

SETTINGS = Path.home() / ".gameloc" / "settings.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) gameloc"


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text("utf-8"))
    except Exception:
        return {}


def save_settings(d: dict) -> None:
    try:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(d, ensure_ascii=False, indent=1), "utf-8")
    except Exception:
        pass


def is_cert_error(exc: BaseException | None) -> bool:
    """서버 인증서를 믿지 못해서 난 오류인가 (``certificate has expired`` 포함)."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return True
    return isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError)


def _certifi_context():
    """더 새로 만든 인증서 묶음(certifi)으로 만든 검증 문맥. 없으면 ``None``.

    일부 PC 는 윈도우에 든 낡은 인증서 때문에 멀쩡한 서버(DeepL 등)를
    "인증서가 만료됐다" 고 거절합니다. certifi 는 파이썬 쪽에서 최신 묶음을
    따로 들고 있어 이 경우에 통합니다. **검증을 끄는 것이 아닙니다.**
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:                                   # noqa: BLE001
        return None


def _open(req: urllib.request.Request, timeout: int):
    """``urlopen`` 과 같되, 인증서 오류일 때만 certifi 로 한 번 더 시도합니다."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as exc:
        if not is_cert_error(exc):
            raise
        ctx = _certifi_context()
        if ctx is None:
            raise
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def _post(url: str, data: bytes, headers: dict, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **headers})
    with _open(req, timeout) as r:
        return r.read()


def _get_auth(url: str, key: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "x-goog-api-key": key})
    with _open(req, timeout) as r:
        return r.read()


def _get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with _open(req, timeout) as r:
        return r.read()


class Unbatchable(Exception):
    """묶어 보냈더니 짝이 안 맞습니다. 하나씩 다시 보내야 합니다."""


@dataclass
class Result:
    text: str = ""
    problem: str | None = None


class Provider:
    key_id = ""
    label = ""
    needs_key = False
    batch_size = 1
    workers = 4
    retry_delay = 1.5      # 재시도 간격(초). 테스트에서는 0으로 낮춥니다.
    # True 면 제어문자(``\c[21]`` 등)를 특수 토큰으로 바꾸지 않고 **원래 모양 그대로** 보냅니다.
    # 일본어 윈도우 글자표(cp932)로만 읽는 옛 엔진(이지트랜스)은 토큰의 특수 괄호를 지우거나 ``?`` 로 바꿔
    # 모든 제어문자 든 문장이 "제어문자가 사라졌습니다" 로 버려졌습니다. 그런 엔진은 영문 코드를 그대로 두므로
    # 되돌려 받은 뒤 코드들이 같은 차례로 남았는지만 확인합니다.
    plain_codes = False
    start_gap = 0.0        # 처음부터 요청 사이에 둘 틈(초)
    note = ""
    # 사람이 직접 적어 넣는 추가 지시문. "말로 시키는" 번역기(Claude·GPT·Gemini)만
    # 알아듣습니다 — 구글 무료·크롬·DeepL·파파고는 문구 하나만 주고받는 방식이라
    # 지시문을 넣을 자리가 없습니다.
    extra_instruction = ""

    def __init__(self, api_key: str = "", model: str = "") -> None:
        self.api_key = (api_key or "").strip()
        self.model = model

    def check(self) -> None:
        if self.needs_key and not self.api_key:
            raise RuntimeError(f"{self.label}는 API 키가 필요합니다.")

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        raise NotImplementedError


REGISTRY: dict[str, type[Provider]] = {}


def register(cls: type[Provider]) -> type[Provider]:
    REGISTRY[cls.key_id] = cls
    return cls


def provider_list() -> list[dict]:
    """화면에 보여 줄 엔진 목록.

    **이지트랜스는 깔려 있을 때만 뜹니다.** 우리가 배포하지 않는 물건이라,
    목록에 띄워 놓고 "받아 오세요" 라고 하면 불법 복제본을 받으라는 말이
    됩니다. 이미 있는 사람에게만 보입니다.
    """
    out = []
    for c in REGISTRY.values():
        if getattr(c, "only_if_present", None) and not c.only_if_present():
            continue
        out.append({"id": c.key_id, "label": c.label,
                    "needsKey": c.needs_key, "note": c.note})
    return out


@register
class GoogleFree(Provider):
    """구글 무료.

    ## 왜 묶어 보내는가

    크롬이 웹페이지를 번역할 때는 글 뭉텅이를 **한 번에** 보냅니다.
    그런데 우리는 문장 하나마다 따로 불렀습니다 — 3,295문장이면 3,295번.
    같은 양을 크롬은 수십 번에 끝냅니다.

    구글 무료는 정식 창구가 아니라 부르는 횟수가 많으면 그 IP 를 잠시
    막습니다. 그러니 **횟수를 줄이는 것이 곧 안 막히는 길**입니다.

        하나씩   3,295번 호출
        묶으면     165번 호출   ← 20분의 1

    ## 묶으면 위험한 것

    구글이 줄을 합치거나 순서를 바꿔 돌려주면 **번역이 통째로 어긋납니다.**
    429보다 훨씬 나쁩니다. 그래서 묶어 보낸 뒤 **개수가 맞는지 반드시
    확인하고, 어긋나면 그 묶음만 하나씩 다시 보냅니다.** 묶기가 실패해도
    결과는 옛날과 같고, 느려질 뿐입니다.
    """

    key_id = "google"
    label = "구글 번역 (무료, 키 없음)"
    needs_key = False
    # 크롬처럼 뭉텅이로 보냅니다. 어긋나면 알아서 하나씩으로 떨어집니다.
    batch_size = 20
    # 이 값은 1.2.0 부터 그대로입니다. 10만 문장을 문제없이 넘긴
    # 설정이라 함부로 낮추면 안 됩니다 — 낮췄다가 10만 문장이
    # 2.8시간에서 9.7시간이 될 뻔했습니다.
    workers = 3
    # 첫 타석만 살살. 잘 풀리면 곧 0 으로 풀려 제 속도가 납니다.
    start_gap = 0.2
    note = ("설정 없이 바로 됩니다. 여러 문장을 묶어 보내 덜 막힙니다. "
            "그래도 막히면 알아서 쉬었다 이어서 하니 그대로 두세요.")

    URL = "https://translate.googleapis.com/translate_a/single"
    batched = True        # 묶기가 통하는가 (안 통하면 하나씩)

    # 묶기가 **연달아** 이만큼 어긋나면 그만 묶습니다. 한 번 삐끗했다고 영영
    # 하나씩으로 떨어지면 호출이 20배가 되어 그게 더 큰 사고입니다. 성공하면
    # 세기를 0 으로 되돌립니다.
    MISS_LIMIT = 3
    _misses = 0

    @staticmethod
    def _pieces(inner) -> list:
        """번역 조각만 고릅니다. 조각은 ``[번역, 원문, ...]`` — 앞의 둘이 문자열인 리스트.

        언어 감지(``["en"]``)나 확신도(``[0.99]``) 같은 메타데이터도 리스트라서
        "리스트면 번역" 으로 읽으면 숫자가 번역 자리에 섞여 들어옵니다(TypeError).
        """
        return [p for p in inner
                if isinstance(p, list) and len(p) >= 2
                and isinstance(p[0], str) and isinstance(p[1], str)]

    # 큐(``translate_entries``)가 부를 때만 켭니다. 묶음이 안 통하면 여기서 하나씩
    # 다시 보내지 않고 ``Unbatchable`` 을 큐로 올려서, 문장마다 속도 제한·취소·
    # 재시도를 따로 거치게 합니다. ``_translate`` 를 직접 부르면 예전처럼 안에서
    # 하나씩 떨어집니다.
    split_on_miss = False

    @staticmethod
    def _norm(s: str) -> str:
        """공백의 **양**은 무시하되 **있고 없음**은 구별합니다.

        줄바꿈이 공백으로 바뀌어 돌아오는 정도는 같은 글로 보지만, ``"a b"`` 와
        ``"ab"`` 는 다른 글입니다. 공백을 전부 지우면 이 둘이 같아져서, 순서가
        밀려도 통과시켜 버립니다.
        """
        return " ".join(s.split())

    @classmethod
    def _same(cls, a: str, b: str) -> bool:
        return cls._norm(a) == cls._norm(b)

    @classmethod
    def _ambiguous(cls, texts: list[str]) -> bool:
        """묶음 안에 **정규화하면 같아지는 문장**이 둘 이상인가.

        그런 문장끼리는 원문 대조로 순서 밀림을 가릴 수 없습니다. 보내기 전에
        알 수 있으니 묶지 않고 하나씩 보냅니다(요청을 낭비하지 않습니다).
        """
        # 빈 문장은 보내지 않으니(``_call`` 이 걸러냅니다) 세지 않습니다.
        seen = [cls._norm(t) for t in texts if t.strip()]
        return len(set(seen)) != len(seen)

    def _read_single(self, data, text: str) -> str:
        """단건 응답을 **엄격하게** 읽습니다. 번역 구간은 ``data[0]`` 뿐입니다.

        구간 하나라도 모양이 다르면 버리고 넘어가지 않고 예외를 냅니다 — 버리면
        뒷부분이 빠진 번역이 **성공으로** 저장됩니다.
        """
        if (not isinstance(data, list) or not data
                or not isinstance(data[0], list) or not data[0]):
            raise RuntimeError("구글 번역 응답에 번역문이 없습니다.")
        parts = []
        for seg in data[0]:
            if not isinstance(seg, list) or not seg or not isinstance(seg[0], str):
                raise RuntimeError(
                    "구글 번역 응답 형식이 달라 번역문을 확인할 수 없습니다.")
            parts.append(seg[0])
        out = "".join(parts)
        if text.strip() and not out.strip():
            raise RuntimeError("구글 번역이 빈 번역문을 반환했습니다.")
        return out

    def _read_batch(self, data, n: int) -> list[tuple[str, str]]:
        """묶음 응답에서 ``(번역, 돌려받은 원문)`` 을 ``n`` 개까지 읽습니다."""
        got = []
        for chunk in data:
            if not isinstance(chunk, list):
                continue
            inner = chunk[0] if (chunk and isinstance(chunk[0], list)
                                 and chunk[0] and isinstance(chunk[0][0], list)) else chunk
            pieces = self._pieces(inner)
            if not pieces:
                continue                    # 번역 조각이 없는 덩어리는 세지 않습니다
            got.append(("".join(p[0] for p in pieces), "".join(p[1] for p in pieces)))
            if len(got) == n:
                break
        return got

    def _call(self, texts: list[str], src: str, dst: str) -> list[str]:
        """한 번 불러서 ``texts`` 개수만큼 돌려받습니다.

        이 창구는 ``q`` 를 여러 개 받아 각각을 따로 번역해 돌려줍니다.
        믿지 않는 것: 개수가 다른 것, 번역이 빈 것, **돌려받은 원문이 보낸
        문장과 다른 것**(개수가 맞아도 순서가 밀렸을 수 있습니다), 모양을 읽다
        예외가 난 것. 전부 ``Unbatchable`` — 짝이 어긋난 번역을 넣느니 하나씩
        다시 보내는 편이 낫습니다.
        """
        blank = [not t.strip() for t in texts]
        if any(blank):
            # 빈 문장은 보내지 않습니다(응답에서 자리를 못 찾습니다).
            send = [t for t, b in zip(texts, blank) if not b]
            part = iter(self._call(send, src, dst) if send else [])
            return ["" if b else next(part) for b in blank]

        args = [("client", "gtx"), ("sl", src or "auto"), ("tl", dst),
                ("dt", "t")] + [("q", t) for t in texts]
        raw = _get(self.URL + "?" + urllib.parse.urlencode(args))
        data = json.loads(raw.decode("utf-8"))

        if len(texts) == 1:
            return [self._read_single(data, texts[0])]

        # 여러 개를 보내면 [[...], [[...]], ...] 처럼 묶음마다 하나씩
        # 옵니다. 모양이 조금씩 다를 수 있어 너그럽게 읽되, **개수와 대응은
        # 엄격하게** 봅니다.
        try:
            got = self._read_batch(data, len(texts))
        except (TypeError, ValueError, IndexError, KeyError) as exc:
            raise Unbatchable(
                f"묶음 응답의 모양을 읽지 못했습니다 ({type(exc).__name__})") from exc
        if len(got) != len(texts):
            raise Unbatchable(
                f"묶어 보냈더니 {len(texts)}개가 아니라 {len(got)}개가 왔습니다")
        for sent, (out_text, echoed) in zip(texts, got):
            # 개수만 맞고 **내용을 잘못 읽었을** 수도 있습니다. 원문이 있는데
            # 번역이 비었다면 잘못 읽은 것으로 봅니다.
            if not out_text.strip():
                raise Unbatchable("묶음에서 빈 칸이 나왔습니다")
            # 구글이 원문을 그대로 돌려주므로, 보낸 문장과 다르면 순서가 밀린 것.
            if not self._same(sent, echoed):
                raise Unbatchable("돌려받은 원문이 보낸 문장과 다릅니다")
        return [out_text for out_text, _ in got]

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        if len(texts) > 1:
            if self.batched and not self._ambiguous(texts):
                try:
                    out = self._call(texts, src, dst)
                    self._misses = 0
                    return out
                except Unbatchable:
                    # 이 묶음은 안 통했습니다. 연달아 어긋나면 그만 묶습니다.
                    self._misses += 1
                    if self._misses >= self.MISS_LIMIT:
                        self.batched = False
                    if self.split_on_miss:
                        raise
            elif self.split_on_miss:
                raise Unbatchable("묶지 않고 하나씩 보냅니다")
            # 여기부터는 하나씩 — 느릴 뿐, 결과는 옛날과 같습니다.
        out = []
        for t in texts:
            out.extend(self._call([t], src, dst))
        return out



@register
class DeepL(Provider):
    key_id = "deepl"
    label = "DeepL (무료 키, 월 50만 자)"
    needs_key = True
    batch_size = 40
    workers = 3
    note = "deepl.com 에서 무료 키를 받으세요. 일→한 품질이 좋고 안 막힙니다."

    def _endpoint(self) -> str:
        return ("https://api-free.deepl.com/v2/translate"
                if self.api_key.endswith(":fx")
                else "https://api.deepl.com/v2/translate")

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        payload = {"text": texts, "target_lang": dst.upper()}
        if src and src != "auto":
            payload["source_lang"] = src.upper()
        raw = _post(self._endpoint(), json.dumps(payload).encode("utf-8"),
                    {"Authorization": f"DeepL-Auth-Key {self.api_key}",
                     "Content-Type": "application/json"})
        return [x["text"] for x in json.loads(raw)["translations"]]


@register
class ClaudeAPI(Provider):
    key_id = "claude"
    label = "Claude API (유료 키)"
    needs_key = True
    batch_size = 20
    workers = 2
    note = "문맥과 용어집을 함께 넘겨 말투를 유지합니다. 토큰당 과금됩니다."

    SYSTEM = (
        "당신은 게임 현지화 번역가입니다. 주어진 JSON 배열의 각 문자열을 "
        "{src}에서 {dst}로 번역해, 같은 길이의 JSON 배열로만 답하세요.\n"
        "규칙:\n"
        "- ⟦0⟧ ⟦1⟧ 같은 토큰은 게임 제어문자입니다. 번역하지 말고 위치만 자연스럽게 "
        "유지하세요. 개수와 번호가 원문과 정확히 같아야 합니다.\n"
        "- 줄바꿈은 원문과 같은 개수로 유지하세요. 대사창 줄 수와 직결됩니다.\n"
        "- UI 라벨처럼 짧은 항목은 짧게. 원문보다 길어지면 화면에서 잘립니다.\n"
        "- 설명이나 사족 없이 JSON 배열만 출력하세요."
    )

    def __init__(self, api_key: str = "", model: str = "") -> None:
        super().__init__(api_key, model or "claude-sonnet-4-6")
        self.glossary_text = ""

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        sys_prompt = self.SYSTEM.format(src=src or "원어", dst=dst)
        if self.glossary_text:
            sys_prompt += "\n용어집(반드시 이대로):\n" + self.glossary_text
        if self.extra_instruction:
            sys_prompt += "\n추가 지시문:\n" + self.extra_instruction
        body = {
            "model": self.model,
            "max_tokens": 8000,
            "system": sys_prompt,
            "messages": [{"role": "user",
                          "content": json.dumps(texts, ensure_ascii=False)}],
        }
        raw = _post("https://api.anthropic.com/v1/messages",
                    json.dumps(body).encode("utf-8"),
                    {"x-api-key": self.api_key,
                     "anthropic-version": "2023-06-01",
                     "Content-Type": "application/json"}, timeout=180)
        text = "".join(b.get("text", "") for b in json.loads(raw)["content"])
        m = re.search(r"\[.*\]", text, re.S)
        arr = json.loads(m.group(0) if m else text)
        if len(arr) != len(texts):
            raise RuntimeError(f"응답 개수가 맞지 않습니다 ({len(arr)}/{len(texts)})")
        return [str(x) for x in arr]


class _LLM(Provider):
    """GPT·Gemini 처럼 '말로 시키는' 번역기의 공통 부분.

    똑같은 지시문을 쓰고, JSON 배열을 받아 개수만 맞는지 봅니다. 서로
    다른 것은 주소와 몸통 모양뿐이라 :meth:`_ask` 하나만 다시 씁니다.
    """

    batch_size = 20
    workers = 2
    glossary_text = ""

    def _prompt(self, src: str, dst: str) -> str:
        out = ClaudeAPI.SYSTEM.format(src=src or "원어", dst=dst)
        if self.glossary_text:
            out += "\n용어집(반드시 이대로):\n" + self.glossary_text
        if self.extra_instruction:
            out += "\n추가 지시문:\n" + self.extra_instruction
        return out

    def _ask(self, prompt: str, payload: str) -> str:
        raise NotImplementedError

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        text = self._ask(self._prompt(src, dst),
                         json.dumps(texts, ensure_ascii=False))
        m = re.search(r"\[.*\]", text, re.S)
        arr = json.loads(m.group(0) if m else text)
        if len(arr) != len(texts):
            raise RuntimeError(f"응답 개수가 맞지 않습니다 ({len(arr)}/{len(texts)})")
        return [str(x) for x in arr]


@register
class OpenAIAPI(_LLM):
    key_id = "openai"
    label = "ChatGPT (OpenAI 키)"
    needs_key = True
    note = "platform.openai.com 에서 키를 받으세요. 문맥과 용어집을 함께 넘깁니다."

    def __init__(self, api_key: str = "", model: str = "") -> None:
        super().__init__(api_key, model or "gpt-4.1-mini")

    def _ask(self, prompt: str, payload: str) -> str:
        body = {"model": self.model,
                "messages": [{"role": "system", "content": prompt},
                             {"role": "user", "content": payload}]}
        raw = _post("https://api.openai.com/v1/chat/completions",
                    json.dumps(body).encode("utf-8"),
                    {"Authorization": f"Bearer {self.api_key}",
                     "Content-Type": "application/json"}, timeout=180)
        return json.loads(raw)["choices"][0]["message"]["content"]


@register
class CustomOpenAI(_LLM):
    """주소를 직접 넣는 곳. **OpenAI 와 같은 모양으로 말하는 서버 전부.**

    ## 왜 엔진을 하나씩 안 붙이는가

    사흘 사이에 NVIDIA NIM, LM Studio, Vertex AI 를 넣어 달라는 요청이
    따로따로 왔습니다. 셋을 뜯어보니 **전부 같은 모양**이었습니다 —
    ``POST /chat/completions`` 에 ``Authorization: Bearer`` 하나.

    그래서 셋을 붙이는 대신 **칸 세 개**를 둡니다. 이러면 우리가 목록에
    없는 곳도 사용자가 스스로 넣습니다. 어느 서비스가 모델 이름을 바꾸든
    문 닫든, 우리를 기다릴 필요가 없습니다 — 오늘 아침 Gemini 가
    ``gemini-2.0-flash`` 를 없앴을 때 사람들이 겪은 게 정확히 그거였습니다.

    ## 넣는 값

        주소   https://integrate.api.nvidia.com/v1   (NVIDIA NIM)
               http://localhost:1234/v1              (LM Studio)
               http://localhost:11434/v1             (Ollama)
        모델   그 서비스가 부르는 이름 그대로
        키     로컬에서 돌리는 것이면 비워도 됩니다

    ``/chat/completions`` 는 우리가 붙입니다. 끝에 ``/v1`` 까지만 넣으세요.
    """

    key_id = "custom"
    label = "직접 넣기 (OpenAI 호환)"
    needs_key = False          # 로컬 서버는 키가 없습니다
    note = ("NVIDIA NIM · LM Studio · Ollama 처럼 OpenAI 와 같은 방식으로 "
            "말하는 곳이면 다 됩니다. 주소와 모델 이름을 넣으세요.")

    def __init__(self, api_key: str = "", model: str = "",
                 base_url: str = "") -> None:
        super().__init__(api_key, model or "")
        self.base_url = (base_url or "").strip().rstrip("/")

    def _url(self) -> str:
        if not self.base_url:
            raise RuntimeError(
                "주소를 넣어야 합니다. 보기: http://localhost:1234/v1")
        base = self.base_url
        # 사람이 어디까지 붙여넣을지 모릅니다. 셋 다 받아 줍니다.
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"

    def _ask(self, prompt: str, payload: str) -> str:
        if not self.model:
            raise RuntimeError("모델 이름을 넣어야 합니다.")
        body = {"model": self.model,
                "messages": [{"role": "system", "content": prompt},
                             {"role": "user", "content": payload}]}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        raw = _post(self._url(), json.dumps(body).encode("utf-8"),
                    headers, timeout=300)
        got = json.loads(raw)
        try:
            return got["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            # 남의 서버라 모양이 다를 수 있습니다. 뭉개지 말고 보여 줍니다.
            raise RuntimeError(
                "대답 모양이 OpenAI 와 다릅니다: "
                + json.dumps(got, ensure_ascii=False)[:200]) from None


# ---------------------------------------------------------------------------
# 로컬 LLM — 이 PC 에서 돌아가는 번역 모델
# ---------------------------------------------------------------------------

# 흔히 쓰는 로컬 서버와 기본 주소. ``localhost`` 대신 ``127.0.0.1`` 을 씁니다 —
# 윈도우는 localhost 를 ::1 로 먼저 풀어서, 127.0.0.1 에만 붙는 Ollama 에 닿기까지
# 몇 초씩 헛돌 때가 있습니다.
LOCAL_SERVERS = (
    ("Ollama", "http://127.0.0.1:11434"),
    ("LM Studio", "http://127.0.0.1:1234"),
    ("llama.cpp", "http://127.0.0.1:8080"),
    ("KoboldCpp", "http://127.0.0.1:5001"),
    ("text-generation-webui", "http://127.0.0.1:5000"),
    ("Jan", "http://127.0.0.1:1337"),
)

# 로컬 주소는 시스템 프록시를 타면 안 됩니다(회사·학교 PC 에서 프록시가
# localhost 까지 가로채 "연결할 수 없음" 이 납니다).
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_LANG_NAME = {"ko": "한국어", "ja": "일본어", "en": "영어", "zh": "중국어",
              "zh-CN": "중국어(간체)", "zh-TW": "중국어(번체)", "ru": "러시아어",
              "de": "독일어", "fr": "프랑스어", "es": "스페인어"}


def _local_root(base: str) -> str:
    """사람이 어디까지 붙여넣든 ``http://host:port`` 뿌리만 남깁니다."""
    base = (base or "").strip().rstrip("/")
    for tail in ("/chat/completions", "/v1", "/api/chat", "/api"):
        if base.endswith(tail):
            base = base[: -len(tail)].rstrip("/")
    if base and "://" not in base:
        base = "http://" + base
    return base


def _local_json(url: str, body: dict | None = None, timeout: float = 3.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"User-Agent": UA, "Content-Type": "application/json"})
    with _LOCAL_OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _refused(exc: BaseException) -> bool:
    """'연결 거부'(서버가 꺼져 있음)인가. 시간 초과·이름 못 찾음은 아닙니다."""
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ConnectionRefusedError):
        return True
    return "10061" in str(exc) or "refused" in str(exc).lower()


def local_models(base: str, timeout: float = 3.0) -> tuple[str, list[str]]:
    """``(종류, 모델 이름들)``. 종류는 ``"ollama"`` 또는 ``"openai"``.

    Ollama 는 자기 창구(``/api/tags``)로 먼저 묻습니다 — 이쪽으로 보내야
    문맥 길이(``num_ctx``)를 정할 수 있습니다. 기본 2048 토큰이면 지시문과
    용어집만으로 꽉 차서 번역문이 잘려 나옵니다.
    """
    root = _local_root(base)
    if not root:
        raise RuntimeError("주소가 비었습니다.")
    try:
        got = _local_json(root + "/api/tags", timeout=timeout)
        if isinstance(got, dict) and isinstance(got.get("models"), list):
            names = [str(m.get("name") or m.get("model") or "")
                     for m in got["models"] if isinstance(m, dict)]
            return "ollama", [n for n in names if n and "embed" not in n.lower()]
    except Exception:                                   # noqa: BLE001
        pass
    got = _local_json(root + "/v1/models", timeout=timeout)
    rows = got.get("data") if isinstance(got, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("모델 목록을 알려주지 않는 서버입니다.")
    names = [str(m.get("id") or "") for m in rows if isinstance(m, dict)]
    return "openai", [n for n in names if n and "embed" not in n.lower()]


def scan_local(base: str = "") -> list[dict]:
    """이 PC 에서 켜져 있는 로컬 LLM 서버를 찾습니다(동시에, 한 곳당 1.5초)."""
    targets = [("직접 넣은 주소", base)] if base.strip() else list(LOCAL_SERVERS)

    def probe(item):
        name, url = item
        try:
            kind, models = local_models(url, timeout=1.5 if not base else 5.0)
        except Exception as exc:                        # noqa: BLE001
            return {"name": name, "base": _local_root(url), "ok": False,
                    "why": f"{type(exc).__name__}: {exc}"}
        return {"name": name, "base": _local_root(url), "ok": True,
                "kind": kind, "models": models}

    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        out = list(pool.map(probe, targets))
    return out if base.strip() else [x for x in out if x["ok"]]


def _strip_llm(text: str) -> str:
    """생각 과정(``<think>``)과 코드 울타리(```)를 걷어냅니다.

    Qwen3·DeepSeek-R1 같은 '생각하는' 모델은 답 앞에 긴 생각을 붙입니다.
    그 안에 ``[`` 가 섞여 있으면 JSON 을 엉뚱한 데서 읽습니다.
    """
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    if "</think>" in text:                  # 여는 태그 없이 닫는 것만 온 경우
        text = text.split("</think>", 1)[1]
    text = re.sub(r"^\s*```[a-zA-Z]*\s*|\s*```\s*$", "", text.strip())
    return text.strip()


# 번역 전용 모델이 용어집(번역 지침)을 받으면 가끔 답 앞에 ``answer`` 한 줄을 붙입니다
# (``answer\n저장됨``). 실제 모델로 확인: 같은 문장을 지침 없이 주면 안 붙습니다.
_ARTIFACT_HEAD = re.compile(r"^\s*(?:answer|translation|output|result)\s*[:：]?\s*(?:\n|$)", re.I)


def _drop_artifact(text: str) -> str:
    m = _ARTIFACT_HEAD.match(text)
    if m and text[m.end():].strip():
        return text[m.end():]
    return text


def _json_array(text: str):
    """문자열 배열이면 돌려주고, 아니면 ``None``."""
    cands = [text]
    a, b = text.find("["), text.rfind("]")
    if 0 <= a < b:
        cands.insert(0, text[a:b + 1])
    for c in cands:
        try:
            got = json.loads(c)
        except Exception:                               # noqa: BLE001
            continue
        if isinstance(got, dict):
            # {"translations": [...]} 처럼 감싸 오는 모델이 있습니다.
            lists = [v for v in got.values() if isinstance(v, list)]
            got = lists[0] if len(lists) == 1 else None
        if isinstance(got, list) and all(
                isinstance(x, (str, int, float)) for x in got):
            return [str(x) for x in got]
    return None


@register
class LocalLLM(_LLM):
    """이 PC 에서 돌아가는 LLM(Ollama · LM Studio · llama.cpp 등)으로 번역합니다.

    ``직접 넣기`` 로도 붙일 수는 있지만, 로컬 모델은 사정이 다릅니다:

      · **주소·모델을 몰라도 됩니다.** 켜져 있는 서버를 찾고, 받아 둔 모델
        중 하나를 고릅니다.
      · **한 번에 하나씩, 조금씩.** 그래픽카드 하나를 나눠 쓰니 여러 갈래로
        보내 봐야 줄만 섭니다. 작은 모델은 20문장을 묶으면 개수를 틀리기 쉬워
        8개씩 보내고, 틀리면 그 묶음만 하나씩 다시 보냅니다.
      · **오래 기다립니다.** 첫 요청은 모델을 메모리에 올리느라 수십 초가
        걸립니다.
      · **생각 과정·코드 울타리를 걷어냅니다.**
      · Ollama 는 자기 창구로 보내 문맥 길이를 넉넉히(8192) 잡습니다.

    인터넷으로 아무것도 보내지 않습니다. 한도도 요금도 차단도 없습니다.
    """

    key_id = "local"
    label = "로컬 LLM (이 PC · Ollama / LM Studio 등)"
    needs_key = False
    # 8줄씩, 세 묶음까지 동시에. 실측(Gemma4-26B-A4B IQ4_XS · RX 9070 XT 16GB · 생각 끔):
    #   묶음 크기  4: 1.57줄/초 · 8: 1.64 · 16: 1.50 · 24: 1.41   → 8 이 가장 빠름
    #   동시 묶음  1·2·3·5 모두 1.64~1.68줄/초                     → 큰 모델은 Ollama 가
    #   한 칸만 잡아 차례로 처리하므로 손해도 이득도 없고, 작은 모델은 동시에 처리되어 빨라집니다.
    batch_size = 8
    workers = 3
    retry_delay = 3.0
    note = ("이 PC 에서 돌아가는 모델로 번역합니다. 인터넷으로 아무것도 보내지 않고, "
            "한도·요금이 없습니다. Ollama 나 LM Studio 를 켜 두면 주소와 모델을 "
            "알아서 찾습니다.")

    TIMEOUT = 600          # 첫 요청은 모델을 올리느라 오래 걸립니다
    NUM_CTX = 8192
    MISS_LIMIT = 3

    def __init__(self, api_key: str = "", model: str = "",
                 base_url: str = "") -> None:
        super().__init__(api_key, model or "")
        self.base_url = _local_root(base_url)
        self.kind = ""
        self.server = ""
        self._misses = 0
        self._single = False

    # -- 시작 전 확인 -------------------------------------------------------
    def check(self) -> None:
        """**시작하기 전에** 서버와 모델을 확정합니다.

        서버가 꺼져 있는 채로 만 문장을 다 실패시키지 않습니다.
        """
        # 이 PC 의 Ollama 가 꺼져 있으면 먼저 켜 봅니다(시작 전). 번역 중에 꺼진 것은 _post 가
        # 되살리지만, 번역을 **새로 시작할 때** 꺼져 있으면 '서버를 못 찾았습니다' 로 끝났습니다
        # (번역을 멈추는 사이 Ollama 가 내려간 실제 사례).
        self._wake_ollama()
        if self.base_url:
            try:
                self.kind, models = local_models(self.base_url, timeout=5.0)
            except Exception as exc:                    # noqa: BLE001
                raise RuntimeError(
                    f"로컬 서버({self.base_url})에 연결할 수 없습니다. "
                    "Ollama / LM Studio 가 켜져 있는지, 주소가 맞는지 보세요. "
                    f"({type(exc).__name__}: {exc})") from None
            self.server = next((n for n, u in LOCAL_SERVERS
                                if _local_root(u) == self.base_url), "로컬 서버")
        else:
            found = scan_local()
            if not found:
                raise RuntimeError(
                    "이 PC 에서 켜져 있는 로컬 LLM 서버를 못 찾았습니다. "
                    "Ollama(ollama.com)나 LM Studio(lmstudio.ai)를 깔고 켠 뒤 "
                    "다시 해 보세요. 다른 주소에서 돌리면 주소 칸에 넣으세요.")
            # 모델이 있는 서버를 먼저.
            found.sort(key=lambda s: 0 if s["models"] else 1)
            pick = found[0]
            if self.model:
                pick = next((s for s in found if self._has(s["models"])), pick)
            self.base_url, self.kind = pick["base"], pick["kind"]
            self.server, models = pick["name"], pick["models"]

        if not self.model:
            if not models:
                raise RuntimeError(
                    f"{self.server or '로컬 서버'}에 받아 둔 모델이 없습니다. "
                    "로컬 서버에서 쓸 모델을 먼저 받아(불러) 두세요.")
            self.model = self._pick_model(models)
        elif models and not self._has(models):
            raise RuntimeError(
                f"'{self.model}' 모델이 {self.server or '로컬 서버'}에 없습니다. "
                "있는 모델: " + ", ".join(models[:8]))
        # 작업 기록에 무엇으로 번역했는지 남깁니다.
        self.label = f"로컬 LLM ({self.server} · {self.model})"

    # -- 서버가 중간에 꺼졌을 때 ------------------------------------------------
    _revive_lock = threading.Lock()
    _revived_at = 0.0

    def _post(self, url: str, body: dict, timeout: float | None = None):
        """요청 하나. Ollama 가 **도중에 꺼져 있으면** 다시 켜고 한 번 더 보냅니다.

        번역 도중 Ollama 가 내려가면(강제 종료·메모리 부족·업데이트 등) 남은 줄이 전부
        "연결할 수 없습니다" 로 실패했습니다. 이 PC 의 Ollama 일 때만 되살립니다.
        """
        timeout = timeout or self.TIMEOUT
        try:
            return _local_json(url, body, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except OSError as exc:
            if not _refused(exc) or not self._revive():
                raise
            return _local_json(url, body, timeout=timeout)

    def _wake_ollama(self) -> None:
        """주소가 비었거나 이 PC 의 Ollama 주소인데 꺼져 있으면 켭니다(설치돼 있을 때만)."""
        root = _local_root(self.base_url) if self.base_url else ""
        if root and not re.match(r"https?://(127\.0\.0\.1|localhost):11434$", root):
            return
        try:
            from . import ollama_life
            if not ollama_life.installed() or ollama_life.running():
                return
            ollama_life.attach()
            for _ in range(60):
                if ollama_life.running():
                    return
                time.sleep(0.5)
        except Exception:                               # noqa: BLE001
            pass

    def _revive(self) -> bool:
        """이 PC 의 Ollama 를 다시 켭니다(여러 갈래가 동시에 와도 한 번만). 켜졌으면 True."""
        root = _local_root(self.base_url)
        if self.kind != "ollama" or not re.match(r"https?://(127\.0\.0\.1|localhost):11434$", root):
            return False
        from . import ollama_life
        if not ollama_life.installed():
            return False
        with LocalLLM._revive_lock:
            if ollama_life.running():
                return True                     # 다른 갈래가 이미 되살렸습니다
            if time.time() - LocalLLM._revived_at < 20:
                return False                    # 방금 되살렸는데 또 꺼졌으면 계속 매달리지 않습니다
            LocalLLM._revived_at = time.time()
            ollama_life.attach()                # 켜고, 이 프로그램과 함께 꺼지도록 다시 묶습니다
            for _ in range(60):
                if ollama_life.running():
                    return True
                time.sleep(0.5)
        return False

    # 이름으로 '번역 전용' 모델을 알아보는 표시(ja-ko-vn, ...-translate, nllb 등).
    TRANSLATION_HINT = re.compile(r"ja-?ko|ko-?ja|translat|nllb|madlad|\bmt\b|seamless", re.I)

    def _pick_model(self, models: list[str]) -> str:
        """모델 칸이 비었을 때 고를 모델. 일반 엔진은 번역 전용이 **아닌** 것을 먼저 고릅니다
        (번역 전용 모델은 지시문을 못 알아듣습니다). 번역 전용 엔진은 :class:`LocalRaw` 에서 반대로."""
        plain = [m for m in models if not self.TRANSLATION_HINT.search(m)]
        return (plain or models)[0]

    def _has(self, models: list[str]) -> bool:
        want = self.model.strip()
        return any(m == want or m == want + ":latest" or m.split(":")[0] == want
                   for m in models)

    # -- 보내기 ---------------------------------------------------------------
    def _prompt(self, src: str, dst: str) -> str:
        s = _LANG_NAME.get(src, src) if src and src != "auto" else "원어"
        d = _LANG_NAME.get(dst, dst)
        out = super()._prompt(s, d)
        # 작은 모델은 말보다 보기를 잘 따라 합니다.
        out += ('\n보기) 입력: ["Hello!", "⟦0⟧Go away."]  →  출력: '
                '["안녕!", "⟦0⟧저리 가."]')
        return out

    def _ask(self, prompt: str, payload: str) -> str:
        if not self.base_url or not self.model:
            self.check()
        msgs = [{"role": "system", "content": prompt},
                {"role": "user", "content": payload}]
        try:
            if self.kind == "ollama":
                # think=False: Gemma 4 처럼 생각이 기본으로 켜진 모델은 한 묶음에 2천 토큰씩
                # 생각을 늘어놓아 50초씩 걸리고, 가끔 형식이 어긋나 HTTP 500 으로 끊깁니다.
                # (Gemma4-26B-A4B IQ4_XS 실측: 켜면 52초/2102토큰, 끄면 1.4초/45토큰)
                got = self._post(self.base_url + "/api/chat", {
                    "model": self.model, "messages": msgs, "stream": False,
                    "keep_alive": "30m", "think": False,
                    "options": {"temperature": 0.2, "num_ctx": self.NUM_CTX},
                }, timeout=self.TIMEOUT)
                return str((got.get("message") or {}).get("content") or "")
            got = self._post(self.base_url + "/v1/chat/completions", {
                "model": self.model, "messages": msgs,
                "temperature": 0.2, "stream": False,
            }, timeout=self.TIMEOUT)
            return str(got["choices"][0]["message"]["content"] or "")
        except urllib.error.HTTPError as exc:
            said = ""
            try:
                said = exc.read().decode("utf-8", "replace")[:200]
            except Exception:                           # noqa: BLE001
                pass
            raise RuntimeError(
                f"로컬 서버가 요청을 거절했습니다 (HTTP {exc.code}). {said}") from None
        except (TimeoutError, OSError) as exc:
            if "timed out" in str(exc).lower() or isinstance(exc, TimeoutError):
                raise RuntimeError(
                    f"로컬 모델이 {self.TIMEOUT}초 안에 답하지 않았습니다. "
                    "더 작은 모델을 쓰거나, 그래픽카드 메모리가 넉넉한지 보세요."
                ) from None
            raise RuntimeError(
                f"로컬 서버({self.base_url})에 연결할 수 없습니다. "
                f"서버가 켜져 있는지 보세요. ({exc})") from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise RuntimeError("로컬 서버의 대답 모양을 읽지 못했습니다.") from None

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        if len(texts) > 1 and self._single:
            raise Unbatchable("묶음이 계속 어긋나 하나씩 보냅니다")
        raw = _strip_llm(self._ask(self._prompt(src, dst),
                                   json.dumps(texts, ensure_ascii=False)))
        arr = _json_array(raw)
        if arr is not None and len(arr) == len(texts):
            self._misses = 0
            return arr
        if len(texts) > 1:
            # 묶음만 버리고 하나씩 다시 — 짝이 어긋난 번역을 넣느니 느린 편이 낫습니다.
            self._misses += 1
            if self._misses >= self.MISS_LIMIT:
                self._single = True
            raise Unbatchable(
                f"묶어 보냈더니 {len(texts)}개가 아니라 "
                f"{len(arr) if arr is not None else '알 수 없는 수'}개가 왔습니다")
        if arr is None and raw.strip() and not raw.lstrip().startswith(("[", "{")):
            # 하나만 보냈는데 배열 없이 번역문만 온 경우. 따옴표만 걷어 씁니다.
            # 제어문자·줄 수가 어긋났으면 뒤의 protect.roundtrip 이 걸러 냅니다.
            return [raw.strip().strip('"').strip("“”")]
        raise RuntimeError("로컬 모델이 번역문을 알아볼 수 있게 돌려주지 않았습니다: "
                           + raw[:120])


# 일본식 문장부호 → 한국식. 「」『』 는 대사 표시라 남깁니다. 전각 공백(　)도
# 남깁니다 — 쯔꾸르 게임은 그걸로 줄을 맞추는 일이 많습니다.
_KO_PUNCT = {"。": ".", "．": ".", "、": ",", "，": ",", "！": "!", "？": "?",
             "：": ":", "；": ";"}
_KO_PUNCT_RE = re.compile("[" + "".join(_KO_PUNCT) + "]")


def ko_punct(text: str) -> str:
    """``잠깐만、루크！혼자`` → ``잠깐만, 루크! 혼자``.

    바꾼 부호 바로 뒤에 글자가 붙어 있으면 한 칸 띄웁니다(한국어 띄어쓰기).
    원래부터 반각이던 부호는 건드리지 않습니다 — 쯔꾸르의 ``\\!`` ``\\.`` 같은
    제어문자가 반각 부호라서, 그쪽은 손대면 안 됩니다.
    """
    def sub(m: re.Match) -> str:
        out = _KO_PUNCT[m.group(0)]
        nxt = text[m.end():m.end() + 1]
        if out in ".,!?:;" and nxt and (nxt.isalnum()) and not (
                out in ".," and nxt.isdigit() and m.start() > 0
                and text[m.start() - 1].isdigit()):
            out += " "                  # 1，000 / 3．5 같은 숫자는 붙여 둡니다
        return out

    return _KO_PUNCT_RE.sub(sub, text)


_HAS_KANA = re.compile(r"[぀-ヿ]")
_HAS_HANGUL = re.compile(r"[가-힣ㄱ-ㆎ]")
_HAS_LATIN_WORD = re.compile(r"[A-Za-z]{3,}")
_NO_TAGS = re.compile(r"<[^>]*>|\\[A-Za-z]+(?:\[[^\]]*\])?")   # <color=..> · \c[2] 는 빼고 봅니다


class SkipLine(RuntimeError):
    """이 번역기로는 옮기지 않는 줄. 다시 시도해도 같으니 기다리지 않고 바로 실패로 둡니다."""


class ChineseLine(SkipLine):
    """일본어 전용 모델에 들어온 중국어 줄. 끝에 구글 번역으로 다시 시도합니다."""


_HAS_HAN = re.compile(r"[㐀-鿿]")
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")


def _script(cell: str) -> str:
    if _HAS_KANA.search(cell):
        return "ja"
    if _HAS_HAN.search(cell):
        return "zh"
    if _LATIN_WORD.search(cell):
        return "en"
    return ""


def multilang_cells(text: str) -> list[str] | None:
    """``Info|MasterBreeder|播种…|進行…|One who…|女性を…|`` 처럼 **여러 언어가 칸으로
    나뉜 한 줄**이면 칸 목록을, 아니면 ``None``.

    글자가 든 칸이 셋 이상이고, 그 칸들이 두 가지 이상의 문자(일본어·한자·영문)로
    되어 있을 때만 표로 봅니다. 대사 속에 ``|`` 가 한두 번 들어간 것은 건드리지 않습니다.
    """
    if text.count("|") < 2 or "\n" in text:
        return None
    cells = text.split("|")
    filled = [c for c in cells if c.strip()]
    kinds = {_script(c) for c in filled} - {""}
    if len(filled) >= 3 and len(kinds) >= 2:
        return cells
    return None


class _RepeatLoop(Exception):
    """모델이 같은 말을 되풀이하다 서버가 끊었습니다(``token repeat limit reached``)."""


# 길게 늘인 소리(비명·신음 등). 이런 줄을 그대로 주면 모델이 「에에에에…」 에서
# 못 빠져나와 Ollama 가 요청을 끊어 버립니다.
_LONG_MARKS = "～〜ー―─━…・"
_RUN_MARK = re.compile("([" + _LONG_MARKS + r"])\1+")
_RUN_ANY = re.compile(r"([^\x00-\x7F])\1+")       # 반각(제어문자)은 건드리지 않습니다


_HALF_KANA = re.compile(r"[｡-ﾟ]+")


def _plain_voice(text: str) -> str:
    """신음·비명에 붙는 꾸밈을 걷어냅니다: 홀로 선 탁점 ``゛`` ``゜`` 와 반각 가나 ``ｯ``.

    ``う゛お゛おぉ゛ｯ`` 를 그대로 주면 모델이 반복에 빠지는데, ``うおおぉッ`` 로
    주면 멀쩡히 옮깁니다(실제 모델로 확인). 한국어엔 탁점 표기가 없어서 잃는 것도 없습니다.
    """
    text = _HALF_KANA.sub(lambda m: unicodedata.normalize("NFKC", m.group(0)), text)
    text = text.replace("゛", "").replace("゜", "")
    return unicodedata.normalize("NFC", text)


# 일본어에는 거의 안 쓰고 중국어에만 흔한 글자. 가나가 하나도 없는 줄에 이게 있으면
# 중국어로 봅니다. (了·会·個·与 처럼 일본어에도 흔한 글자는 일부러 뺐습니다.)
#   · 중국어 낱말:         的 呢 吧 啊 找 很 您 妳 裡
#   · 번체(일본 신자체와 모양이 다른 것): 裝(装) 輕(軽) 鐵(鉄) 戰(戦) 劍(剣) …
#   · 간체:                们 这 说 让 对 从 还 个 时 间 开 门 …
# 실제 게임(번체 중국어 DB + 일본어 대사)에서 장비 설명·이름이 이걸로 걸립니다.
# **일본어 신자체와 모양이 같은 간체(装·体·点·万·国·学·宝·医·声·双·断·虫·属·没 등)는
# 넣으면 안 됩니다.** 처음에 넣었다가 일본어 '装備' 가 중국어로 걸렸습니다.
_ZH_ONLY = set(
    "的呢吧啊找很您妳裡嗎吗麼么誰谁盔鐲袍爾艾凱歐"
    "讓這們說對從還會來發體當實點萬聽應變經鬥戰國學寶藥醫歡樂劍覺壞斷續總聲歲歷驗險雙氣"
    "裝亞輕鐵與爲擊敵靈鍊龜蟲髮傳屬圓"
    "让这们说对从还个时间开关门车东马鱼鸟长发见听应变经过进运战"
    "药欢乐剑觉坏续总岁历验险惊电气亚轻铁钢银龙鳞击敌灵炼龟传给"
)


def looks_chinese(text: str) -> bool:
    return not _HAS_KANA.search(text) and any(c in _ZH_ONLY for c in text)


def keep_for_source(texts, src: str) -> set[str]:
    """자동 번역 창에서 고른 **원문 언어**에 맞는 줄만 고릅니다. ``auto`` 면 전부.

    여러 언어를 담은 게임에서 일본어를 골라도 영어·중국어 줄까지 전부 번역기로 가서
    시간이 몇 배 걸렸습니다. 고른 언어가 아닌 줄은 **보내지 않고 그대로 둡니다**
    (프로젝트에서 지우지 않으니, 나중에 '자동 감지' 로 나머지만 따로 돌릴 수 있습니다).

    일본어를 고르면:
      · 가나가 있으면 일본어                        → 보냄
      · 여러 언어 표 줄은 일본어 칸이 있는 것만       → 보냄(일본어 칸만 옮겨짐)
      · 한자만 있는 줄은 중국어 표시가 없고, 게임 전체가 중국어 위주가 아닐 때만 → 보냄
      · 영어·한국어·숫자뿐인 줄                      → 건너뜀
    """
    texts = list(dict.fromkeys(texts))
    if not src or src == "auto":
        return set(texts)
    from . import langs

    if src == "ja":
        votes: dict[int, dict[int, int]] = {}
        han_only = zh_marked = 0
        for t in texts:
            cells = multilang_cells(t)
            if cells is not None:
                v = votes.setdefault(len(cells), {})
                for i, c in enumerate(cells):
                    if _HAS_KANA.search(c):
                        v[i] = v.get(i, 0) + 1
            elif not _HAS_KANA.search(t) and _HAS_HAN.search(t):
                han_only += 1
                zh_marked += looks_chinese(t)
        ja_col = {n: max(v, key=v.get) for n, v in votes.items() if v}
        zh_game = zh_marked >= 10 and zh_marked >= 0.3 * han_only
        out = set()
        for t in texts:
            cells = multilang_cells(t)
            if cells is not None:
                i = ja_col.get(len(cells))
                if (i is not None and cells[i].strip()) or any(_HAS_KANA.search(c) for c in cells):
                    out.add(t)
                continue
            kind = langs.guess(t)
            if kind == "ja" or (kind == "han" and not looks_chinese(t) and not zh_game):
                out.add(t)
        return out
    if src == "zh":
        return {t for t in texts if langs.guess(t) == "han" and multilang_cells(t) is None}
    if src == "en":
        return {t for t in texts if langs.guess(t) == "en" and multilang_cells(t) is None}
    return set(texts)


def _shorten_runs(text: str, keep: int) -> str:
    """같은 글자가 ``keep`` 개 넘게 이어지면 ``keep`` 개로 줄입니다(늘임표는 최대 2)."""
    text = _RUN_MARK.sub(lambda m: m.group(1) * min(len(m.group(0)), max(1, keep - 1)), text)
    return _RUN_ANY.sub(lambda m: m.group(1) * min(len(m.group(0)), keep), text)


def _clamp_runs(src: str, out: str) -> str:
    """번역문에서 원문보다 길게 늘어난 반복을 잘라냅니다.

    ``～～～～`` 를 받아 ``～～～～～～～`` 로 늘려 내놓는 일이 있습니다.
    늘임표는 원문에 있던 길이까지, 다른 글자는 원문의 가장 긴 반복(최소 3)까지.
    """
    def longest(ch: str | None) -> int:
        runs = [len(m.group(0)) for m in _RUN_ANY.finditer(src)
                if ch is None or m.group(1) == ch]
        single = 1 if (ch and ch in src) else 0
        return max(runs + [single])

    top = max(longest(None), 3)

    def sub(m: re.Match) -> str:
        ch = m.group(1)
        limit = (longest(ch) or 3) if ch in _LONG_MARKS else top
        return ch * min(len(m.group(0)), limit)

    return _RUN_ANY.sub(sub, out)


_HANGUL_RUN = re.compile(r"[가-힣]+")


def fix_glossary_names(src: str, out: str, pairs: list[tuple[str, str]]) -> str:
    """원문에 용어집 이름이 있는데 번역에 그 표기가 없으면, **한 글자만 다른** 표기를 바로잡습니다.

    모델이 용어집을 거의 따르지만 가끔 ``릴리스`` 를 ``리리스`` 로 씁니다(동시 처리 중의
    미세한 차이). 세 글자 이상인 이름만 고칩니다 — 두 글자 이름(``루리``)은 한 글자만
    달라도 ``우리`` 같은 보통 낱말과 겹칩니다.
    """
    for k, v in pairs:
        if k not in src or v in out or len(v) < 3 or not _HANGUL_RUN.fullmatch(v):
            continue
        n = len(v)

        def near(word: str) -> bool:
            return len(word) == n and sum(a != b for a, b in zip(word, v)) == 1

        for m in list(_HANGUL_RUN.finditer(out)):
            w = m.group(0)
            # 낱말 앞부분이 이름일 수 있습니다(리리스는 → 리리스 + 는).
            if len(w) >= n and near(w[:n]):
                out = out[:m.start()] + v + out[m.start() + n:]
                break
    return out


@register
class LocalRaw(LocalLLM):
    """**번역 전용으로 학습된** 로컬 모델용 — 원문만 한 줄씩 보냅니다.

    보기: ``hell0ks/ja-ko-vn-12b-v2`` (Gemma 3 12B 를 일→한 비주얼노벨 번역으로
    학습). 이런 모델은 "JSON 배열로 답하라" 같은 지시를 배운 적이 없습니다.
    만든 이가 정한 대로만 보냅니다:

      · 사용자 칸에는 **원문만**. 지시문은 모델 틀(template)이 알아서 붙입니다.
      · 시스템 칸(= '번역 지침')에는 용어집을 ``原文=번역,原文=번역`` 꼴로.
      · 제어문자는 **원래 모양 그대로** — 게임 원문 그대로 학습했습니다.
        돌려받은 뒤 코드가 같은 차례로 남았는지 확인합니다.
      · 온도 0.1, 반복 벌점 1.05, 문맥 4096(만든 이가 시험한 만큼).
    """

    key_id = "local_raw"
    label = "로컬 LLM — 번역 전용 모델 (원문만 한 줄씩)"
    batch_size = 1
    # 한 줄씩이지만 **다섯 줄을 동시에** 보냅니다. Ollama 의 OLLAMA_NUM_PARALLEL 이
    # 5 이상이어야 실제로 동시에 처리되고, 그보다 작으면 Ollama 안에서 줄을 서서
    # 차례로 처리됩니다(느려질 뿐 틀리지는 않습니다).
    # RX 9070 XT 16GB · 12B Q4 · 문맥 4096 · 유튜브 재생 중 실측:
    #   3줄 3.43줄/초 12.2GB  ·  4줄 3.75줄/초 12.2GB  ·  5줄 3.87줄/초 13.0GB
    workers = 5
    plain_codes = True
    note = ("번역만 하도록 학습된 모델용입니다(예: ja-ko-vn). 지시문 없이 원문만 "
            "한 줄씩 보내고, 용어집은 '원문=번역' 꼴로 함께 넘깁니다. "
            "일본어가 아닌 줄(중국어·영어)은 건너뛰었다가 마지막에 이 PC 의 일반 로컬 모델"
            "(Gemma 등)로 다시 번역합니다 — 일반 모델이 없을 때만 구글 번역(인터넷)으로 갑니다. "
            "일반 대화형 모델은 위의 [로컬 LLM] 을 쓰세요.")

    NUM_CTX = 4096
    TEMPERATURE = 0.1
    REPEAT_PENALTY = 1.05
    MAX_OUT = 1024         # 같은 말을 끝없이 되풀이하는 사고를 막습니다

    def __init__(self, api_key: str = "", model: str = "",
                 base_url: str = "") -> None:
        super().__init__(api_key, model, base_url)
        # 중국어라서 건너뛴 원문들. 일본어를 다 끝낸 뒤 구글로 다시 돌릴 대상입니다.
        self.zh_skipped: set[str] = set()
        self.ja_col: dict[int, int] = {}     # 표의 칸 수 → 일본어 칸 위치 (prepare 가 채움)
        self.zh_game = False                # 가나 없는 한자 줄을 모두 중국어로 볼까

    def _pick_model(self, models: list[str]) -> str:
        """모델 칸이 비었으면 **번역 전용 모델**(이름에 ja-ko · translat 등)을 먼저 고릅니다.

        모델을 둘 이상 받아 두면 목록 첫째가 대화형(Gemma 등)일 수 있습니다. 그걸 원문만
        보내는 이 엔진에 쓰면 긴 설명을 늘어놓아 한 줄에 몇 분씩 걸렸습니다(실제로 겪음).
        """
        hinted = [m for m in models if self.TRANSLATION_HINT.search(m)]
        return (hinted or models)[0]

    def _system(self, text: str | None = None) -> str:
        """번역 지침. ``text`` 를 주면 **그 줄에 나오는 용어집 항목만** 넣습니다.

        용어집 통째를 매 줄에 붙였더니, 이름이 하나도 없는 짧은 줄(``保存済み``)에서
        모델이 지침을 그대로 베껴 ``필리아=필리아, 릴리스=릴리스…`` 를 답하거나, 답 앞에
        ``answer`` 를 붙였습니다(실제 모델로 확인). 관계없는 이름은 보내지 않습니다.
        """
        parts = []
        if self.glossary_text:
            pairs = []
            for ln in self.glossary_text.splitlines():
                if " → " not in ln:
                    continue
                k = ln.split(" → ", 1)[0].strip()
                if k and (text is None or k in text):
                    pairs.append(ln.replace(" → ", "="))
            if pairs:
                parts.append(",".join(pairs))
        if self.extra_instruction:
            parts.append(self.extra_instruction)
        return "\n".join(parts)

    def _ask_raw(self, text: str, hard: bool = False, plain: bool = False,
                 temp: float | None = None, penalty: float | None = None) -> str:
        """``hard`` 면 답 길이를 원문에 맞게 짧게 묶습니다.

        반복 벌점은 **올리지 않습니다.** 1.2 로 올렸더니 원문 글자까지 벌을 받아
        번역 대신 ``answer`` 같은 엉뚱한 낱말을 내놓았습니다.
        """
        if not self.base_url or not self.model:
            self.check()
        sys_txt = "" if plain else self._system(text)
        msgs = ([{"role": "system", "content": sys_txt}] if sys_txt else []) + \
               [{"role": "user", "content": text}]
        penalty = self.REPEAT_PENALTY if penalty is None else penalty
        temperature = self.TEMPERATURE if temp is None else temp
        cap = min(self.MAX_OUT, 3 * len(text) + 32) if hard else self.MAX_OUT
        try:
            if self.kind == "ollama":
                got = self._post(self.base_url + "/api/chat", {
                    "model": self.model, "messages": msgs, "stream": False,
                    "keep_alive": "30m",
                    "options": {"temperature": temperature,
                                "repeat_penalty": penalty,
                                "num_ctx": self.NUM_CTX,
                                "num_predict": cap},
                }, timeout=self.TIMEOUT)
                return str((got.get("message") or {}).get("content") or "")
            got = self._post(self.base_url + "/v1/chat/completions", {
                "model": self.model, "messages": msgs, "stream": False,
                "temperature": temperature,
                "repeat_penalty": penalty,
                "max_tokens": cap,
            }, timeout=self.TIMEOUT)
            return str(got["choices"][0]["message"]["content"] or "")
        except urllib.error.HTTPError as exc:
            said = ""
            try:
                said = exc.read().decode("utf-8", "replace")[:200]
            except Exception:                           # noqa: BLE001
                pass
            if "repeat" in said.lower():
                raise _RepeatLoop(said) from None
            raise RuntimeError(
                f"로컬 서버가 요청을 거절했습니다 (HTTP {exc.code}). {said}") from None
        except (TimeoutError, OSError) as exc:
            if "timed out" in str(exc).lower() or isinstance(exc, TimeoutError):
                raise RuntimeError(
                    f"로컬 모델이 {self.TIMEOUT}초 안에 답하지 않았습니다.") from None
            raise RuntimeError(
                f"로컬 서버({self.base_url})에 연결할 수 없습니다. "
                f"서버가 켜져 있는지 보세요. ({exc})") from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise RuntimeError("로컬 서버의 대답 모양을 읽지 못했습니다.") from None

    def _ask_line(self, t: str) -> str:
        """반복에 빠지면 늘인 소리를 점점 줄여 가며 다시 묻습니다.

        「きゃあああああああああ」 → 「きゃあああ」 → 「きゃあ」. 늘인 길이가 조금
        줄어드는 대신 번역이 됩니다. 셋 다 안 되면 사람이 고칠 줄로 남깁니다.
        """
        try:
            return self._ask_raw(t)
        except _RepeatLoop:
            pass
        got = self._unloop(t)
        if got is not None:
            return got
        # 이 모델로는 안 됩니다. 끝에 일반 로컬 모델(Gemma 등)로 다시 돌립니다(중국어 줄과 같은 길).
        # 온도를 올려 다시 묻거나 줄마다 나눠 물어도 답은 나오지만 뜻이 틀렸습니다
        # (「おちんちん」→ "오빠야"). 같은 6줄을 Gemma 는 모두 제대로 옮겼습니다.
        self.zh_skipped.add(t)
        raise ChineseLine(
            "번역 모델이 같은 말을 되풀이하다 멈춘 줄(신음·반복 등)이라, 끝에 다른 번역기로 다시 번역합니다.")

    def _unloop(self, t: str) -> str | None:
        """반복에 빠진 줄을 살리는 차례: 꾸밈 걷기 → 늘인 소리 줄이기."""
        plain = _plain_voice(t)
        tried = {t}
        for cand in (plain, _shorten_runs(plain, 3), _shorten_runs(plain, 1)):
            if cand in tried:
                continue
            tried.add(cand)
            try:
                return self._ask_raw(cand, hard=True)
            except _RepeatLoop:
                continue
        return None

    def prepare(self, texts: list[str]) -> None:
        """번역을 시작하기 전에 **전체를 한 번 훑어** 판단 근거를 모읍니다(translate_entries 가 부름).

        · 표의 일본어 칸 위치: 칸 수가 같은 줄끼리 어느 칸에 가나가 가장 많이 나오는지 셉니다.
          ``Semen|精液量|精液量|Semen|精液量|`` 처럼 일본어 칸이 한자뿐인 줄도 그 위치로 압니다.
        · 중국어 게임인가: 가나 없는 한자 줄 가운데 중국어 표시가 뚜렷한 줄이 많으면,
          ``星期一上午`` 처럼 표시가 없는 한자 줄도 중국어로 봅니다.
        """
        votes: dict[int, dict[int, int]] = {}
        han_only = zh_marked = 0
        for t in texts:
            cells = multilang_cells(t)
            if cells is not None:
                v = votes.setdefault(len(cells), {})
                for i, c in enumerate(cells):
                    if _HAS_KANA.search(c):
                        v[i] = v.get(i, 0) + 1
                continue
            if not _HAS_KANA.search(t) and _HAS_HAN.search(t):
                han_only += 1
                zh_marked += looks_chinese(t)
        self.ja_col = {n: max(v, key=v.get) for n, v in votes.items() if v}
        self.zh_game = zh_marked >= 10 and zh_marked >= 0.3 * han_only

    def _foreign(self, t: str) -> bool:
        """이 모델(일본어 전용)에 주면 안 되는 줄인가: 중국어, 또는 일본어 없는 영어 문장."""
        if _HAS_KANA.search(t):
            return False
        if looks_chinese(t) or (getattr(self, "zh_game", False) and _HAS_HAN.search(t)):
            return True
        # 영어 문장(낱말 둘 이상). 'HP' 'Lv' 같은 짧은 표시는 그대로 모델에 둡니다.
        return not _HAS_HAN.search(t) and len(_LATIN_WORD.findall(_NO_TAGS.sub("", t))) >= 2

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        out = []
        for t in texts:
            if not t.strip():
                out.append(t)
                continue
            cells = multilang_cells(t)
            if cells is not None:
                out.append(self._row(t, cells, dst))
                continue
            if self._foreign(t):
                # 일→한 전용 모델에 중국어·영어를 주면 엉뚱한 말을 지어냅니다
                # (讓%1沉默了！ → "잠깐만!"). 그럴듯한 오역을 넣느니 건너뛰고,
                # 일본어를 다 끝낸 뒤 일반 로컬 모델(없으면 구글)로 따로 돌립니다(webui 의 자동 번역).
                self.zh_skipped.add(t)
                raise ChineseLine(
                    "일본어가 아닌 문장(중국어·영어)이라 이 모델(일본어→한국어 전용)로는 "
                    "건너뜁니다. 일본어 번역이 끝나면 다른 번역기로 다시 번역합니다.")
            out.append(self._one(t, dst))
        return out

    def _row(self, t: str, cells: list[str], dst: str) -> str:
        """여러 언어가 한 줄에 든 표(``ID|简体|繁體|English|日本語|``)는 **일본어 칸만** 옮깁니다.

        게임은 설정한 언어의 칸을 골라 보여 줍니다. 줄 통째로 주면 모델이 네 언어를
        한꺼번에 받아 엉뚱한 말을 내놓고, 다른 칸까지 바뀌면 그 언어 설정이 깨집니다.
        일본어 칸이 없는 표(중국어뿐)는 끝에 일반 로컬 모델(없으면 구글)로 문장 칸만 옮깁니다.
        """
        ja = getattr(self, "ja_col", {}).get(len(cells))
        if ja is None and not any(_HAS_KANA.search(c) for c in cells):
            self.zh_skipped.add(t)
            raise ChineseLine("여러 언어가 섞인 표인데 일본어 칸이 없습니다. "
                              "끝에 다른 번역기로 문장 칸만 다시 번역합니다.")
        out = []
        for i, c in enumerate(cells):
            if c.strip() and (i == ja if ja is not None else _HAS_KANA.search(c)):
                lead = c[:len(c) - len(c.lstrip())]
                tail = c[len(c.rstrip()):]
                out.append(lead + self._one(c.strip(), dst) + tail)
            else:
                out.append(c)
        return "|".join(out)

    @staticmethod
    def _junk(src: str, got: str) -> bool:
        """엉뚱한 답인가: 일본어를 줬는데 한글 없이 영어 낱말만 왔거나(``answer``),
        원문에 없는 ``이름=이름`` 꼴이 들어 있으면(지침을 베낀 것)."""
        if "=" not in src and re.search(r"[^\s=,]=[^\s=,]", got):
            return True
        return bool(_HAS_KANA.search(src) and not _HAS_HANGUL.search(got)
                    and _HAS_LATIN_WORD.search(_NO_TAGS.sub("", got)))

    def _one(self, t: str, dst: str) -> str:
        """일본어 한 줄을 옮기고 다듬습니다."""
        body = t.strip()
        got = _drop_artifact(_strip_llm(self._ask_line(body)))
        if self._junk(t, got) and self._system(body):
            # 그래도 엉뚱한 말이면 지침(용어집) 없이 한 번 더 — 지침이 붙을 때만 생기는 버릇입니다.
            got = _drop_artifact(_strip_llm(self._ask_raw(body, plain=True)))
        got = _clamp_runs(t, got)
        # 원문이 한 줄인데 여러 줄로 늘어났으면, 뒤에 덧붙인 말(설명 등)입니다.
        if "\n" not in body and "\n" in got:
            got = got.split("\n", 1)[0]
        for close in ("」", "』"):
            if body.endswith(close) and not got.rstrip().endswith(close):
                got = got.rstrip() + close
                break
        # 앞뒤의 공백·줄바꿈은 **원문 그대로** 돌려놓습니다. 들여쓰기(전각 공백)는
        # 대사창 모양이고, 유니티에서는 줄바꿈 하나하나가 제어문자라 끝의 ``\n`` 이
        # 빠지면 그 줄이 "제어문자가 사라졌습니다" 로 버려졌습니다(``222\n`` 등).
        lead = t[:len(t) - len(t.lstrip())]
        tail = t[len(t.rstrip()):]
        got = lead + got.strip() + tail
        if not got.strip():
            raise RuntimeError("로컬 모델이 빈 번역문을 돌려줬습니다.")
        if (dst or "").lower().startswith("ko") and self._junk(t, got):
            # 일본어를 줬는데 한글 하나 없이 영어 낱말만 왔습니다(``answer`` 등).
            raise RuntimeError(f"로컬 모델이 번역 대신 엉뚱한 말을 돌려줬습니다: {got[:40]}")
        if (dst or "").lower().startswith("ko"):
            # 직역 모델이라 。！？、 를 그대로 둡니다. 한국어 게임에선 어색하고,
            # 글꼴에 따라 깨져 보이기도 합니다.
            got = ko_punct(got)
        if self.glossary_text:
            pairs = [tuple(x.strip() for x in ln.split(" → ", 1))
                     for ln in self.glossary_text.splitlines() if " → " in ln]
            got = fix_glossary_names(t, got, pairs)
        return got


@register
class GeminiAPI(_LLM):
    """구글 Gemini.

    **모델 이름을 코드에 박아 두면 언젠가 반드시 죽습니다.** 실제로
    그랬습니다 — ``gemini-2.0-flash`` 가 서비스 종료되면서 이 엔진을 쓰는
    사람 전부가 404 를 받았고, 화면에 모델을 바꿀 칸도 없어 스스로
    빠져나갈 방법이 없었습니다.

    그래서 이제 **키에게 직접 물어봅니다.** 구글은 "이 키로 쓸 수 있는
    모델 목록" 을 알려주는 창구를 두고 있습니다. 거기서 골라 쓰면 이름이
    바뀌어도 따라갑니다. 물어보지 못하면 아는 이름들을 차례로 시도합니다.
    """

    key_id = "gemini"
    label = "Gemini (구글 AI 키)"
    needs_key = True
    note = ("aistudio.google.com 에서 무료 키를 받을 수 있습니다. "
            "쓸 모델은 키에게 물어 알아서 고릅니다.")

    BASE = "https://generativelanguage.googleapis.com/v1beta"
    # 물어보지 못했을 때 차례로 시도할 이름들.
    #
    # **여기에 지어낸 이름을 넣으면 안 됩니다.** 실제로 그랬습니다 — 제가
    # 있을 법한 이름을 앞에 두었더니, 목록을 못 물어본 사람은 없는 모델로
    # 45,000건을 통째로 실패했습니다. 그래서 구글이 **별칭으로 유지하는**
    # 이름만 둡니다. 별칭은 실제 모델이 바뀌어도 따라갑니다.
    KNOWN = ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.0-flash")

    def __init__(self, api_key: str = "", model: str = "") -> None:
        super().__init__(api_key, model or "")
        self._picked = model or ""
        self._dead: set[str] = set()       # 404 를 받은 이름들
        self._asked = False                # 목록을 물어봤나

    def available(self) -> list[str]:
        """이 키로 쓸 수 있는 모델 이름들. 못 물어보면 빈 목록."""
        try:
            raw = _get_auth(f"{self.BASE}/models", self.api_key)
            got = json.loads(raw).get("models") or []
        except Exception:                               # noqa: BLE001
            return []
        out = []
        for m in got:
            name = str(m.get("name") or "").rsplit("/", 1)[-1]
            if not name:
                continue
            if "generateContent" not in (m.get("supportedGenerationMethods")
                                         or ["generateContent"]):
                continue
            out.append(name)
        return out

    def candidates(self) -> list[str]:
        """써 볼 이름들. 키가 알려 준 것이 먼저, 그다음이 별칭."""
        got = [m for m in self.available()
               if "image" not in m and "preview" not in m and "exp" not in m]
        # 값싸고 빠른 flash 계열을 먼저. 없으면 아무거나.
        got.sort(key=lambda m: (0 if "flash" in m else 1, len(m)))
        out = got + [k for k in self.KNOWN if k not in got]
        return [m for m in out if m not in self._dead]

    def _model(self) -> str:
        if self._picked and self._picked not in self._dead:
            return self._picked
        left = self.candidates()
        if not left:
            raise RuntimeError(self._nothing_works())
        self._picked = left[0]
        return self._picked

    def _nothing_works(self) -> str:
        """**한 번만** 나오는 말이라야 뜻이 있습니다.

        예전에는 45,000건이 같은 말을 2,257번 되풀이했습니다. 게다가
        '최신판으로 올리세요' 라고 했는데, 그분은 이미 최신판이었습니다.
        """
        seen = self.available()
        if seen:
            return ("이 키로 쓸 수 있는 모델이 있는데 전부 거절당했습니다: "
                    + ", ".join(seen[:6]))
        return ("이 키로 쓸 수 있는 모델을 하나도 못 찾았습니다. "
                "aistudio.google.com 에서 키가 살아 있는지, "
                "Generative Language API 가 켜져 있는지 보세요.")

    def check(self) -> None:
        """**시작하기 전에** 한 번 확인합니다.

        4만 건을 다 실패하고 나서 알려주는 것은 알려주는 게 아닙니다.
        """
        super().check()
        if self._picked:
            return
        if not self.candidates():
            raise RuntimeError(self._nothing_works())

    def _ask(self, prompt: str, payload: str) -> str:
        body = {"systemInstruction": {"parts": [{"text": prompt}]},
                "contents": [{"role": "user", "parts": [{"text": payload}]}]}
        last: Exception | None = None
        # 이름 하나가 안 되면 **다음 이름으로 갈아탑니다.** 예전에는 처음
        # 고른 이름을 끝까지 물고 늘어져, 그게 없는 이름이면 전부
        # 실패했습니다.
        for _try in range(4):
            name = self._model()
            try:
                raw = _post(f"{self.BASE}/models/{name}:generateContent",
                            json.dumps(body).encode("utf-8"),
                            {"x-goog-api-key": self.api_key,
                             "Content-Type": "application/json"}, timeout=180)
            except Exception as exc:                    # noqa: BLE001
                if getattr(exc, "code", None) != 404:
                    raise
                self._dead.add(name)
                self._picked = ""
                last = exc
                continue
            cand = json.loads(raw)["candidates"][0]
            return "".join(part.get("text", "")
                           for part in cand["content"]["parts"])
        raise RuntimeError(self._nothing_works()) from last


@register
class Papago(Provider):
    key_id = "papago"
    label = "파파고 (네이버 클라우드 키)"
    needs_key = True
    batch_size = 1
    workers = 2
    note = ("네이버 클라우드에서 받은 두 값을 '아이디:비밀키' 처럼 "
            "가운데 쌍점을 넣어 한 줄로 적으세요. 한국어 말맛이 좋습니다.")

    # 파파고가 아는 말. 모르는 말을 보내면 400 이 옵니다.
    KNOWN = {"ko", "en", "ja", "zh-CN", "zh-TW", "vi", "id", "th", "de",
             "ru", "es", "it", "fr"}
    ALIAS = {"zh": "zh-CN", "zh-cn": "zh-CN", "zh-tw": "zh-TW", "jp": "ja"}

    def check(self) -> None:
        super().check()
        if ":" not in self.api_key:
            raise RuntimeError(
                "파파고는 키가 둘입니다. '아이디:비밀키' 처럼 가운데 쌍점을 "
                "넣어 한 줄로 적어 주세요.")

    def _lang(self, code: str) -> str:
        code = (code or "").strip()
        code = self.ALIAS.get(code.lower(), code)
        if code not in self.KNOWN:
            raise RuntimeError(f"파파고는 '{code}' 를 모릅니다. "
                               "원문 언어를 직접 골라 주세요.")
        return code

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        cid, _, secret = self.api_key.partition(":")
        headers = {"X-NCP-APIGW-API-KEY-ID": cid.strip(),
                   "X-NCP-APIGW-API-KEY": secret.strip(),
                   "Content-Type": "application/x-www-form-urlencoded"}
        out = []
        for t in texts:
            body = urllib.parse.urlencode({
                "source": self._lang(src), "target": self._lang(dst),
                "text": t}).encode("utf-8")
            raw = _post("https://naveropenapi.apigw.ntruss.com"
                        "/nmt/v1/translation", body, headers)
            out.append(json.loads(raw)["message"]["result"]["translatedText"])
        return out


def _why(exc: Exception | None) -> str:
    """오류를 사람이 읽을 수 있는 말로. 원래 내용도 뒤에 남깁니다."""
    if exc is None:
        return "알 수 없는 까닭"
    if isinstance(exc, SkipLine):
        return str(exc)
    if getattr(exc, "code", None) == 456:
        # DeepL 전용 코드: 그 달 글자 한도(무료는 50만 자)를 다 썼다는 뜻이라
        # 기다려도, 다시 시도해도 풀리지 않습니다.
        return ("DeepL 글자 한도를 다 썼습니다(무료 키는 한 달 50만 자) — "
                "기다려도 풀리지 않습니다. deepl.com 계정에서 남은 양을 "
                "확인하고, 유료로 바꾸거나 다음 달까지 기다리거나 다른 "
                "번역 엔진을 써 보세요.")
    if throttle.is_quota(exc):
        # ChatGPT 구독과 OpenAI API 는 결제가 따로입니다. 구독이 있어도 API 잔액이
        # 없으면 이렇게 나옵니다. 서버가 한 말을 그대로 보여 줍니다.
        return ("API 잔액(크레딧)이 없거나 한도를 다 썼습니다 — 기다려도 풀리지 않습니다. "
                "platform.openai.com 의 Billing 에서 잔액과 결제 수단을 확인하세요. "
                f"(서버: {throttle.server_message(exc)})")
    said = throttle.busy_for(exc)
    if said is not None:
        return ("번역 서버가 계속 막습니다(너무 많이 불렀습니다). "
                "조금 뒤에 다시 해 보세요.")
    if is_cert_error(exc):
        # 실제 제보: DeepL 에서 'certificate has expired'. 서버 탓이 아니라 이 PC 의
        # 날짜나 낡은 인증서 목록 탓인 경우가 대부분이라, 확인할 것을 말해 줍니다.
        return ("서버 인증서를 믿을 수 없다고 나옵니다(인증서 만료 등). "
                "① PC 의 날짜·시간이 맞는지 ② 윈도우 업데이트를 했는지 확인하세요. "
                "그래도 안 되면 명령창에서 pip install certifi 를 한 번 실행한 뒤 "
                f"프로그램을 다시 켜세요. ({exc})")
    code = getattr(exc, "code", None)
    if code == 404:
        # 실제로 겪은 사고입니다. gemini-2.0-flash 가 서비스 종료되자
        # 그 엔진을 쓰던 사람 전부가 'HTTP Error 404' 만 보고 왜인지
        # 몰랐습니다. 무엇이 없어진 것인지 말해 줘야 합니다.
        # '최신판으로 올리세요' 라고 하면 안 됩니다. 실제로 최신판을 쓰던
        # 분이 그 말을 45,000번 봤습니다. 고칠 수 있는 것을 말해야 합니다.
        return ("번역기가 그 모델을 모른다고 합니다. 이름이 바뀌었거나 "
                "이 키에 권한이 없습니다. aistudio.google.com 에서 키가 "
                "살아 있는지 보시고, 그래도 안 되면 다른 엔진을 써 보세요.")
    if code in (401, 403):
        return "API 키가 틀렸거나 권한이 없습니다."
    if code == 400:
        return f"번역 서버가 요청을 거절했습니다. ({exc})"
    if isinstance(exc, (TimeoutError, OSError)) and code is None:
        return f"인터넷 연결이 끊겼거나 응답이 없습니다. ({exc})"
    said = throttle.server_message(exc) if code is not None else ""
    if said:
        # 'HTTP Error 500' 만으로는 원인을 알 수 없습니다. 서버가 한 말을 붙입니다.
        return f"{type(exc).__name__}: {exc} — 서버: {said}"
    return f"{type(exc).__name__}: {exc}"


@dataclass
class Report:
    total: int = 0
    done: int = 0
    skipped: int = 0
    failed: int = 0
    throttled: int = 0                   # 서버가 '잠깐 쉬어라' 한 횟수
    note: str = ""                       # 사람에게 해 줄 말
    problems: list[str] = field(default_factory=list)
    zh_texts: set = field(default_factory=set)   # 중국어라 건너뛴 원문(로컬 번역 전용 모델)

    def summary(self) -> str:
        s = f"자동 번역 {self.done}건 완료"
        if self.failed:
            s += f", 실패 {self.failed}건"
        if self.skipped:
            s += f", 건너뜀 {self.skipped}건"
        if self.throttled:
            s += f" (서버가 {self.throttled}번 막아 쉬었다 이어서 했습니다)"
        return s


def make_provider(pid: str, api_key: str = "", model: str = "",
                  base_url: str = "") -> Provider:
    cls = REGISTRY.get(pid)
    if cls is None:
        raise RuntimeError(f"모르는 번역 엔진: {pid}")
    # 주소를 받는 엔진은 지금 하나뿐입니다. 없는 데 넘기면 터지므로
    # 받을 수 있는 곳에만 줍니다.
    if "base_url" in inspect.signature(cls.__init__).parameters:
        p = cls(api_key, model, base_url)
    else:
        p = cls(api_key, model)
    p.check()
    return p


# 문장 하나가 번역되거나 실패할 때마다 불리는 함수(화면의 '실시간 번역 보기' 용).
# 한 번에 작업 하나만 돌기 때문에 전역 하나로 충분하고, 번역 함수들의 인자를
# 늘리지 않아도 됩니다. 부르는 쪽이 끝나면 반드시 ``set_item_hook(None)`` 으로 뺍니다.
_ITEM_HOOK = None


def set_item_hook(fn) -> None:
    global _ITEM_HOOK
    _ITEM_HOOK = fn


def _emit_item(src: str, out: str, problem: str) -> None:
    fn = _ITEM_HOOK
    if fn is None:
        return
    try:
        fn(src, out, problem)
    except Exception:                                   # noqa: BLE001
        pass                # 화면 표시가 번역을 망치면 안 됩니다


def _rescue_codes(ask, text: str, *, plain: bool, engine: str = "") -> str | None:
    """제어문자가 빠진 줄을 **잘게 나눠** 다시 번역합니다. 되면 완성된 번역, 안 되면 None.

    ``\\n[7]\\n[9]の\\n[3]も……`` 처럼 이름 코드가 몰린 줄에서 번역 모델이 가운데 코드 하나를
    빼먹었습니다(같은 줄을 다시 보내도 같은 답). 코드가 원래 자리에 남도록
    ① 줄(⏎)마다 따로 → ② 코드 하나씩 앞에 둔 조각마다 따로 → ③ 코드는 그대로 두고 글만
    번역해 이어 붙입니다. 마지막에 전체를 다시 검사해, 코드가 원문과 같은 차례로 다 있을 때만 씁니다.
    ``ask(s) -> str`` 는 한 줄을 번역해 주는 함수입니다.
    """
    code_re = protect._re_for(engine)

    def has_words(s: str) -> bool:
        return bool(re.search(r"\w", code_re.sub("", s)))

    def one(piece: str) -> str | None:
        """조각 하나(코드 포함 가능)를 번역. 코드가 그대로 남으면 결과, 아니면 None."""
        if not has_words(piece):
            return piece
        try:
            if plain:
                out = ask(piece)
                final, problem = protect.roundtrip_plain(piece, out, protect.codes_in(piece, engine=engine),
                                                         engine=engine)
            else:
                masked, codes = protect.mask(piece, engine=engine)
                final, problem = protect.roundtrip(piece, ask(masked), codes)
        except Exception:                               # noqa: BLE001
            return None
        return None if problem else final

    def pieces_of(line: str) -> list[str]:
        """``앞글 | 코드+뒷글 | 코드+뒷글 …``"""
        out, last = [], 0
        for m in code_re.finditer(line):
            if m.start() > last:
                out.append(line[last:m.start()])
            out.append(m.group(0))
            last = m.end()
        out.append(line[last:])
        # 코드 뒤 글을 그 코드에 붙입니다: [앞글, 코드, 글, 코드, 글] → [앞글, 코드글, 코드글]
        merged: list[str] = []
        for p in out:
            if merged and code_re.fullmatch(merged[-1] or "x") and not code_re.fullmatch(p or "x"):
                merged[-1] += p
            else:
                merged.append(p)
        return [p for p in merged if p != ""]

    def line_of(line: str) -> str | None:
        got = one(line)
        if got is not None:
            return got
        parts = []
        for p in pieces_of(line):
            g = one(p)
            if g is None:
                m = code_re.match(p)
                head = m.group(0) if m else ""
                body = p[len(head):]
                g2 = one(body) if body else ""
                if g2 is None:
                    return None
                g = head + g2
            parts.append(g)
        return "".join(parts)

    lines = text.split("\n")
    out_lines = []
    for ln in lines:
        got = line_of(ln)
        if got is None:
            return None
        out_lines.append(got)
    joined = "\n".join(out_lines)
    final, problem = protect.roundtrip_plain(text, joined, protect.codes_in(text, engine=engine),
                                             engine=engine)
    return None if problem else final


def translate_entries(
    entries: list,
    provider: Provider,
    *,
    src: str = "auto",
    dst: str = "ko",
    glossary: dict[str, str] | None = None,
    lang_col: str | None = None,
    engine: str = "",
    speed: str = "",
    extra_instruction: str = "",
    progress=lambda m: None,
    should_stop=lambda: False,
) -> Report:
    """``entries`` 의 원문을 번역해 ``translations[lang_col]`` 에 채웁니다.

    ``speed`` 는 **키 없이 쓰는 구글 무료에만** 뜻이 있습니다. 키를 넣고
    쓰는 곳(DeepL·Gemini·GPT)은 이런 식으로 IP 를 막지 않습니다.

    ``extra_instruction`` 은 사람이 직접 적은 추가 지시문입니다("이 번역은
    N글자 이내로" 같은 것). **말로 시키는** 번역기(Claude·GPT·Gemini·호환
    서버)만 알아듣습니다.
    """
    lang_col = lang_col or dst
    glossary = glossary or {}
    rep = Report(total=len(entries))
    if not entries:
        return rep

    if isinstance(provider, (ClaudeAPI, _LLM)) and glossary:
        provider.glossary_text = "\n".join(f"{a} → {b}" for a, b in glossary.items())
    if isinstance(provider, (ClaudeAPI, _LLM)) and extra_instruction.strip():
        provider.extra_instruction = extra_instruction.strip()

    # 같은 문장은 한 번만 부릅니다
    uniq: dict[str, list] = {}
    for e in entries:
        uniq.setdefault(e.text, []).append(e)
    progress(f"번역할 문장 {len(uniq)}개 (항목 {len(entries)}개)")

    llm = isinstance(provider, (ClaudeAPI, _LLM))     # 제어문자가 틀리면 한 줄만 다시 보낼 대상
    prep = getattr(provider, "prepare", None)
    if callable(prep):
        prep(list(uniq))                 # 전체를 한 번 훑어 판단 근거를 모읍니다(로컬 번역 전용 모델)

    plain = bool(getattr(provider, "plain_codes", False))
    masked = {t: ((t, protect.codes_in(t, engine=engine)) if plain else protect.mask(t, engine=engine))
              for t in uniq}
    keys = list(uniq)
    chunks = [keys[i:i + provider.batch_size]
              for i in range(0, len(keys), provider.batch_size)]

    results: dict[str, Result] = {}
    lock = threading.Lock()
    # 속도는 구글 무료에만 걸립니다. 그 밖의 곳은 사용자 IP 가 아니라
    # 키로 셈해서, 갈래를 늘린다고 막히지 않습니다.
    tune = throttle.speed_of(speed) if isinstance(provider, GoogleFree) else None
    if tune:
        provider.workers = tune["workers"]
        progress(f"속도: {tune['label']} — {tune['why']}")

    brake = throttle.Brake(
        scale=getattr(provider, "wait_scale", 1.0),
        gap=tune["gap"] if tune else getattr(provider, "start_gap", 0.0))
    counter = {"n": 0}
    demoted = {"done": False}

    def work(chunk: list[str]) -> None:
        if should_stop():
            return
        payload = [masked[t][0] for t in chunk]
        last = None
        # 막혀서 쉬는 것은 '실패' 가 아니라 '기다림' 입니다. 그래서 보통
        # 오류보다 훨씬 여러 번 다시 해 봅니다. 안 그러면 서버가 잠깐
        # 문을 닫은 것만으로 게임 전체 번역이 날아갑니다.
        tries = busy_tries = 0
        while tries < 3 and busy_tries < len(throttle.WAITS) + 1:
            brake.wait(should_stop)
            if should_stop():
                return
            try:
                got = provider._translate(payload, src, dst)
                brake.eased()
                break
            except Unbatchable:
                # 묶음이 안 통했습니다. 문장마다 따로 보냅니다 — 각각 속도
                # 제한·취소·재시도를 거칩니다. 한 번의 제한 검사 안에서 몰아
                # 보내면 요청마다 걸려야 할 제한을 건너뜁니다.
                for t in chunk:
                    work([t])
                return
            except Exception as exc:  # noqa: BLE001
                last = exc
                if should_stop():
                    return
                if throttle.is_quota(exc) or isinstance(exc, SkipLine):
                    # 잔액 없음·중국어 줄은 다시 해도 같습니다. 기다리지 않고 바로 실패로.
                    tries = 3
                    continue
                said = throttle.busy_for(exc)
                if said is None:
                    tries += 1
                    time.sleep(provider.retry_delay * tries)
                    continue
                busy_tries += 1
                secs = brake.hit(said)
                # '빠르게' 가 이 컴퓨터에서 안 통한다는 것이 드러나면
                # 스스로 내려갑니다. 사용자가 고른 것을 뒤집는 일이니
                # 반드시 화면에 알리고 합니다.
                if (tune and speed == "fast" and not demoted["done"]
                        and brake.hits >= throttle.GIVE_UP_FAST):
                    demoted["done"] = True
                    if brake.slow_down(throttle.SPEEDS["normal"]["gap"]):
                        with lock:
                            progress("  · [빠르게] 로 " 
                                     f"{brake.hits}번 막혔습니다. 이대로면 "
                                     "오히려 더 느립니다 — [보통] 속도로 "
                                     "낮춰서 이어 갑니다.")
                with lock:
                    if brake.hits == 1 or brake.hits % 5 == 0:
                        # '막았습니다' 는 사고처럼 읽혀서 버그로 신고가
                        # 들어옵니다. 정상 동작이라는 게 보여야 합니다.
                        progress(f"  · 잠시 쉬어 갑니다 ({secs:.0f}초) — "
                                 "서버가 속도를 늦추라고 합니다. "
                                 "그대로 두시면 알아서 이어서 합니다.")
        else:
            why = _why(last)
            with lock:
                for t in chunk:
                    results[t] = Result(problem=why)
                    _emit_item(t, "", why)
                counter["n"] += len(chunk)
                progress(f"  [{counter['n']}/{len(keys)}] 실패: {why}")
            return

        def check(src_text: str, out: str):
            codes = masked[src_text][1]
            if plain:
                return protect.roundtrip_plain(src_text, out, codes, engine=engine)
            return protect.roundtrip(src_text, out, codes)

        checked = {}
        for src_text, out in zip(chunk, got):
            final, problem = check(src_text, out)
            if (problem and "제어문자" in problem and llm and not should_stop()):
                # 말로 시키는 번역기는 묶음 속에서 표시를 헷갈리곤 합니다. 그 줄만
                # 혼자 한 번 더 보냅니다(대개 이걸로 풀립니다).
                try:
                    again = provider._translate([masked[src_text][0]], src, dst)[0]
                    f2, p2 = check(src_text, again)
                    if not p2:
                        final, problem, out = f2, None, again
                except Exception:                       # noqa: BLE001
                    pass
            if (problem and "제어문자" in problem and (llm or plain) and not should_stop()
                    and masked[src_text][1]):
                # 그래도 안 되면 줄을 잘게 나눠 다시. 코드는 원래 자리에 남깁니다.
                fixed = _rescue_codes(lambda s: provider._translate([s], src, dst)[0],
                                      src_text, plain=plain, engine=engine)
                if fixed is not None:
                    final, problem = fixed, None
                    with lock:
                        progress("  · 제어문자가 빠진 줄을 나눠 다시 번역해 살렸습니다: "
                                 + src_text.replace("\n", "⏎")[:30])
            if problem and "제어문자" in problem:
                # 무엇이 틀렸는지 보이게, 번역기가 실제로 돌려준 답을 붙입니다.
                shown = str(out).replace("\n", "⏎")
                problem = f"{problem} (번역기 답: {shown[:400]})"
            checked[src_text] = (final, problem)

        with lock:
            for src_text in chunk:
                final, problem = checked[src_text]
                if problem:
                    results[src_text] = Result(problem=problem)
                    _emit_item(src_text, "", problem)
                else:
                    results[src_text] = Result(
                        text=protect.apply_glossary(final, glossary))
                    _put(src_text, results[src_text].text)
                    _emit_item(src_text, results[src_text].text, "")
            counter["n"] += len(chunk)
            progress(f"  [{counter['n']}/{len(keys)}]")

    def _put(text: str, out: str) -> None:
        # 끝날 때까지 기다리지 않고 바로 넣어 둡니다. 번역 중 꺼져도 중간 저장분이 남습니다.
        if not out.strip() or out.strip() == text.strip():
            return
        for e in uniq.get(text, ()):
            e.translations[lang_col] = out
            if lang_col not in e.machine:
                e.machine.append(lang_col)

    was_split = getattr(provider, "split_on_miss", None)
    if isinstance(provider, GoogleFree):
        provider.split_on_miss = True
    try:
        with ThreadPoolExecutor(max_workers=provider.workers) as pool:
            list(pool.map(work, chunks))
    finally:
        if was_split is not None:
            provider.split_on_miss = was_split

    for text, group in uniq.items():
        r = results.get(text)
        if r is None or r.problem:
            rep.failed += len(group)
            if r and r.problem and len(rep.problems) < 40:
                rep.problems.append(f"{text[:40]} — {r.problem}")
            continue
        if not r.text.strip() or r.text.strip() == text.strip():
            rep.skipped += len(group)
            continue
        for e in group:
            e.translations[lang_col] = r.text
            if lang_col not in e.machine:
                e.machine.append(lang_col)
            rep.done += 1
    rep.throttled = brake.hits
    rep.zh_texts = set(getattr(provider, "zh_skipped", ()) or ())
    tip = brake.advice(provider.label)
    if tip:
        rep.note = tip
        progress("  " + tip)
    return rep


@register
class EzTransXP(Provider):
    """이지트랜스(EZTrans XP) — **이미 깔려 있으면** 쓰는 오프라인 번역기.

    한국 게임 번역판에서 "뚝딱 되는" 도구들의 정체입니다. 인터넷을 안 써서
    한도도 차단도 없고 15,000줄이 몇 분입니다. 대신 20년 된 규칙 엔진이라
    품질이 나쁩니다 — **초벌용**입니다.

    우리가 배포하지 않습니다. 상용 프로그램이고 정상 판매처가 없어서,
    이미 깔려 있는 것을 찾아 쓸 뿐입니다. 없으면 목록에 안 뜹니다.
    """

    key_id = "eztrans"
    label = "이지트랜스 (이 컴퓨터, 무제한)"
    needs_key = False
    plain_codes = True
    note = ("인터넷을 안 써서 한도도 차단도 없고 아주 빠릅니다. "
            "대신 품질이 낮으니 초벌로 쓰고 손보세요. 일본어 → 한국어만 됩니다.")
    batch_size = 200
    workers = 1

    def __init__(self, key: str = "", model: str = "", base_url: str = ""):
        super().__init__(key)
        from . import eztrans as ez

        self._ez = ez
        self._engine = ez.Engine(base_url)      # 주소 칸에 폴더를 넣게 합니다

    @staticmethod
    def only_if_present() -> bool:
        from . import eztrans as ez

        return ez.installed()

    def check(self) -> str:
        return self._engine.why

    def _translate(self, texts: list[str], src: str, dst: str) -> list[str]:
        if dst != "ko":
            raise RuntimeError("이지트랜스는 일본어를 한국어로만 바꿉니다.")
        got = self._engine.translate(list(texts))
        if len(got) != len(texts):
            raise RuntimeError(
                f"보낸 것 {len(texts)}개, 돌아온 것 {len(got)}개 — 수가 안 맞습니다.")
        return got

    def close(self) -> None:
        self._engine.close()
