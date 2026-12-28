"""g2pk2 가 윈도우에서 찾는 eunjeon 을 python-mecab-ko 로 연결한다 (컴파일러 불필요)."""
from mecab import MeCab


class Mecab:
    def __init__(self, dicpath=None):
        self._tagger = MeCab()

    def pos(self, phrase, *_, **__):
        return [tuple(item) for item in self._tagger.pos(phrase)]

    def morphs(self, phrase):
        return self._tagger.morphs(phrase)

    def nouns(self, phrase):
        return self._tagger.nouns(phrase)
