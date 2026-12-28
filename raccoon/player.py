"""서버 하나의 재생 대기열."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass

import discord

from .voices import Voice

log = logging.getLogger(__name__)

QUEUE_LIMIT = 20


@dataclass(frozen=True)
class Item:
    text: str
    voice: Voice


@dataclass(frozen=True)
class PlayerHooks:
    synthesize: Callable[[Item], Awaitable["bytes | discord.AudioSource"]]
    play: Callable[["bytes | discord.AudioSource"], Coroutine[None, None, None]]
    report: Callable[[Exception | None], Awaitable[None]]  # 성공하면 None
    cancellable: Callable[[Item], bool] = lambda item: False  # 건너뛸 때 합성 요청도 끊을지


class Player:
    """넣은 순서대로 하나씩 합성하고 재생한다."""

    def __init__(self, hooks: PlayerHooks, limit: int = QUEUE_LIMIT):
        self._hooks = hooks
        self._queue: asyncio.Queue[Item] = asyncio.Queue(maxsize=limit)
        self._busy = False
        self._skipped = False
        self._synthesis: asyncio.Future | None = None  # 건너뛸 때 끊을 수 있는 합성
        self._playback: asyncio.Task | None = None
        self._worker = asyncio.create_task(self._run())

    def put(self, item: Item) -> bool:
        """대기열이 가득 차면 False."""
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            return False
        return True

    def skip(self) -> bool:
        """읽는 중인 문장이 없으면 False."""
        if not self._busy:
            return False
        # 취소해도 엔진이 계속 일하는 합성(GPT-SoVITS)은 요청을 두고 결과만 버린다.
        self._skipped = True
        if self._synthesis is not None:
            self._synthesis.cancel()
        if self._playback is not None:
            self._playback.cancel()
        return True

    async def close(self) -> None:
        self._worker.cancel()
        await asyncio.gather(self._worker, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            item = await self._queue.get()
            self._busy, self._skipped = True, False
            try:
                await self._speak(item)
            except Exception:
                log.exception("대기열 처리 중 오류")  # 한 문장의 오류로 대기열이 멈추지 않게 한다
            finally:
                self._busy = False

    async def _speak(self, item: Item) -> None:
        synthesis = asyncio.ensure_future(self._hooks.synthesize(item))
        if self._hooks.cancellable(item):
            self._synthesis = synthesis
        try:
            await asyncio.wait([synthesis])
            if synthesis.cancelled():
                return  # 합성 중에 건너뜀
            audio = synthesis.result()
            if not self._skipped:
                self._playback = asyncio.create_task(self._hooks.play(audio))
                await asyncio.wait([self._playback])
                if not self._playback.cancelled():
                    self._playback.result()
        except Exception as error:
            log.warning("읽지 못했습니다: %s", error)
            if not self._skipped:
                await self._hooks.report(error)
        else:
            await self._hooks.report(None)
        finally:
            self._synthesis = None
            if self._playback is not None:
                self._playback.cancel()  # 끝난 작업에는 영향 없음
                self._playback = None
            # 재생했든 건너뛰었든 실패했든, 받는 중인 소리는 여기서 닫는다
            if not synthesis.done():  # 끝난 합성은 기다리지 않는다. 기다리는 사이 취소되면 정리를 건너뛴다
                synthesis.cancel()
                await asyncio.wait([synthesis])
            if not synthesis.cancelled() and synthesis.exception() is None:
                audio = synthesis.result()
                if isinstance(audio, discord.AudioSource):
                    audio.cleanup()


async def play_audio(voice_client, audio: "bytes | discord.AudioSource", make_source: Callable) -> None:
    """재생이 끝날 때까지 기다린다. 취소되면 재생을 멈춘다."""
    loop = asyncio.get_running_loop()
    done: asyncio.Future = loop.create_future()

    def finish(error: Exception | None) -> None:
        if done.done():
            return
        if error is None:
            done.set_result(None)
        else:
            done.set_exception(error)

    def after(error: Exception | None) -> None:  # 재생 스레드에서 호출된다
        loop.call_soon_threadsafe(finish, error)

    def discard(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is None:
            task.result().cleanup()

    creating = asyncio.create_task(asyncio.to_thread(make_source, audio))  # 프로세스를 띄우므로 스레드에서
    try:
        source = await asyncio.shield(creating)
    except asyncio.CancelledError:
        creating.add_done_callback(discard)
        raise
    try:
        voice_client.play(source, after=after)
    except Exception:
        source.cleanup()
        raise
    try:
        await done
    except asyncio.CancelledError:
        voice_client.stop()
        raise
