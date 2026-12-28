import pytest

from raccoon.text import clean_text, drop_laughs, join_digits


@pytest.mark.parametrize(("raw", "expected"), [
    ("안녕 https://example.com/a?b=1 봐", "안녕 링크 봐"),
    ("https://example.com에서 봤어", "링크 에서 봤어"),
    ("[여기](https://example.com) 확인", "여기 확인"),
    ("좋아 <:happy_cat:123> <a:dance:456>", "좋아 happy cat dance"),
    ("범인은 ||철수|| 야", "범인은 야"),
    ("코드 ```py\nprint(1)\n``` 끝", "코드 끝"),
    ("닫지 않은 ```코드", "닫지 않은"),
    ("**굵게** `인라인`", "굵게 인라인"),
    ("ㅋㅋㅋㅋㅋㅋㅋ 대박ㅎㅎㅎㅎ", "크크크 대박 흐흐흐"),
    ("ㅇㅇ", "응응"),
    ("ㄱㄱㄱ", "고고"),
    ("ㅠㅠ 졌어ㅋㅋ", "흑흑 졌어 크크"),
    ("ㅎㄷㄷ", "후덜덜"),
    ("뭐해ㅐㅐ", "뭐해"),
    ("1000000원", "1000000원"),
    ("3~5시에 ~~취소~~ 봐~", "3~5시에 취소 봐~"),
    ("첫 줄\n둘째 줄", "첫 줄 둘째 줄"),
])
def test_clean(raw, expected):
    assert clean_text(raw) == expected


def test_mentions_use_display_names():
    names = {1: "홍_길동", 2: "운영진", 3: "잡담"}
    assert clean_text("<@1> <@!1> <@&2> <#3> <@99>", names) == "홍_길동 홍_길동 운영진 잡담"


def test_max_length():
    assert len(clean_text("가나다라" * 100)) == 200
    assert clean_text("가나다라마", max_length=3) == "가나다"


@pytest.mark.parametrize("raw", ["", "   ", "!!! ???", "😀😀", "||비밀||", "```x```", "<@99>", "ㅁㄴㅇㄹ"])
def test_nothing_to_read(raw):
    assert clean_text(raw) == ""


@pytest.mark.parametrize(("raw", "expected"), [
    ("15,000원", "15000원"),
    ("1,234,567", "1234567"),
    ("15,000, 그리고", "15000, 그리고"),
    ("1,234.5", "1234.5"),
    ("1,2,3", "1,2,3"),
    ("3, 4", "3, 4"),
    ("1234,567", "1234,567"),
    ("1,0000", "1,0000"),
])
def test_join_digits(raw, expected):
    assert join_digits(raw) == expected


@pytest.mark.parametrize(("raw", "expected"), [
    ("망했어 ㅠㅠ 어떡해", "망했어, 어떡해"), ("진짜ㅋㅋㅋ웃겨", "진짜, 웃겨"), ("망했어 ㅠㅠ ㅋㅋ 어떡해", "망했어, 어떡해"),
    ("ㅋㅋㅋ 뭐야", "뭐야"), ("뭐야 ㅎㅎ", "뭐야"), ("좋아ㅋㅋ!", "좋아!"), ("그래. ㅠㅠ 가자", "그래. 가자"),
    ("**망함** ㅠㅠ 어떡해", "망함 어떡해"),
    ("ㅇㅋ ㅊㅋ ㅎㅇ ㅎㄷㄷ ㅈㅅ", "오케이 축하 하이 후덜덜 죄송"), ("ㅇㅋㅋㅋ", "오케이크크"),
    ("`ㅋㅋ` 봐", "ㅋㅋ 봐"), ("[ㅋㅋ 영상](https://a.com) 봐", "ㅋㅋ 영상 봐"),
])
def test_drop_laughs(raw, expected):
    result = drop_laughs(raw)
    if "`" in raw or "](" in raw:
        assert result == raw  # 코드와 링크 안은 건드리지 않는다
    elif "ㅇㅋ" in raw:
        assert result == raw  # 줄임말은 남긴다
    else:
        assert clean_text(result) == expected


def test_drop_laughs_keeps_code_blocks():
    raw = "```\nㅋㅋ\n``` https://a.com/x"
    assert drop_laughs(raw) == raw


@pytest.mark.parametrize(("raw", "expected"), [
    ("안녕ㅋㅋ\n# 제목", "안녕\n# 제목"), ("뭐야\nㅠㅠ\n가자", "뭐야\n가자"), ("ㅇㅋ ㅋㅋ 고마워", "ㅇㅋ 고마워"),
])
def test_drop_laughs_keeps_lines_and_jamo_words(raw, expected):
    assert drop_laughs(raw) == expected
