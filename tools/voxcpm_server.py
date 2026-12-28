"""VoxCPM2 음성 합성 서버. 이 PC 에서만 접속할 수 있다(127.0.0.1:9881).

사용: engine/voxcpm/.venv/Scripts/python tools/voxcpm_server.py [--steps 10]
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
from collections import OrderedDict
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

from aiohttp import web

from engine_env import ROOT, VOICES

HOST, PORT = "127.0.0.1", 9881
MODEL_DIR = ROOT / "engine" / "voxcpm" / "model"
SAMPLE_RATE = 48000
SECONDS_PER_STEP = 7680 / SAMPLE_RATE  # 생성 한 단계의 소리 길이
CACHE_SIZE = 4
SHORT_LENGTH = 5  # 글자·숫자가 이 이하인 짧은 말은 녹음의 대사까지 함께 준다

MAX_TEXT_LENGTH = 500  # 봇은 200자로 자른다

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

Synthesize = Callable[[str, Path, str | None], Generator[bytes, None, None]]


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


def max_steps(text: str) -> int:
    """길이 상한(1.5초 + 글자당 0.35초)을 생성 단계 수로 바꾼다. 숫자는 읽으면 길어져 두 번 센다."""
    length = count_letters(text) + sum(char.isdigit() for char in text)
    return math.ceil((1.5 + 0.35 * length) / SECONDS_PER_STEP)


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

    def synthesize(text: str, ref_audio: Path, ref_text: str | None = None) -> Generator[bytes, None, None]:
        yield from generate(text, prompts(ref_audio, ref_text), max_steps(text))

    # 참조 녹음을 읽는 경로는 처음 한 번이 오래 걸리므로(실측 18초) 임시 녹음으로 두 방식을 미리 돌려 둔다
    with tempfile.TemporaryDirectory() as folder:
        silence = Path(folder) / "warmup.wav"
        with wave.open(str(silence), "wb") as wav:
            wav.setparams((1, 2, 44100, 0, "NONE", ""))
            wav.writeframes(bytes(44100 * 2 * 3))
        for ref_text in (None, "준비용 대사입니다."):
            for _ in synthesize("준비 운동 중입니다.", silence, ref_text):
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

    def produce(text: str, ref_audio: Path, ref_text: str | None, emit: Callable, cancelled: threading.Event) -> None:
        """생성기를 만들고, 돌리고, 닫는 일을 모두 작업 스레드에서 한다."""
        try:
            if cancelled.is_set():
                return
            chunks = synthesize(text, ref_audio, ref_text)
            try:
                for chunk in chunks:
                    if cancelled.is_set():
                        return
                    if chunk:
                        emit(chunk)
            finally:
                chunks.close()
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
        ref_text = clean_text(body.get("ref_text", "")) if count_letters(text) <= SHORT_LENGTH else ""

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
            worker.submit(produce, text, ref_audio, ref_text or None, emit, cancelled)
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
        "--steps", type=int, default=10, choices=range(4, 31), metavar="4~30",
        help="계산 단계 수. 낮추면 빨라지고 음질이 거칠어진다 (기본 10)",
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
