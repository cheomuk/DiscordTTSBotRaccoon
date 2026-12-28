"""GPT-SoVITS api_v2.py 서버와 HTTP 로 통신한다."""

import asyncio
import io
import logging
import wave
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp

from .voices import Voice

log = logging.getLogger(__name__)


class EngineError(Exception):
    """엔진이 요청을 처리하지 못함."""

    def __init__(self, message: str, engine_name: str = "GPT-SoVITS"):
        super().__init__(message)
        self.engine_name = engine_name  # 안내에 쓸 엔진 이름


class EngineUnavailable(EngineError):
    """엔진에 연결할 수 없거나 응답이 없음."""


class EngineTimeout(EngineError):
    """연결은 됐지만 응답이 너무 늦음."""


@dataclass(frozen=True)
class EngineSettings:
    url: str
    base_gpt: str
    base_sovits: str
    timeout: float = 120.0


class Engine:
    """가중치는 엔진의 전역 상태이므로 교체와 합성을 하나의 잠금으로 묶는다.

    엔진에는 현재 가중치나 부팅 ID 를 알려 주는 API 가 없다. 그래서 아무것도 보내지 않는
    TCP 연결(감시 연결)을 하나 열어 두고, 그 연결이 끊기면 엔진이 재시작된 것으로 본다.
    """

    def __init__(self, settings: EngineSettings):
        self._settings = settings
        self._lock = asyncio.Lock()
        self._loaded: dict[str, str] = {}  # "gpt"/"sovits" -> 성공이 확인된 가중치 경로
        self._session: aiohttp.ClientSession | None = None
        self._watch: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None

    async def synthesize(self, text: str, voice: Voice) -> bytes:
        """wav 바이트를 돌려준다."""
        async with self._lock:
            await self._ensure_watch()
            body = {
                "text": text,
                "text_lang": voice.language,
                "ref_audio_path": voice.ref_audio,
                "prompt_text": voice.ref_text,
                "prompt_lang": voice.language,
                "speed_factor": voice.speed,
                "media_type": "wav",
                "streaming_mode": False,
            }
            try:
                await self._use("gpt", voice.gpt_weights or self._settings.base_gpt)
                await self._use("sovits", voice.sovits_weights or self._settings.base_sovits)
                audio = await self._request("POST", "/tts", json=body)
                _check_audio(audio)
            except EngineError:
                self._loaded.clear()  # 중간에 실패하면 둘 다 다시 설정한다
                raise
            return audio

    async def close(self) -> None:
        self._drop_watch()
        if self._session is not None:
            await self._session.close()

    async def _use(self, kind: str, path: str) -> None:
        if self._loaded.get(kind) == path:
            return
        # 요청 전에 지운다. 실패하거나 취소되면 엔진의 상태를 알 수 없다.
        self._loaded.pop(kind, None)
        await self._request("GET", f"/set_{kind}_weights", params={"weights_path": path})
        self._loaded[kind] = path

    async def _request(self, method: str, path: str, **kwargs) -> bytes:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=self._settings.timeout, sock_connect=5)
            self._session = aiohttp.ClientSession(timeout=timeout)
        try:
            async with self._session.request(method, self._settings.url + path, **kwargs) as response:
                content = await response.read()
                if response.status != 200:
                    detail = content.decode("utf-8", "replace")[:500]
                    raise EngineError(f"{path} 실패 (HTTP {response.status}): {detail}")
                return content
        except (aiohttp.ClientError, asyncio.TimeoutError) as error:
            raise EngineUnavailable(f"엔진에 연결할 수 없습니다: {type(error).__name__}") from error

    async def _ensure_watch(self) -> None:
        if self._watch is not None:
            reader, writer = self._watch
            if not (reader.at_eof() or reader.exception() or writer.is_closing()):
                return
            log.info("엔진 연결이 끊겼던 것을 확인했습니다. 가중치를 다시 설정합니다.")
        self._drop_watch()
        self._loaded.clear()
        url = urlsplit(self._settings.url)
        port = url.port or (443 if url.scheme == "https" else 80)
        try:
            self._watch = await asyncio.wait_for(
                asyncio.open_connection(url.hostname, port, ssl=url.scheme == "https" or None), 5
            )
        except (OSError, asyncio.TimeoutError) as error:
            raise EngineUnavailable(f"엔진에 연결할 수 없습니다: {type(error).__name__}") from error

    def _drop_watch(self) -> None:
        if self._watch is not None:
            self._watch[1].close()
            self._watch = None


def _check_audio(audio: bytes) -> None:
    """엔진은 내부 오류가 나도 200 과 무음을 돌려줄 수 있어 내용을 확인한다."""
    try:
        with wave.open(io.BytesIO(audio)) as wav:
            frames = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError) as error:
        raise EngineError("엔진 응답이 wav 형식이 아닙니다") from error
    if not any(frames):
        raise EngineError("엔진이 무음을 돌려주었습니다. 엔진 로그를 확인해 주세요")
