"""채팅 글을 읽기 좋게 정리한다."""

import re
from collections.abc import Mapping

MAX_LENGTH = 200

_CODE_BLOCK = re.compile(r"```.*?(```|$)", re.DOTALL)
_SPOILER = re.compile(r"\|\|.*?\|\|", re.DOTALL)
_MASKED_LINK = re.compile(r"\[([^\]]*)\]\(\s*<?https?://[^\s)]+>?\s*\)")
_URL = re.compile(r"<?https?://[!-;=?-~]+>?")  # 주소 뒤에 붙은 한글은 남긴다
_CUSTOM_EMOJI = re.compile(r"<a?:(\w+):\d+>")
_MENTION = re.compile(r"<(?:@[!&]?|#)(\d+)>")
_INLINE_CODE = re.compile(r"(`{1,2})(?!`).+?\1", re.DOTALL)
_QUOTE = re.compile(r"^\s*(?:>>>\s[\s\S]*|>\s.*)", re.MULTILINE)  # ">>>" 는 글 끝까지 인용
_OTHER_TAG = re.compile(r"<(?:t:-?\d+(?::\w)?|/[^:>]+:\d+|id:\w+)>")  # 시각, 명령 멘션 등
_LINE_PREFIX = re.compile(r"^\s*(?:>{1,3}|#{1,3}|-#)\s+", re.MULTILINE)
_MARKDOWN = re.compile(r"(?:[*`|_]|~~)+")  # "3~5시" 의 물결표는 남긴다
_REPEAT = re.compile(r"([^\d\s])\1{3,}")
_JAMO = re.compile(r"[ㄱ-ㅎㅏ-ㅣ]+")
# 세 자리마다 쉼표를 찍은 숫자. "1,2,3" 이나 "3, 4" 는 해당하지 않는다
_GROUPED_NUMBER = re.compile(r"(?<!\d)(?<!\d,)\d{1,3}(?:,\d{3})+(?!\d|,\d)")

# 엔진은 홀로 쓰인 자모를 엉뚱한 소리로 읽으므로 읽을 수 있는 말로 바꾼다
_JAMO_WORDS = {
    "ㅇㅇ": "응응", "ㄴㄴ": "노노", "ㄱㄱ": "고고", "ㅇㅋ": "오케이", "ㅇㅈ": "인정", "ㄹㅇ": "리얼",
    "ㄱㅅ": "감사", "ㅈㅅ": "죄송", "ㅊㅋ": "축하", "ㅅㄱ": "수고", "ㅎㅇ": "하이", "ㅂㅂ": "바이바이",
    "ㄷㄷ": "덜덜", "ㅁㄹ": "몰라", "ㄲㅂ": "까비", "ㄱㄷ": "기다려", "ㅇㄷ": "어디", "ㅎㄷㄷ": "후덜덜",
}
_JAMO_SOUNDS = {"ㅋ": "크", "ㅎ": "흐", "ㅠ": "흑", "ㅜ": "흑"}

# 코드와 링크(keep)는 그대로 두고, ㅋㅎㅠㅜ 로만 된 자모 덩어리(이어진 것까지)를 찾는다
_LAUGHS = re.compile(
    rf"(?P<keep>(?s:{_CODE_BLOCK.pattern}|``.+?``|`[^`]+`)"
    rf"|{_MASKED_LINK.pattern}|{_URL.pattern})"
    r"|\s*(?:(?<![ㄱ-ㅎㅏ-ㅣ])[ㅋㅎㅠㅜ]+(?![ㄱ-ㅎㅏ-ㅣ])\s*)+"
)


def _read_jamo(match: re.Match[str]) -> str:
    """아는 줄임말과 웃음·울음만 읽고 나머지 자모는 뺀다."""
    jamo = match[0]
    # "ㅇㅇㅇ" 처럼 늘여 쓴 말도 두 글자로 줄여 찾는다
    word = _JAMO_WORDS.get(jamo) or (_JAMO_WORDS.get(jamo[0] * 2) if len(set(jamo)) == 1 and len(jamo) > 1 else None)
    return f" {word or ''.join(_JAMO_SOUNDS.get(char, '') for char in jamo)} "


def _drop_laugh(match: re.Match[str]) -> str:
    if match["keep"]:
        return match[0]
    before, after = match.string[:match.start()][-1:], match.string[match.end():][:1]
    if "\n" in match[0]:
        return "\n"  # 줄 첫머리의 마크다운을 알아볼 수 있게 남긴다
    if before.isalnum() and after.isalnum() and not _JAMO.match(before):
        return ", "  # 말 사이에서는 잠깐 쉰다
    return "" if after and after in ".,!?~…" else " "


def drop_laughs(raw: str) -> str:
    """웃음·울음 글자를 말투로만 나타낼 때, 읽지 않도록 원문에서 뺀다."""
    return _LAUGHS.sub(_drop_laugh, raw)


def join_digits(text: str) -> str:
    """GPT-SoVITS 는 숫자 안의 쉼표를 끊어 읽으므로 붙여서 보낸다."""
    return _GROUPED_NUMBER.sub(lambda match: match[0].replace(",", ""), text)


def _drop_blocks(raw: str) -> str:
    """코드 블록과 스포일러를 빼고, 이름 붙인 링크는 이름만 남긴다."""
    text = _CODE_BLOCK.sub(" ", raw)
    text = _SPOILER.sub(" ", text)
    return _MASKED_LINK.sub(r"\1", text)


def strip_hidden(raw: str) -> str:
    """분위기 단서를 찾지 않는 부분(코드, 스포일러, 인용문, 링크, 디스코드 태그)을 뺀다."""
    text = _drop_blocks(raw)
    for pattern in (_INLINE_CODE, _QUOTE, _URL, _CUSTOM_EMOJI, _MENTION, _OTHER_TAG):
        text = pattern.sub(" ", text)
    return text


def clean_text(raw: str, names: Mapping[int, str] | None = None, max_length: int = MAX_LENGTH) -> str:
    """읽을 글자가 없으면 빈 문자열을 돌려준다. names 는 멘션 ID 와 표시 이름의 대응표."""
    names = names or {}
    text = _drop_blocks(raw)
    text = _URL.sub(" 링크 ", text)
    text = _CUSTOM_EMOJI.sub(r" \1 ", text)
    text = _LINE_PREFIX.sub("", text)
    text = _MARKDOWN.sub(" ", text)  # 멘션 이름의 밑줄이 지워지지 않도록 치환 전에 처리
    text = _MENTION.sub(lambda match: f" {names.get(int(match[1]), '')} ", text)
    text = _OTHER_TAG.sub(" ", text)
    text = _REPEAT.sub(r"\1\1\1", text)
    text = _JAMO.sub(_read_jamo, text)
    text = " ".join(text.split())[:max_length].rstrip()
    return text if any(char.isalnum() for char in text) else ""
