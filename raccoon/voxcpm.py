"""VoxCPM2 서버(tools/voxcpm_server.py)에서 소리를 받으면서 재생한다."""

import asyncio
import json
import logging
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

import aiohttp
import discord

from .engine import EngineError, EngineTimeout, EngineUnavailable
from .voices import Voice

log = logging.getLogger(__name__)

SAMPLE_RATE = 48000
FRAME_SECONDS = 0.02
MONO_FRAME = 1920  # 서버가 보내는 48kHz 모노 s16le 20ms
SILENCE = bytes(MONO_FRAME * 2)  # 디스코드에 보내는 48kHz 스테레오 20ms


@dataclass(frozen=True)
class StreamTiming:
    """모두 초 단위."""

    start: float = 0.5  # 이만큼 모이면 재생을 시작한다 (최소)
    mood_start: float = 0.8  # 분위기 목소리의 최소. 서버가 긴 쉼을 잘라 내는 동안 새 소리가 없어 0.5초로는 끊긴다
    start_per_char: float = 0.012  # 긴 글은 글자 수에 비례해 더 모은다
    seconds_per_char: float = 0.12  # 전체 소리 길이 예상
    margin: float = 1.2  # 받는 속도로 계산한 필요한 양에 더하는 여유
    slow_wait: float = 10.0  # 첫 조각 뒤 (start + 이 값)이 지나면 모인 만큼으로 시작한다
    rebuffer: float = 0.3  # 재생 중에 바닥나면 이만큼 다시 모일 때까지 무음
    timeout: float = 120.0  # 이 시간 동안 아무것도 오지 않으면 포기한다


def _frames(seconds: float) -> int:
    return max(1, round(seconds / FRAME_SECONDS))


def _error(kind: type[EngineError], message: str) -> EngineError:
    return kind(message, "VoxCPM2")


class PcmStream(discord.AudioSource):
    """받는 중인 소리. 채우는 쪽은 이벤트 루프, read() 는 discord.py 재생 스레드에서 불린다."""

    def __init__(self, rebuffer: float):
        self.error: EngineError | None = None
        self.ended = False
        self.has_sound = False
        self.task: asyncio.Task | None = None  # 서버에서 받아 오는 작업
        self._frames: deque[bytes] = deque()
        self._carry = bytearray()  # 아직 한 프레임이 안 되는 나머지
        self._rebuffer = _frames(rebuffer)
        self._starved = False
        self._closed = False
        self._progress = asyncio.Event()

    def feed(self, data: bytes) -> None:
        self._carry += data
        while len(self._carry) >= MONO_FRAME:
            self._append(self._carry[:MONO_FRAME])
            del self._carry[:MONO_FRAME]
        self._progress.set()

    def finish(self, error: EngineError | None, complete: bool) -> None:
        """더 받을 것이 없다. complete 는 서버가 정상으로 끝냈다는 뜻."""
        if self._carry:
            self._append(self._carry.ljust(MONO_FRAME, b"\0"))
            self._carry.clear()
        if complete and not self.has_sound:
            kind = "무음" if self._frames else "빈 소리"
            error = _error(EngineError, f"엔진이 {kind}를 돌려주었습니다. 엔진 로그를 확인해 주세요")
        self.error = error
        self.ended = True  # error 를 먼저 정한 뒤에 알린다
        self._progress.set()

    @property
    def buffered(self) -> int:
        """아직 재생하지 않은 프레임 수."""
        return len(self._frames)

    async def wait_until(self, ready: Callable[[], bool]) -> None:
        """ready() 가 참이 되거나 다 받을 때까지 기다린다. 새 소리가 올 때마다 확인한다."""
        while not self.ended and not ready():
            self._progress.clear()
            await self._progress.wait()

    def read(self) -> bytes:
        """절대 기다리지 않는다. 기다리면 discord.py 가 밀린 만큼 패킷을 몰아 보낸다."""
        if self._closed:
            return b""
        ended = self.ended  # 대기열보다 먼저 읽어야 마지막 프레임을 놓치지 않는다
        if self._starved:
            if not ended and len(self._frames) < self._rebuffer:
                return SILENCE
            self._starved = False
        if self._frames:
            return self._frames.popleft()
        if ended:
            return b""
        self._starved = True
        return SILENCE

    def cleanup(self) -> None:
        """HTTP 스트림을 닫는다. 어느 스레드에서 몇 번 불러도 된다."""
        self._closed = True
        task = getattr(self, "task", None)
        if task is not None and not task.done():
            with suppress(RuntimeError):  # 이벤트 루프가 이미 닫힘
                task.get_loop().call_soon_threadsafe(task.cancel)

    def _append(self, mono: bytearray) -> None:
        self.has_sound = self.has_sound or any(mono)
        stereo = bytearray(MONO_FRAME * 2)
        stereo[0::4] = stereo[2::4] = mono[0::2]
        stereo[1::4] = stereo[3::4] = mono[1::2]
        self._frames.append(bytes(stereo))


class VoxCPM:
    def __init__(self, url: str, timing: StreamTiming = StreamTiming()):
        self._url = url
        self._timing = timing
        self._session: aiohttp.ClientSession | None = None
        self._tasks: set[asyncio.Task] = set()
        # 서버는 한 번에 하나만 합성한다. 차례를 여기서 기다려야 읽기 시간 제한에 들어가지 않는다
        self._turn = asyncio.Lock()

    async def synthesize(self, text: str, voice: Voice) -> PcmStream:
        """재생을 시작할 만큼 받으면 돌려준다. 나머지는 뒤에서 계속 받는다."""
        timing = self._timing
        stream = PcmStream(timing.rebuffer)
        body = {"text": text, "ref_audio": voice.ref_audio}
        if voice.ref_text:
            body["ref_text"] = voice.ref_text
        if voice.mood:
            body["mood"] = voice.mood
        stream.task = asyncio.create_task(self._receive(stream, body))
        self._tasks.add(stream.task)
        stream.task.add_done_callback(self._tasks.discard)
        # 시작도 못 하고 취소된 작업은 finish 를 부르지 못한다
        stream.task.add_done_callback(lambda task: stream.ended or stream.finish(None, False))
        start = max(timing.mood_start if voice.mood else timing.start, timing.start_per_char * len(text))
        try:
            await stream.wait_until(lambda: stream.buffered > 0)
            with suppress(TimeoutError):
                await asyncio.wait_for(stream.wait_until(self._enough(stream, text, start)), start + timing.slow_wait)
            if stream.error and not stream.has_sound:
                raise stream.error  # 들려줄 것이 없다
        except BaseException:
            stream.cleanup()
            raise
        return stream

    def _enough(self, stream: PcmStream, text: str, start: float) -> Callable[[], bool]:
        """첫 조각을 받은 시점에 부른다. 지금 재생해도 끊기지 않을 만큼 모였는지 확인하는 함수를 돌려준다."""
        clock = asyncio.get_running_loop().time
        began, first = clock(), stream.buffered
        units = len(text) + sum(char.isdigit() for char in text)  # 숫자는 읽으면 길어져 두 번 센다

        def enough() -> bool:
            buffered = stream.buffered * FRAME_SECONDS
            if stream.buffered < _frames(start):
                return False
            remaining = units * self._timing.seconds_per_char - buffered
            if remaining <= 0:
                return True
            received = (stream.buffered - first) * FRAME_SECONDS
            if received <= 0:
                return False  # 속도를 아직 모른다
            ratio = (clock() - began) / received  # 소리 1초를 받는 데 걸린 시간
            return buffered >= remaining * (ratio - 1) * self._timing.margin

        return enough

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._session is not None:
            await self._session.close()

    async def _receive(self, stream: PcmStream, body: dict[str, str]) -> None:
        error, answered, complete = None, False, False
        try:
            async with self._turn:
                if self._session is None or self._session.closed:
                    # 문장이 길거나 GPU 를 나눠 쓰면 오래 걸리므로 전체 시간은 제한하지 않는다
                    timeout = aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=self._timing.timeout)
                    self._session = aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(force_close=True))
                async with self._session.post(self._url + "/tts", json=body) as response:
                    answered = True
                    try:
                        if response.status != 200:
                            detail = await response.text(errors="replace")
                            with suppress(ValueError, KeyError, TypeError):
                                detail = str(json.loads(detail)["error"])  # 로그에서 한글이 읽히게
                            detail = detail[:500]
                            raise _error(EngineError, f"/tts 실패 (HTTP {response.status}): {detail}")
                        rate = response.headers.get("X-Sample-Rate")
                        if rate != str(SAMPLE_RATE):
                            raise _error(EngineError, f"엔진의 샘플레이트가 다릅니다: {rate}")
                        async for data in response.content.iter_any():
                            stream.feed(data)
                        complete = True
                    finally:
                        if not complete:
                            response.close()  # 연결을 끊어야 서버가 합성을 멈춘다
        except EngineError as failure:
            error = failure
        except aiohttp.SocketTimeoutError:
            error = _error(EngineTimeout, f"{self._timing.timeout:g}초 동안 응답이 없습니다")
        except (aiohttp.ClientError, TimeoutError) as failure:
            if answered:
                error = _error(EngineError, f"합성이 도중에 끊겼습니다: {type(failure).__name__}")
            else:
                error = _error(EngineUnavailable, f"엔진에 연결할 수 없습니다: {type(failure).__name__}")
        except Exception as failure:
            log.exception("VoxCPM2 응답을 받다가 오류")
            error = _error(EngineError, f"엔진 응답을 처리하지 못했습니다: {type(failure).__name__}")
        finally:
            stream.finish(error, complete)
