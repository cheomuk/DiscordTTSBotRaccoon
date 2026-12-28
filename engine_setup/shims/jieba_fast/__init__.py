"""jieba_fast 는 윈도우 휠이 없어 같은 API 의 jieba 로 연결한다 (중국어용)."""
import sys

import jieba
import jieba.posseg
from jieba import *  # noqa: F401,F403
from jieba import setLogLevel  # noqa: F401

sys.modules[__name__ + ".posseg"] = jieba.posseg
posseg = jieba.posseg
