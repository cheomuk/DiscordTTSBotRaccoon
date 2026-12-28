"""VoxCPM2 음성 합성 서버. 이 PC 에서만 접속할 수 있다(127.0.0.1:9881).

사용: engine/voxcpm/.venv/Scripts/python tools/voxcpm_server.py [--steps 8]
"""
import argparse
import asyncio
import ctypes
import datetime
import json
import logging
import math
import os
import re
import sys
import tempfile
import threading
import unicodedata
import wave
from array import array
from collections import OrderedDict, deque
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass
from operator import mul
from pathlib import Path

from aiohttp import web

from engine_env import ROOT, VOICES

HOST, PORT = "127.0.0.1", 9881
MODEL_DIR = ROOT / "engine" / "voxcpm" / "model"
SAMPLE_RATE = 48000
SECONDS_PER_STEP = 7680 / SAMPLE_RATE  # 생성 한 단계의 소리 길이
CACHE_SIZE = 32  # 분위기 3개 × 목소리 여러 개. 항목 하나는 15초 녹음이라도 CPU 메모리 1MB 가 안 된다
SHORT_LENGTH = 5  # 글자·숫자가 이 이하인 짧은 말은 녹음의 대사까지 함께 준다

MAX_TEXT_LENGTH = 500  # 봇은 200자로 자른다

# 분위기가 있는 요청: 고정 씨앗값과 쉼 제한을 쓴다. 값은 분위기별 쉼 길이 배율.
MOODS = {"bright": 0.8, "normal": 1.0, "low": 1.4}
MOOD_SEED = 8

# 쉼 제한. 길이는 10ms 프레임 수다.
FRAME_BYTES = SAMPLE_RATE // 100 * 2
SECONDS_PER_LETTER = 0.18  # 시험 음성에서 쉼을 뺀 말 빠르기의 중앙값
END_PAUSE, ASK_PAUSE, MID_PAUSE = 43, 47, 26  # 문장 끝, 물음, 문장 중간
QUIET_RATIO = 10 ** (-30 / 20)  # 지금까지의 최대 세기 대비. 이보다 작으면 조용하다
QUIET_FLOOR = 100  # 첫 소리 전의 잡음을 말로 보지 않는 최소 세기(s16 RMS)
BREATH_RATIO = 10 ** (-15 / 20)  # 쉼 사이의 짧은 소리가 이보다 작으면 숨소리로 본다
BREATH_FRAMES = 25
PEAK_FRAMES = 3  # 이만큼 이어진 소리만 최대 세기로 친다. 딱 소리 하나에 작은 말이 지워지지 않게 한다
PAUSE_FRAMES = 12  # 이보다 짧은 끊김(ㅋ, ㅌ 따위의 막힘)은 쉼으로 치지 않는다
TAIL_FRAMES = 10  # 말이 다시 시작되기 전에 남기는 길이. 작게 시작하는 첫소리를 지킨다
DECAY_FRAMES = 5  # 소리 바로 뒤에 반드시 남기는 여운

# 전화번호: 0 으로 시작해 합쳐 9~11자리이거나, 실제 쓰는 앞자리의 대표번호.
# 대표번호 뒤에 단위가 오면 범위로 본다. 띄어 쓴 단위는 "만나서" 같은 말과 갈리게 뒤에 한글이 없을 때만 본다.
_AREA_NUMBER = r"(?=(?:[- ]?\d){9})0[1-9]\d{0,2}(?:[- ]\d{3,4}){2}"
_HYPHEN_NUMBER = r"(?=(?:-?\d){9})0[1-9]\d{0,2}(?:-\d{3,4}){2}"
_UNIT = r"(?:년|원|명|개|점|살|만|억|달러|퍼센트|%|km|kg|m)"
_SERVICE_NUMBER = (
    r"(?:1522|1533|1544|1566|1577|1588|1599|1600|1644|1661|1666|1670|1688|1800|1811|1833|1855|1877|1899)-\d{4}"
    rf"(?!{_UNIT}|\s+{_UNIT}(?![가-힣]))"
)
_NUMBER = rf"(?:{_AREA_NUMBER}|{_SERVICE_NUMBER})"
# 띄어 쓴 번호 앞에 다른 숫자 묶음이 있으면 계좌번호 따위로 본다. 띄어 쓴 번호 여러 개는 한 번에 잡는다.
_PHONES = re.compile(
    rf"(?<![\d.,:-])(?:{_HYPHEN_NUMBER}|{_SERVICE_NUMBER}|(?<!\d ){_AREA_NUMBER})"
    rf"(?: {_NUMBER})*(?![\d-]|[.,:]\d)"
)
# 뒤의 "일" 은 함께 읽되 "일정", "일요일" 의 것은 남긴다
_DATE = re.compile(r"(?<![\d-])(\d{4})-(\d{2})-(\d{2})(?!\d|-\d)(?:일(?!정|요일))?")
# 세 자리마다 쉼표를 찍은 수와 바로 붙은 "원". 소수와 외화는 그대로 둔다.
_COMMA_NUMBER = re.compile(
    r"(?<![\d.,$₩￦€£¥])(?<![$₩￦€£¥] )([1-9]\d{0,2}(?:,\d{3}){1,4})(?!\d|[.,]\d)( ?원)?"
)
_DIGITS = "공일이삼사오육칠팔구"

log = logging.getLogger("voxcpm")

@dataclass(frozen=True)
class SynthRequest:
    text: str
    ref_audio: Path
    ref_text: str | None = None
    mood: str | None = None


Synthesize = Callable[[SynthRequest], Generator[bytes, None, None]]


def clean_text(text: str) -> str:
    """괄호와 꺾쇠를 공백으로 바꾼다. 읽을 글자가 없으면 빈 문자열.

    모델은 문장 앞의 괄호를 말투 지시로, `</s>` 같은 표기를 특수 토큰으로 받아들인다.
    """
    text = "".join(" " if char in "<>" or unicodedata.category(char) in ("Ps", "Pe") else char for char in text)
    text = " ".join(text.split())
    return text if any(char.isalnum() for char in text) else ""


def _sino(number: int) -> str:
    """9999 까지의 수를 한자어로 읽는다."""
    words = ""
    for unit, name in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
        digit = number // unit % 10
        if digit:
            words += ("" if digit == 1 and name else _DIGITS[digit]) + name
    return words


def _read_comma_number(match: re.Match[str]) -> str:
    number, words = int(match[1].replace(",", "")), ""
    for unit, name in ((10**12, "조"), (10**8, "억"), (10**4, "만"), (1, "")):
        part = number // unit % 10000
        if part:
            # 맨 앞의 만은 "일만" 이라 하지 않는다
            words += ("" if part == 1 and name == "만" and not words else _sino(part)) + name
    return f"{words} 원" if match[2] else words


def _read_date(match: re.Match[str]) -> str:
    year, month, day = map(int, match.groups())
    try:
        datetime.date(year, month, day)
    except ValueError:
        return match[0]
    month_word = {6: "유", 10: "시"}.get(month) or _sino(month)
    return f"{_sino(year)}년 {month_word}월 {_sino(day)}일"


def _read_phones(match: re.Match[str]) -> str:
    return re.sub(_NUMBER, _read_phone, match[0])


def _read_phone(match: re.Match[str]) -> str:
    """묶음마다 한 자리씩 읽고 쉼표로 잇는다. 11자리를 넘으면 그대로 둔다."""
    groups = re.split("[- ]", match[0])
    if sum(map(len, groups)) > 11:
        return match[0]
    return ", ".join("".join(_DIGITS[int(digit)] for digit in group) for group in groups)


def read_numbers(text: str) -> str:
    """모델이 잘못 읽는 날짜, 전화번호, 쉼표 숫자를 말로 풀어 쓴다."""
    return _COMMA_NUMBER.sub(_read_comma_number, _PHONES.sub(_read_phones, _DATE.sub(_read_date, text)))


def count_letters(text: str) -> int:
    """문장부호와 공백을 뺀 글자·숫자 개수."""
    return sum(char.isalnum() for char in text)


MAX_EXTRA_PAUSES = 8  # 부호만 가득한 글에서 상한이 끝없이 늘지 않게 한다


def max_steps(text: str, mood: str | None = None) -> int:
    """길이 상한(1.5초 + 글자당 0.35초)을 생성 단계 수로 바꾼다. 숫자는 읽으면 길어져 두 번 센다.

    mood 가 있으면 대사를 이어 말하며 부호마다 길게 쉬므로 글 중간의 쉼 하나에 1초를 더한다.
    """
    length = count_letters(text) + sum(char.isdigit() for char in text)
    pauses = min(len(_pause_marks(text)), MAX_EXTRA_PAUSES) if mood else 0
    return math.ceil((1.5 + 0.35 * length + pauses) / SECONDS_PER_STEP)


def with_mood_seed(torch, chunks: Generator[bytes, None, None]) -> Generator[bytes, None, None]:
    """고정 씨앗값으로 생성한다. 끝나거나 중간에 닫히면 CPU 와 CUDA 의 난수 상태를 되돌린다."""
    with torch.random.fork_rng():
        torch.manual_seed(MOOD_SEED)
        yield from chunks


_DECIMAL_POINT = re.compile(r"(?<=\d)[.,](?=\d)")  # "3.5" 의 점에서는 쉬지 않는다


def _pause_marks(text: str) -> list[tuple[int, int]]:
    """(앞에 있는 글자 수, 쉼 길이) 목록. 글 끝의 부호는 뺀다."""
    marks: dict[int, int] = {}
    letters = 0
    for char in _DECIMAL_POINT.sub("", text):
        if char.isalnum():
            letters += 1
            continue
        pause = ASK_PAUSE if char == "?" else END_PAUSE if char in ".!…~" else MID_PAUSE if char == "," else 0
        if pause and letters:
            marks[letters] = max(pause, marks.get(letters, 0))
    marks.pop(letters, None)
    return list(marks.items())


class PauseLimiter:
    """48kHz s16le 모노 조각을 받아 긴 쉼의 가운데를 버린다. 줄이기만 하고 늘리지 않는다.

    쉼의 앞부분은 바로 내보내고, 넘치면 마지막 TAIL_FRAMES 만 붙잡아 두었다가 말이 다시 시작될 때 잇는다.
    """

    def __init__(self, text: str, mood: str):
        self._scale = MOODS[mood]
        self._marks = _pause_marks(text)
        self._next_mark = 0  # 지나간 부호로는 되돌아가지 않는다
        self._pending = bytearray()  # 한 프레임이 안 되는 나머지
        self._tail: deque[bytes] = deque()
        self._dropped: bytes | None = None  # 버린 첫 프레임. 꼬리와 겹쳐 잇는다
        self._peak = 0.0
        self._levels: deque[float] = deque(maxlen=PEAK_FRAMES)
        self._speech = 0  # 쉼을 뺀 말소리 길이
        self._quiet = 0  # 지금 쉼의 조용한 길이. 숨소리가 끼어도 이어서 센다
        self._since_sound = self._burst = self._head = 0
        self._matched: int | None = None  # 지금 쉼에 짝지은 부호

    def feed(self, chunk: bytes) -> bytes:
        self._pending += chunk
        out = bytearray()
        end = len(self._pending) - len(self._pending) % FRAME_BYTES
        for start in range(0, end, FRAME_BYTES):
            self._frame(bytes(self._pending[start : start + FRAME_BYTES]), out)
        del self._pending[:end]
        return bytes(out)

    def flush(self) -> bytes:
        out = bytearray()
        self._release(out)
        out += self._pending
        self._pending.clear()
        return bytes(out)

    def _frame(self, frame: bytes, out: bytearray) -> None:
        samples = array("h", frame)  # 윈도우와 x86 은 리틀 엔디언이다
        level = math.sqrt(sum(map(mul, samples, samples)) / len(samples))
        self._levels.append(level)
        if len(self._levels) == PEAK_FRAMES:
            self._peak = max(self._peak, min(self._levels))
        if level >= max(QUIET_FLOOR, self._peak * QUIET_RATIO):
            self._sound(level)
        elif self._peak >= QUIET_FLOOR:
            self._silence(frame, out)
            return
        self._release(out)
        out += frame

    def _sound(self, level: float) -> None:
        self._since_sound = 0
        self._burst += 1
        if self._quiet < PAUSE_FRAMES:
            self._speech += self._quiet + 1
        elif self._burst >= BREATH_FRAMES or level >= self._peak * BREATH_RATIO:
            self._speech += self._burst
        else:
            return  # 숨소리일 수 있다. 내보내되 쉼은 이어서 센다
        self._quiet = 0

    def _silence(self, frame: bytes, out: bytearray) -> None:
        self._burst = 0
        self._quiet += 1
        self._since_sound += 1
        if self._quiet == 1:
            self._head = round(self._choose_pause() * self._scale) - TAIL_FRAMES
        if self._quiet == PAUSE_FRAMES and self._matched is not None:
            self._next_mark = self._matched + 1
        if self._quiet <= self._head or self._since_sound <= DECAY_FRAMES:
            out += frame
            return
        self._tail.append(frame)
        if len(self._tail) > TAIL_FRAMES:
            removed = self._tail.popleft()
            self._dropped = self._dropped or removed

    def _choose_pause(self) -> int:
        """말한 시간으로 글의 어디쯤인지 어림해 가까운 부호의 길이를 고른다. 없으면 덜 자르는 문장 끝 기준."""
        position = self._speech / 100 / SECONDS_PER_LETTER
        nearest = min(
            range(self._next_mark, len(self._marks)),
            key=lambda index: abs(self._marks[index][0] - position),
            default=None,
        )
        if nearest is None or abs(self._marks[nearest][0] - position) > max(3, position * 0.25):
            self._matched = None
            return END_PAUSE
        self._matched = nearest
        return self._marks[nearest][1]

    def _release(self, out: bytearray) -> None:
        """붙잡아 둔 꼬리를 내보낸다. 중간을 버렸으면 10ms 동안 겹쳐 부드럽게 잇는다."""
        if self._dropped is not None:
            before, after = array("h", self._dropped), array("h", self._tail[0])
            count = len(after)
            self._tail[0] = array(
                "h", (round(a + (b - a) * i / (count - 1)) for i, (a, b) in enumerate(zip(before, after)))
            ).tobytes()
            self._dropped = None
        out += b"".join(self._tail)
        self._tail.clear()


def cached_prompts(build: Callable[..., dict]) -> Callable[[Path, str | None], dict]:
    """참조 녹음을 읽어 둔 결과를 방식(음색만, 대사 함께)별로 몇 개까지 기억한다."""
    cache: OrderedDict[tuple, dict] = OrderedDict()

    def get(ref_audio: Path, ref_text: str | None) -> dict:
        stat = ref_audio.stat()
        key = (ref_audio, stat.st_mtime_ns, stat.st_size, ref_text)
        if key not in cache:
            path = str(ref_audio)
            extra = {} if ref_text is None else {"prompt_text": ref_text, "prompt_wav_path": path}
            cache[key] = build(reference_wav_path=path, **extra)
            if len(cache) > CACHE_SIZE:
                cache.popitem(last=False)
        cache.move_to_end(key)
        return cache[key]

    return get


def resolve_ref_audio(value: str, voices_dir: Path) -> Path:
    """voices 폴더 안에 실제로 있는 파일만 허용한다."""
    outside = "참조 녹음은 voices 폴더 안의 파일만 쓸 수 있습니다."
    if not Path(value).is_absolute():
        raise ValueError("참조 녹음은 절대 경로여야 합니다.")
    # 네트워크 경로(UNC)는 resolve() 만으로도 그 호스트에 접속하므로 문자열로 먼저 거른다
    normalized = Path(os.path.normpath(value))
    if not any(normalized.is_relative_to(root) for root in (os.path.normpath(voices_dir), voices_dir.resolve())):
        raise ValueError(outside)
    try:
        path = Path(value).resolve()
        inside = path.is_relative_to(voices_dir.resolve())
        exists = inside and path.is_file()
    except (OSError, ValueError):
        raise ValueError("참조 녹음 경로가 올바르지 않습니다.") from None
    if not inside:
        raise ValueError(outside)
    if not exists:
        raise ValueError("참조 녹음 파일이 없습니다.")
    return path


def load_model(model_dir: Path, steps: int) -> Synthesize:
    """모델을 올리고 합성 함수를 돌려준다. 작업 스레드에서 부른다."""
    os.environ.setdefault("TQDM_DISABLE", "1")  # 요청마다 진행 막대가 찍히지 않게 한다

    import numpy as np
    import torch
    from voxcpm import VoxCPM
    from voxcpm.modules.minicpm4 import model as minicpm

    def forward_step(self, hidden_states, position_emb, position_id, kv_cache):
        """KV 캐시 중 채워진 앞부분만 계산한다 (OpenBMB/VoxCPM 이슈 #468 의 제안)."""
        batch = hidden_states.size(0)
        query = self.q_proj(hidden_states).view(batch, 1, self.num_heads, self.head_dim).transpose(1, 2)
        key = self.k_proj(hidden_states).view(batch, 1, self.num_key_value_heads, self.head_dim).transpose(1, 2)
        value = self.v_proj(hidden_states).view(batch, 1, self.num_key_value_heads, self.head_dim).transpose(1, 2)
        if position_emb is not None:
            query, key = minicpm.apply_rotary_pos_emb(query, key, *position_emb)
        key_cache, value_cache = kv_cache
        key_cache[:, :, position_id, :] = key
        value_cache[:, :, position_id, :] = value
        filled = int(position_id) + 1
        output = torch.nn.functional.scaled_dot_product_attention(
            query.contiguous(), key_cache[:, :, :filled], value_cache[:, :, :filled], enable_gqa=True
        )
        return self.o_proj(output.transpose(1, 2).contiguous().reshape(batch, self.num_heads * self.head_dim))

    minicpm.MiniCPMAttention.forward_step = forward_step

    model = VoxCPM.from_pretrained(
        str(model_dir), load_denoiser=False, optimize=False, local_files_only=True
    ).tts_model
    if model.sample_rate != SAMPLE_RATE:
        raise RuntimeError(f"모델의 표본 속도가 {SAMPLE_RATE}Hz 가 아닙니다: {model.sample_rate}")

    def generate(text: str, prompt_cache: dict | None, max_len: int) -> Generator[bytes, None, None]:
        chunks = model.generate_with_prompt_cache_streaming(
            target_text=text,
            prompt_cache=prompt_cache,
            max_len=max_len,
            cfg_value=2.0,
            inference_timesteps=steps,
        )
        try:
            for wav, _, _ in chunks:
                yield (np.clip(wav.squeeze(0).numpy(), -1, 1) * 32767).astype("<i2").tobytes()
        finally:
            chunks.close()  # 닫아야 음성 복원기가 원래 상태로 돌아간다

    prompts = cached_prompts(model.build_prompt_cache)

    def synthesize(request: SynthRequest) -> Generator[bytes, None, None]:
        prompt_cache = prompts(request.ref_audio, request.ref_text)
        chunks = generate(request.text, prompt_cache, max_steps(request.text, request.mood))
        # 씨앗값은 녹음 읽기를 마친 뒤에 넣어야 기억해 둔 때와 결과가 같다
        yield from with_mood_seed(torch, chunks) if request.mood else chunks

    # 참조 녹음을 읽는 경로는 처음 한 번이 오래 걸리므로(실측 18초) 임시 녹음으로 두 방식을 미리 돌려 둔다
    with tempfile.TemporaryDirectory() as folder:
        silence = Path(folder) / "warmup.wav"
        with wave.open(str(silence), "wb") as wav:
            wav.setparams((1, 2, 44100, 0, "NONE", ""))
            wav.writeframes(bytes(44100 * 2 * 3))
        for ref_text in (None, "준비용 대사입니다."):
            for _ in synthesize(SynthRequest("준비 운동 중입니다.", silence, ref_text)):
                pass
    return synthesize


def _error(status: int, message: str) -> web.Response:
    return web.json_response(
        {"error": message}, status=status, dumps=lambda data: json.dumps(data, ensure_ascii=False)
    )


def _disconnected(request: web.Request) -> bool:
    return request.transport is None or request.transport.is_closing()


def make_app(synthesize: Synthesize, worker: ThreadPoolExecutor, voices_dir: Path = VOICES) -> web.Application:
    """worker 는 스레드가 하나여야 한다. 합성이 한 번에 하나씩, 같은 스레드에서 돈다."""

    def produce(job: SynthRequest, emit: Callable, cancelled: threading.Event) -> None:
        """생성기를 만들고, 돌리고, 닫는 일을 모두 작업 스레드에서 한다."""
        try:
            if cancelled.is_set():
                return
            limiter = PauseLimiter(job.text, job.mood) if job.mood else None
            chunks = synthesize(job)
            try:
                for chunk in chunks:
                    if cancelled.is_set():
                        return
                    if limiter:
                        chunk = limiter.feed(chunk)
                    if chunk:
                        emit(chunk)
            finally:
                chunks.close()
            if limiter and (rest := limiter.flush()):
                emit(rest)
            emit(None)
        except Exception:
            log.exception("합성에 실패했습니다")
            # 예외 객체를 넘기면 traceback 이 안쪽 생성기를 붙잡아 다른 스레드에서 닫힌다
            emit(False)

    async def health(request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def tts(request: web.Request) -> web.StreamResponse:
        # 브라우저로 연 다른 사이트가 이 서버를 부르지 못하게 한다
        host = request.headers.get("Host", "").rsplit(":", 1)[0]
        if "Origin" in request.headers or host not in (HOST, "localhost"):
            return _error(403, "이 PC 의 프로그램만 요청할 수 있습니다.")
        if request.content_type != "application/json":
            return _error(400, "Content-Type 은 application/json 이어야 합니다.")
        try:
            body = await request.json()
        except ValueError:
            return _error(400, "요청 본문이 올바른 JSON 이 아닙니다.")
        if not isinstance(body, dict) or not all(isinstance(body.get(k), str) for k in ("text", "ref_audio")):
            return _error(400, "text 와 ref_audio 를 문자열로 보내야 합니다.")
        if not isinstance(body.get("ref_text", ""), str):
            return _error(400, "ref_text 는 문자열이어야 합니다.")
        mood = body.get("mood")
        if "mood" in body and not (isinstance(mood, str) and mood in MOODS):
            return _error(400, f"mood 는 {', '.join(MOODS)} 중 하나여야 합니다.")
        if max(len(body["text"]), len(body.get("ref_text", ""))) > MAX_TEXT_LENGTH:
            return _error(400, f"text 와 ref_text 는 {MAX_TEXT_LENGTH}자까지 보낼 수 있습니다.")
        text = read_numbers(clean_text(body["text"]))
        if not text:
            return _error(400, "읽을 글자가 없습니다.")
        try:
            ref_audio = resolve_ref_audio(body["ref_audio"], voices_dir)
        except ValueError as error:
            return _error(400, str(error))

        # 대사의 괄호도 말투 지시가 되지 않게 지운다
        ref_text = clean_text(body.get("ref_text", "")) if mood or count_letters(text) <= SHORT_LENGTH else ""
        if mood and not ref_text:
            return _error(400, "mood 를 쓰려면 ref_text 에 참조 녹음의 대사를 보내야 합니다.")

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        cancelled = threading.Event()

        def emit(item: bytes | bool | None) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, item)

        async def next_item() -> bytes | bool | None:
            # 차례를 기다리거나 계산하는 동안에도 끊김을 알아챈다
            while True:
                if _disconnected(request):
                    raise ConnectionResetError("클라이언트 연결이 끊겼습니다.")
                try:
                    return await asyncio.wait_for(queue.get(), 0.1)
                except TimeoutError:
                    pass

        response = web.StreamResponse(headers={"X-Sample-Rate": str(SAMPLE_RATE)})
        response.content_type = "application/octet-stream"
        try:
            worker.submit(produce, SynthRequest(text, ref_audio, ref_text or None, mood), emit, cancelled)
            item = await next_item()
            if not isinstance(item, bytes):
                return _error(500, "음성 합성에 실패했습니다. 서버 로그를 확인하세요.")
            await response.prepare(request)
            while isinstance(item, bytes):
                await response.write(item)
                item = await next_item()
            if item is not None:
                # 끝 표시 없이 끊어야 클라이언트가 불완전한 소리임을 안다
                response.force_close()
                if request.transport is not None:
                    request.transport.close()
        except ConnectionError:
            log.info("클라이언트가 끊겨 합성을 멈춥니다")
        finally:
            cancelled.set()
        return response

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_post("/tts", tts)
    return app


def raise_priority() -> None:
    """다른 프로그램이 바쁠 때 생성이 느려져 소리가 끊기므로 우선순위를 한 단계(보통보다 약간 높음) 올린다."""
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # 지정하지 않으면 64비트 핸들이 잘린다
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetPriorityClass.restype = wintypes.BOOL
        if not kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x8000):
            raise ctypes.WinError(ctypes.get_last_error())
    except OSError as error:
        log.warning("우선순위를 올리지 못했습니다: %s", error)


def main() -> None:
    parser = argparse.ArgumentParser(description="VoxCPM2 음성 합성 서버")
    parser.add_argument(
        "--steps", type=int, default=8, choices=range(4, 31), metavar="4~30",
        help="계산 단계 수. 낮추면 빨라지고 음질이 거칠어진다 (기본 8)",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not (MODEL_DIR / "model.safetensors").is_file():
        raise SystemExit("모델이 없습니다. 먼저 engine_setup\\setup_voxcpm.ps1 을 실행하세요.")

    raise_priority()
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voxcpm")
    log.info("모델을 올리는 중입니다")
    synthesize = worker.submit(load_model, MODEL_DIR, args.steps).result()
    log.info("준비 완료: http://%s:%d", HOST, PORT)
    web.run_app(make_app(synthesize, worker), host=HOST, port=PORT, print=None, shutdown_timeout=1)


if __name__ == "__main__":
    main()
