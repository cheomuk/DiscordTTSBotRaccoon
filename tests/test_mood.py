"""메시지의 분위기 판단: 직접 지정, 문장 단서, 바로 앞 대화."""

import pytest

from raccoon.mood import MoodMemory

KEY = (10, 2)  # (채널, 사람)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def judge(raw):
    return MoodMemory().judge(raw, KEY)[0]


@pytest.mark.parametrize(("raw", "expected"), [
    ("쾌활: 안녕", ("bright", "안녕")),
    ("보통：ㅋㅋ 안녕", ("normal", "ㅋㅋ 안녕")),
    ("  안좋음 : 안녕", ("low", "안녕")),
    ("안 좋음:안녕!", ("low", "안녕!")),
    ("쾌활:", ("bright", "")),
    ("오늘 쾌활: 함", ("normal", "오늘 쾌활: 함")),  # 맨 앞만
    ("쾌활하게 놀자", ("normal", "쾌활하게 놀자")),
])
def test_prefix_is_applied_and_removed(raw, expected):
    assert MoodMemory().judge(raw, KEY) == expected


@pytest.mark.parametrize("raw", [
    "ㅋㅋ", "아 ㅎㅎ", "좋아!", "좋아！", "이거 봐 😂", "🤣", "😆", "😄",
])
def test_bright_cues(raw):
    assert judge(raw) == "bright"


@pytest.mark.parametrize("raw", [
    "ㅠ", "안 돼 ㅜㅜ", "그게...", "그게…", "😢", "😭", "😞", "요즘 힘들어", "좀 우울", "속상하네", "슬프다", "너무 슬퍼",
])
def test_low_cues(raw):
    assert judge(raw) == "low"


@pytest.mark.parametrize("raw", [
    "안녕", "ㅋ", "ㅎ", "음..", "ㅋㅋ 근데 ㅠㅠ", "좋아! 그런데...",
    "<@!3> 안녕", "<@3> <#9> <:sad_cry:12> <t:1700000000:R> 안녕",
    "https://a.com/x!y...z ㅇㅇ", "<https://a.com/ok!>",
    "||ㅋㅋ!|| 그래", "```\nprint('ㅠㅠ!')\n``` 그래", "```ㅋㅋ!",
])
def test_neutral_or_hidden_cues(raw):
    assert judge(raw) == "normal"


def test_masked_link_label_is_still_read():
    assert judge("[대박!](https://a.com)") == "bright"


@pytest.mark.parametrize(("elapsed", "expected"), [(59, "low"), (60, "low"), (61, "normal")])
def test_previous_mood_is_inherited_for_a_minute(elapsed, expected):
    clock = Clock()
    memory = MoodMemory(clock)
    memory.judge("ㅠㅠ", KEY)
    clock.now = elapsed
    assert memory.judge("그래", KEY) == (expected, "그래")


def test_inheriting_does_not_extend_the_time():
    clock = Clock()
    memory = MoodMemory(clock)
    memory.judge("ㅋㅋ", KEY)
    clock.now = 50
    assert memory.judge("그래", KEY)[0] == "bright"
    clock.now = 70
    assert memory.judge("그래", KEY)[0] == "normal"


def test_memory_is_per_channel_and_person():
    memory = MoodMemory(Clock())
    memory.judge("ㅠㅠ", KEY)
    assert memory.judge("그래", (11, 2))[0] == "normal"
    assert memory.judge("그래", (10, 3))[0] == "normal"
    assert memory.judge("그래", KEY)[0] == "low"


@pytest.mark.parametrize(("second", "then"), [
    ("보통: 자", "normal"),  # 직접 지정한 보통은 지운다
    ("ㅋㅋ ㅠㅠ", "low"),  # 섞인 단서는 그 말만 보통
    ("쾌활: 자", "bright"),
])
def test_what_changes_the_memory(second, then):
    memory = MoodMemory(Clock())
    memory.judge("ㅠㅠ", KEY)
    memory.judge(second, KEY)
    assert memory.judge("그래", KEY)[0] == then


@pytest.mark.parametrize("raw", ["안녕!", "대박！", "❗", "그게...", "음…", "하‥"])
def test_weak_cues_apply_only_to_that_message(raw):
    memory = MoodMemory(Clock())
    assert memory.judge(raw, KEY)[0] != "normal"
    assert memory.judge("나 오늘 시험 봤어", KEY)[0] == "normal"


@pytest.mark.parametrize(("strong", "weak", "expected"), [
    ("ㅠㅠ", "좋아!", "low"), ("ㅋㅋ", "그게...", "bright"), ("ㅠㅠ", "그게...", "low"), ("ㅎㅎ", "미안!", "bright"),
])
def test_weak_cues_do_not_change_the_memory(strong, weak, expected):
    memory = MoodMemory(Clock())
    memory.judge(strong, KEY)
    memory.judge(weak, KEY)
    assert memory.judge("그래", KEY)[0] == expected


@pytest.mark.parametrize(("raw", "expected"), [
    ("ㅗㅜㅑ", "normal"), ("ㅜㅜㅑ", "normal"), ("ㅜㅜ", "low"),
    ("안 힘들어", "normal"), ("안힘들어", "normal"), ("힘들지 않아", "normal"), ("우울하진 않아", "normal"),
    ("슬프지는 않아", "normal"), ("속상하지도않아", "normal"), ("미안 힘들어", "low"), ("방안 우울해", "low"),
    ("힘든 거 없어", "normal"), ("슬픈 영화 볼래?", "normal"), ("슬펐겠다", "normal"),
    ("짜증", "low"), ("머리 아파", "low"), ("아파트 샀어", "normal"), ("미안", "low"),
    ("짜증나!", "normal"), ("미안!", "normal"),
    ("래미안 살아", "normal"), ("데미안 읽어봤어?", "normal"), ("짜증 안 나", "normal"), ("짜증나지 않아", "normal"),
    ("진짜 미안해", "low"), ("짜증나", "low"),
    ("!play 노래", "normal"), ("  !skip", "normal"), ("!대박", "bright"), ("!play 노래!", "bright"),
    ("3...2...1", "normal"), ("3… 2… 1", "normal"), ("3 은 좀...", "low"),
    ("> 나 우울해", "normal"), ("> ㅠㅠ\nㅋㅋ", "bright"), (">>> 안녕\nㅠㅠ", "normal"), ("->_< ㅠ", "low"),
    ("`ㅠㅠ` 이거 뭐야", "normal"), ("``a ` b!`` 봐", "normal"),
])
def test_refined_cues(raw, expected):
    assert judge(raw) == expected


@pytest.mark.parametrize(("raw", "expected"), [
    ("시험 망했어 ㅠㅠ", "low"), ("면접 떨어졌어ㅜㅜ", "low"), ("머리 아프다 ㅠ", "low"), ("😭 ㅠㅠ", "low"),
    ("미안 너무 속상해 ㅠㅠ", "low"), ("망했어 ㅠㅠㅋㅋ", "normal"),
    ("ㅋㅋㅠㅠ", "normal"), ("귀여워ㅋㅋ ㅠㅠ", "normal"),
    ("너무 귀여워 ㅠㅠ", "bright"), ("감동이야ㅠㅠ", "bright"), ("부러워 ㅠㅠ", "bright"), ("대박 ㅠㅠ!", "bright"),
    ("다리 부러졌어 ㅠㅠ", "low"), ("기분 안 좋아 ㅠㅠ", "low"), ("좋지 않아 ㅠ", "low"),
    ("미안 ㅠㅠ", "normal"), ("ㅈㅅㅠㅠ", "normal"), ("한 번만 봐줘 ㅠㅠ", "normal"), ("나도 사주라 ㅜㅜ", "normal"),
    ("조금 늦을 듯 ㅠㅠ", "normal"), ("제발ㅠㅠ!", "normal"),
    ("ㅠㅠ", "low"), ("가기 싫다 ㅠㅠ!", "low"),
    ("배터리 떨어졌어", "normal"), ("게임 망함", "normal"), ("아프리카 가 봤어?", "normal"),
])
def test_crying_letters_depend_on_context(raw, expected):
    assert judge(raw) == expected


@pytest.mark.parametrize(("first", "cry", "mood", "then"), [
    ("안녕", "속상해 ㅠㅠ", "low", "low"), ("안녕", "ㅠㅠ", "low", "low"), ("안녕", "귀여워 ㅠㅠ", "bright", "bright"),
    ("ㅠㅠ", "ㅋㅋ ㅠㅠ", "normal", "low"), ("ㅠㅠ", "미안 ㅠㅠ", "normal", "low"),
    ("ㅋㅋ", "ㅠㅠ", "normal", "bright"), ("ㅋㅋ", "속상해 ㅠㅠ", "low", "low"),
])
def test_crying_letters_and_the_memory(first, cry, mood, then):
    memory = MoodMemory(Clock())
    memory.judge(first, KEY)
    assert memory.judge(cry, KEY)[0] == mood
    assert memory.judge("그래", KEY)[0] == then


@pytest.mark.parametrize(("raw", "expected"), [
    ("너무 귀여워 😭", "bright"), ("미안 😢", "normal"), ("😭😭", "low"), ("😞 귀여워", "low"),
    ("좋다 ㅠㅠ", "bright"), ("좋네 ㅠㅠ", "bright"), ("좋음 ㅠㅠ", "bright"),
    ("좋아했는데 ㅠㅠ", "low"), ("좋아하던 가게 ㅠㅠ", "low"), ("좋아졌으면 ㅠㅠ", "low"), ("좋았는데 ㅠㅠ", "low"),
    ("사랑니 뽑았어 ㅠㅠ", "low"), ("사랑했는데 ㅠㅠ", "low"), ("행복하고 싶다 ㅠㅠ", "low"), ("사랑해 ㅠㅠ", "bright"),
    ("웃겨 ㅠㅠ", "bright"), ("웃기다 ㅠㅠ", "bright"), ("재밌었어 ㅠㅠ", "bright"), ("다행이다 ㅠㅠ", "bright"),
    ("합격했어 ㅠㅠ", "bright"), ("잘생겼어 ㅠㅠ", "bright"),
    ("안 좋다 ㅠㅠ", "low"), ("안 웃겨 ㅠㅠ", "low"), ("좋지 않아 ㅠㅠ", "low"), ("불합격 ㅠㅠ", "low"),
])
def test_crying_emoji_and_good_words(raw, expected):
    assert judge(raw) == expected


def test_crying_emoji_follows_a_recent_bright_mood():
    memory = MoodMemory(Clock())
    memory.judge("ㅋㅋ", KEY)
    assert memory.judge("😭", KEY)[0] == "normal"
