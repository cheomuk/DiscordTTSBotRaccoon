"""메시지를 읽을 분위기를 정한다. 직접 지정, 문장 단서, 바로 앞 대화, 보통 순서."""

import re
import time
from collections.abc import Callable

from .text import strip_hidden

REMEMBER_SECONDS = 60.0

_PREFIX = re.compile(r"^\s*(쾌활|보통|안 ?좋음)\s*[:：]\s*")
_NAMES = {"쾌활": "bright", "보통": "normal", "안좋음": "low"}
# 뚜렷한 단서는 기억한다. 느낌표와 말줄임표(약한 단서)는 그 메시지에만 쓴다
_BRIGHT = re.compile(r"ㅋㅋ|ㅎㅎ|[😀😃😄😁😆😂🤣😊😍🥰🥳😹]")
_CRY = re.compile(r"[😢😭]|[ㅠㅜ](?![ㅠㅜ]*ㅑ)")  # 장난이나 가벼운 사과에도 써서 문맥으로 판단한다
# "안 힘들어", "힘들지 않아", "짜증 안 나" 처럼 부정한 말은 세지 않는다
_NOT_BEFORE = r"(?<!\b안 )(?<!\b안)"
_NOT_AFTER = r"(?!(?:[하나]?지[는도가]?|[하나]?진) ?않|[은이]? ?안 ?나)"
_BAD_WORDS = r"힘들|우울|속상|슬프|슬퍼|짜증|아파(?!트)"
_CRY_EMOJI = r"[😞😔😟🙁☹😥😿]"
_LOW = re.compile(rf"{_CRY_EMOJI}|{_NOT_BEFORE}(?:{_BAD_WORDS}|(?<![가-힣])미안){_NOT_AFTER}")
# 아래 셋은 ㅠㅠ 와 함께일 때만 본다. "배터리 떨어졌어" 처럼 ㅠㅠ 없이는 오판이 많다
_CRY_BAD = re.compile(rf"{_CRY_EMOJI}|{_NOT_BEFORE}(?:{_BAD_WORDS}|망했|망함|떨어졌|아프(?!리카)){_NOT_AFTER}")
_CRY_GOOD = re.compile(
    rf"{_NOT_BEFORE}(?:귀여|귀엽|감동|고마|고맙|감사|좋(?:아(?![하했지졌])|다|네|음)|대박|최고|예쁘|예뻐|이쁘|이뻐|맛있|축하|사랑(?!니|했)|부럽|부러[워운웠]|멋있|멋지|행복(?!하고 싶)|웃겨|웃기|재밌|다행|(?<!불)합격|잘생)"
    rf"{_NOT_AFTER}"
)
_CRY_LIGHT = re.compile(r"미안|죄송|ㅈㅅ|줘|주라|주세요|한 ?번만|제발|기다려|늦을|늦어|늦겠")  # 가벼운 사과와 부탁
_WEAK_BRIGHT = re.compile(r"[!！❗‼]")
_WEAK_LOW = re.compile(r"[…‥]|\.{3}")
# 단서가 아닌 부호: "!play" 같은 봇 명령의 느낌표, "3...2...1" 처럼 숫자 사이의 점
_NOT_CUE = re.compile(r"^\s*!(?=[A-Za-z])|(?<=\d)\s*[.…‥]+\s*(?=\d)")


class MoodMemory:
    """사람이 채널에 마지막으로 남긴 뚜렷한 분위기를 잠깐 기억한다."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._last: dict[tuple[int, int], tuple[str, float]] = {}  # (채널, 사람) -> (분위기, 시각)

    def judge(self, raw: str, key: tuple[int, int]) -> tuple[str, str]:
        """(분위기, 앞말을 뗀 원문). raw 는 clean_text 를 거치기 전의 글, key 는 (채널, 사람)."""
        prefix = _PREFIX.match(raw)
        if prefix:
            mood = _NAMES[prefix[1].replace(" ", "")]
            if mood == "normal":
                self._last.pop(key, None)
            else:
                self._last[key] = (mood, self._clock())
            return mood, raw[prefix.end():]

        text = _NOT_CUE.sub(" ", strip_hidden(raw))
        if _CRY.search(text):
            return self._judge_cry(text, key), raw
        strong_bright, strong_low = bool(_BRIGHT.search(text)), bool(_LOW.search(text))
        bright = strong_bright or bool(_WEAK_BRIGHT.search(text))
        low = strong_low or bool(_WEAK_LOW.search(text))
        if bright and low:
            return "normal", raw
        if bright or low:
            mood = "bright" if bright else "low"
            if strong_bright or strong_low:
                self._last[key] = (mood, self._clock())
            return mood, raw
        return self._recall(key), raw

    def _judge_cry(self, text: str, key: tuple[int, int]) -> str:
        """ㅠㅠ 가 있는 글. 위에서부터 먼저 맞는 것을 쓰고, 느낌표는 보지 않는다."""
        laughing = bool(_BRIGHT.search(text))
        if _CRY_BAD.search(text):
            if laughing:
                return "normal"
            mood = "low"
        elif laughing:
            return "normal"
        elif _CRY_GOOD.search(text):
            mood = "bright"
        elif _CRY_LIGHT.search(text) or self._recall(key) == "bright":
            return "normal"
        else:
            mood = "low"
        self._last[key] = (mood, self._clock())
        return mood

    def _recall(self, key: tuple[int, int]) -> str:
        """60초 안에 남긴 분위기. 없으면 보통."""
        mood, at = self._last.get(key, ("normal", 0.0))
        return mood if self._clock() - at <= REMEMBER_SECONDS else "normal"
