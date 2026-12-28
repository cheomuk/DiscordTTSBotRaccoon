import asyncio

import discord
import pytest

from raccoon.player import Item, Player, PlayerHooks, play_audio


class Recorder:
    def __init__(self):
        self.played = []
        self.reports = []
        self.synth_gate = asyncio.Event()
        self.play_gate = asyncio.Event()
        self.synth_gate.set()
        self.play_gate.set()
        self.cancelled = 0

    async def synthesize(self, item):
        await self.synth_gate.wait()
        if item.text == "오류":
            raise RuntimeError("실패")
        return item.text.encode()

    async def play(self, audio):
        try:
            await self.play_gate.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        self.played.append(audio.decode())

    async def report(self, error):
        self.reports.append(error)

    def player(self, limit=20):
        return Player(PlayerHooks(self.synthesize, self.play, self.report), limit)


async def settle():
    for _ in range(50):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_order_survives_errors():
    recorder = Recorder()
    player = recorder.player()
    for text in ("1", "오류", "2", "3"):
        assert player.put(Item(text, None))
    await settle()
    assert recorder.played == ["1", "2", "3"]
    assert [type(report) for report in recorder.reports] == [type(None), RuntimeError, type(None), type(None)]
    await player.close()


@pytest.mark.asyncio
async def test_queue_limit():
    recorder = Recorder()
    player = recorder.player(limit=2)
    assert player.put(Item("1", None))
    assert player.put(Item("2", None))
    assert not player.put(Item("3", None))
    await player.close()


@pytest.mark.asyncio
async def test_skip_during_playback():
    recorder = Recorder()
    player = recorder.player()
    assert not player.skip()
    recorder.play_gate.clear()
    player.put(Item("1", None))
    player.put(Item("2", None))
    await settle()
    assert player.skip()
    await settle()
    recorder.play_gate.set()
    await settle()
    assert recorder.played == ["2"]
    assert recorder.cancelled == 1
    await player.close()


@pytest.mark.asyncio
async def test_skip_during_synthesis_discards_result():
    recorder = Recorder()
    player = recorder.player()
    recorder.synth_gate.clear()
    player.put(Item("1", None))
    player.put(Item("2", None))
    await settle()
    assert player.skip()
    recorder.synth_gate.set()
    await settle()
    assert recorder.played == ["2"]
    await player.close()


@pytest.mark.asyncio
async def test_close_stops_playback():
    recorder = Recorder()
    player = recorder.player()
    recorder.play_gate.clear()
    player.put(Item("1", None))
    await settle()
    await player.close()
    await settle()
    assert recorder.cancelled == 1


class FakeSource:
    def cleanup(self):
        pass


class FakeVoiceClient:
    def __init__(self):
        self.after = None
        self.stopped = False

    def play(self, source, *, after):
        self.after = after

    def stop(self):
        self.stopped = True
        self.after(None)


async def start_playing(voice_client):
    task = asyncio.create_task(play_audio(voice_client, b"wav", lambda audio: FakeSource()))
    while voice_client.after is None:
        await asyncio.sleep(0.01)
    return task


@pytest.mark.asyncio
async def test_play_audio_waits_for_callback_from_thread():
    voice_client = FakeVoiceClient()
    task = await start_playing(voice_client)
    assert not task.done()
    await asyncio.to_thread(voice_client.after, None)
    await asyncio.wait_for(task, 1)


@pytest.mark.asyncio
async def test_play_audio_cancel_stops():
    voice_client = FakeVoiceClient()
    task = await start_playing(voice_client)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert voice_client.stopped


class Closable(discord.AudioSource):
    closed = False

    def read(self):
        return b""

    def cleanup(self):
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", range(14))
async def test_cancel_at_any_tick_after_synthesis_closes_audio(delay):
    """합성이 끝난 뒤 어느 순간에 종료돼도 받는 중인 소리를 닫는다."""
    audio = Closable()

    async def synthesize(item):
        loop = asyncio.get_running_loop()

        def hop(left):
            if left:
                loop.call_soon(hop, left - 1)
            else:
                player._worker.cancel()

        loop.call_soon(hop, delay)
        return audio

    async def play(audio):
        pass

    async def report(error):
        pass

    player = Player(PlayerHooks(synthesize, play, report))
    player.put(Item("1", None))
    await settle()
    await player.close()
    assert audio.closed
