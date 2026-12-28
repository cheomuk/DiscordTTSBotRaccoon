"""통신 규약을 따르는 가짜 서버로 VoxCPM2 클라이언트, 스트리밍 재생, 연결 닫힘을 확인한다."""

import asyncio
import contextlib
from array import array
from types import SimpleNamespace as NS

import pytest
import pytest_asyncio
from aiohttp import web

from raccoon.bot import RaccoonBot, Session
from raccoon.config import Config, ConfigError, load_config
from raccoon.engine import EngineError, EngineUnavailable
from raccoon.player import Item
from raccoon.voices import Voice
from raccoon.voxcpm import MONO_FRAME, SILENCE, PcmStream, StreamTiming, VoxCPM

VOICE = Voice("v", "브이", "", "ko", "C:/voices/v/ref.wav", "")
CHUNK = b"\x01\x02" * 7680  # 서버의 조각 크기(7680표본, 0.16초)
QUIET = bytes(len(CHUNK))
FAST = StreamTiming(start=0.5, slow_wait=2, rebuffer=0.3, timeout=5)


class FakeServer:
    """chunks 를 보내고, endless 면 연결이 닫힐 때까지 계속 보낸다."""

    def __init__(self):
        self.chunks = [CHUNK] * 4
        self.endless = True
        self.delay = 0.005
        self.status = 200
        self.rate = "48000"
        self.hold_headers = False  # 첫 응답도 보내지 않는다
        self.stall = False  # chunks 를 보낸 뒤 멈춘다
        self.abort = False  # 끝 표시 없이 끊는다
        self.bodies = []
        self.serial = None  # 잠금을 넣으면 서버처럼 한 번에 하나만 처리한다
        self.opened = 0
        self.closed = 0  # 끝까지 보내기 전에 클라이언트가 끊은 수

    async def start(self):
        app = web.Application()
        app.router.add_post("/tts", self.tts)
        self.runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        self.url = f"http://127.0.0.1:{self.runner.addresses[0][1]}"

    async def tts(self, request):
        async with self.serial or contextlib.nullcontext():
            return await self.synthesize(request)

    async def synthesize(self, request):
        self.bodies.append(await request.json())
        self.opened += 1
        if self.status != 200:
            return web.json_response({"error": "읽을 글자가 없습니다"}, status=self.status)
        if self.hold_headers:
            await self.wait_for_disconnect(request)
            return web.Response()
        response = web.StreamResponse(headers={"X-Sample-Rate": self.rate})
        response.content_type = "application/octet-stream"
        response.enable_chunked_encoding()
        await response.prepare(request)
        chunks = list(self.chunks)
        try:
            while chunks or (self.endless and not self.stall):
                if request.transport is None or request.transport.is_closing():
                    raise ConnectionResetError
                await response.write(chunks.pop(0) if chunks else CHUNK)
                await asyncio.sleep(self.delay)
        except ConnectionError:
            self.closed += 1
            return response
        if self.stall:
            await self.wait_for_disconnect(request)
        elif self.abort:
            await asyncio.sleep(0.05)
            request.transport.close()
        else:
            await response.write_eof()
        return response

    async def wait_for_disconnect(self, request):
        while request.transport is not None and not request.transport.is_closing():
            await asyncio.sleep(0.005)
        self.closed += 1


async def until(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.005)


@pytest_asyncio.fixture
async def server():
    fake = FakeServer()
    await fake.start()
    yield fake
    await fake.runner.cleanup()


def drain(stream):
    frames = []
    while frame := stream.read():
        assert len(frame) == len(SILENCE)
        frames.append(frame)
    return frames


# --- 스트림 소스 ---


def test_read_converts_to_stereo_and_pads_the_end():
    stream = PcmStream(rebuffer=0.3)
    mono = array("h", range(MONO_FRAME // 2 + 3)).tobytes()
    stream.feed(mono[:7])  # 표본 중간에서 잘려 와도 된다
    stream.feed(mono[7:])
    stream.finish(None, complete=True)
    first, last = drain(stream)
    samples = array("h", first)
    assert samples[0::2] == samples[1::2] == array("h", range(960))
    assert array("h", last)[:6].tolist() == [960, 960, 961, 961, 962, 962]
    assert not any(last[12:])
    assert stream.read() == b"" and stream.error is None


def test_read_returns_silence_until_rebuffered():
    stream = PcmStream(rebuffer=0.3)
    stream.feed(CHUNK)
    assert [stream.read() for _ in range(8)].count(SILENCE) == 0
    assert stream.read() == SILENCE  # 바닥남. 기다리지 않는다
    stream.feed(CHUNK)  # 0.16초는 아직 모자란다
    assert stream.read() == SILENCE
    stream.feed(CHUNK)  # 0.32초
    assert stream.read() != SILENCE


def test_read_drains_remainder_when_stream_ends_while_starved():
    stream = PcmStream(rebuffer=0.3)
    assert stream.read() == SILENCE
    stream.feed(CHUNK)
    stream.finish(None, complete=True)
    assert len(drain(stream)) == 8


def test_cleanup_stops_reading():
    stream = PcmStream(rebuffer=0.3)
    stream.feed(CHUNK)
    stream.cleanup()
    stream.cleanup()
    assert stream.read() == b""


# --- 클라이언트 ---


@pytest.mark.asyncio
async def test_returns_after_start_buffer_and_keeps_receiving(server):
    client = VoxCPM(server.url, FAST)
    stream = await client.synthesize("안녕", VOICE)
    assert server.bodies == [{"text": "안녕", "ref_audio": VOICE.ref_audio}]
    assert not stream.ended and stream.read() != SILENCE
    stream.cleanup()
    await until(lambda: server.closed == 1)
    await client.close()


@pytest.mark.asyncio
async def test_complete_short_sentence(server):
    server.endless, server.chunks = False, [CHUNK]
    client = VoxCPM(server.url, FAST)
    stream = await client.synthesize("응", VOICE)
    assert stream.ended and stream.error is None and len(drain(stream)) == 8
    await client.close()


@pytest.mark.asyncio
async def test_slow_wait_is_bounded(server):
    server.delay = 0.32  # 0.16초 조각이 두 배 느리게 온다
    client = VoxCPM(server.url, StreamTiming(start=0.3, start_per_char=0, slow_wait=0.4))
    async with asyncio.timeout(2):
        stream = await client.synthesize("가" * 200, VOICE)
    assert not stream.ended
    await client.close()
    await until(lambda: server.closed == 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["hold_headers", "stall"])
async def test_cancel_before_return_closes_connection(server, phase):
    """응답 전, 버퍼를 채우는 도중의 취소."""
    setattr(server, phase, True)
    server.chunks = [CHUNK]
    client = VoxCPM(server.url, StreamTiming())
    task = asyncio.create_task(client.synthesize("글", VOICE))
    await until(lambda: server.opened == 1)
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await until(lambda: server.closed == 1)
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("settings", "message"), [
    ({"status": 400}, "읽을 글자"),
    ({"rate": "24000"}, "샘플레이트"),
    ({"chunks": [], "endless": False}, "빈 소리"),
    ({"chunks": [QUIET], "endless": False}, "무음"),
    ({"chunks": [], "endless": False, "abort": True}, "끊겼"),
])
async def test_errors_before_playback(server, settings, message):
    vars(server).update(settings)
    client = VoxCPM(server.url, FAST)
    with pytest.raises(EngineError, match=message) as caught:
        await client.synthesize("글", VOICE)
    assert not isinstance(caught.value, EngineUnavailable)
    assert caught.value.engine_name == "VoxCPM2"
    await client.close()


@pytest.mark.asyncio
async def test_quiet_start_is_not_an_error(server):
    server.endless, server.chunks = False, [QUIET] * 4 + [CHUNK]
    client = VoxCPM(server.url, FAST)
    stream = await client.synthesize("글", VOICE)
    await until(lambda: stream.ended)
    assert stream.error is None and len(drain(stream)) == 40
    await client.close()


@pytest.mark.asyncio
async def test_cut_off_midway_plays_what_arrived(server):
    server.endless, server.abort = False, True
    client = VoxCPM(server.url, FAST)
    stream = await client.synthesize("글", VOICE)
    await until(lambda: stream.ended)
    assert isinstance(stream.error, EngineError) and len(drain(stream)) == 32
    await client.close()


@pytest.mark.asyncio
async def test_server_down_is_unavailable(server):
    await server.runner.cleanup()
    client = VoxCPM(server.url, FAST)
    with pytest.raises(EngineUnavailable):
        await client.synthesize("글", VOICE)
    await client.close()


# --- 봇의 대기열을 거친 모든 종료 경로 ---


class FakeVoiceClient:
    """discord.py 처럼 재생이 끝나면 after 를 부른 뒤 source.cleanup() 을 부른다."""

    def __init__(self):
        self.channel = NS(id=5, voice_states={})
        self.connected = True
        self.fail = False
        self.source = None
        self.played = []

    def is_connected(self):
        return self.connected

    def play(self, source, *, after):
        if self.fail:
            raise RuntimeError("재생 실패")
        self.source, self.after = source, after
        self.played.append(source)

    def finish(self):
        source, self.source = self.source, None
        if source is not None:
            self.after(None)
            source.cleanup()

    def stop(self):
        self.finish()

    async def move_to(self, channel):
        self.channel = channel

    async def disconnect(self, *, force):
        self.stop()


class Bench:
    """가짜 서버에 연결한 봇의 실제 대기열."""

    def __init__(self, server, tmp_path, monkeypatch):
        self.server = server
        self.voice_client = FakeVoiceClient()
        self.guild = NS(id=7, voice_client=self.voice_client)
        self.bot = RaccoonBot(Config(token="x", settings_path=tmp_path / "s.json"), {})
        self.bot.voxcpm = VoxCPM(server.url, FAST)
        self.notices = []

        async def send(content):
            self.notices.append(content)

        monkeypatch.setattr(self.bot, "get_partial_messageable", lambda channel_id: NS(send=send))
        self.session = self.bot.sessions[7] = Session(channel_id=10)
        self.session.player = self.player = self.bot._new_player(self.guild, self.session)

    def say(self, text="글"):
        assert self.player.put(Item(text, VOICE))


@pytest_asyncio.fixture
async def bench(server, tmp_path, monkeypatch):
    bench = Bench(server, tmp_path, monkeypatch)
    yield bench
    await bench.bot.close()


async def reach(bench, phase):
    server = bench.server
    if phase == "headers":
        server.hold_headers = True
    elif phase == "buffering":
        server.stall, server.chunks = True, [CHUNK]
    bench.say()
    if phase == "playing":
        await until(lambda: bench.voice_client.source is not None)
    else:
        await until(lambda: server.opened == 1)
        await asyncio.sleep(0.05)
        assert not bench.voice_client.played


PHASES = ["headers", "buffering", "playing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
async def test_skip_closes_stream_and_queue_continues(bench, phase):
    await reach(bench, phase)
    assert bench.player.skip()
    await until(lambda: bench.server.closed == 1)
    bench.server.hold_headers = bench.server.stall = bench.server.endless = False
    bench.server.chunks = [CHUNK] * 4
    bench.say("다음")
    await until(lambda: bench.voice_client.source is not None)
    assert bench.server.bodies[-1]["text"] == "다음"
    bench.voice_client.finish()
    assert bench.notices == []


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("action", ["leave", "move", "shutdown"])
async def test_leaving_closes_stream(bench, phase, action):
    await reach(bench, phase)
    if action == "leave":
        await bench.bot.leave(bench.guild)
    elif action == "move":
        await bench.bot.join(bench.guild, NS(id=6), 10)
    else:
        bench.guild.voice_client = None  # super().close() 가 가짜 객체를 건드리지 않게
        await bench.bot.close()
    await until(lambda: bench.server.closed == 1)


@pytest.mark.asyncio
async def test_skip_right_after_playback_task_is_created(bench, monkeypatch):
    """재생 작업이 한 번도 실행되기 전에 취소된 경우."""
    real = bench.bot.voxcpm.synthesize

    async def synthesize(text, voice):
        stream = await real(text, voice)
        loop = asyncio.get_running_loop()
        # 합성 완료 -> 작업자가 재생 작업을 만듦 -> 그 작업이 돌기 전에 skip
        loop.call_soon(lambda: loop.call_soon(bench.player.skip))
        return stream

    monkeypatch.setattr(bench.bot.voxcpm, "synthesize", synthesize)
    bench.say()
    await until(lambda: bench.server.closed == 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["disconnected", "missing", "play_fails"])
async def test_playback_that_never_starts_closes_stream(bench, state):
    if state == "disconnected":
        bench.voice_client.connected = False
    elif state == "missing":
        bench.guild.voice_client = None
    else:
        bench.voice_client.fail = True
    bench.say()
    await until(lambda: bench.server.closed == 1)
    await until(lambda: len(bench.notices) == (state == "play_fails"))
    bench.guild.voice_client = None


@pytest.mark.asyncio
async def test_voice_drop_while_receiving_closes_stream(bench):
    await reach(bench, "playing")
    bench.voice_client.finish()  # 연결이 끊겨 discord.py 가 재생을 그만둠
    await until(lambda: bench.server.closed == 1)


@pytest.mark.asyncio
async def test_cut_off_sentence_is_reported_after_playback(bench):
    bench.server.endless, bench.server.abort = False, True
    bench.say()
    await until(lambda: bench.voice_client.source is not None)
    source = bench.voice_client.source
    await until(lambda: source.ended)
    assert bench.notices == []  # 재생이 끝나기 전
    drain(source)
    bench.voice_client.finish()
    await until(lambda: len(bench.notices) == 1)
    assert "합성에 실패" in bench.notices[0]


@pytest.mark.asyncio
async def test_gpt_sovits_voice_gets_joined_digits_and_keeps_skip(bench, monkeypatch):
    gate, sent, cancelled = asyncio.Event(), [], []

    async def synthesize(text, voice):
        sent.append(text)
        try:
            await gate.wait()
        except asyncio.CancelledError:
            cancelled.append(text)
            raise
        return b"wav"

    monkeypatch.setattr(bench.bot.engine, "synthesize", synthesize)
    voice = Voice("g", "지", "", "ko", "ref", "대사", engine="gpt-sovits")
    bench.player.put(Item("15,000원", voice))
    await until(lambda: sent)
    assert sent == ["15000원"] and bench.player.skip()
    await asyncio.sleep(0.02)
    assert not cancelled  # 결과만 버린다
    gate.set()
    await asyncio.sleep(0.02)
    assert not bench.voice_client.played and bench.server.opened == 0


@pytest.mark.asyncio
async def test_unavailable_notice_names_the_engine(bench):
    await bench.server.runner.cleanup()
    bench.say()
    await until(lambda: bench.notices)
    assert "VoxCPM2" in bench.notices[0]


def test_voxcpm_url():
    assert load_config({"DISCORD_TOKEN": "x"}).voxcpm_url == "http://127.0.0.1:9881"
    assert load_config({"DISCORD_TOKEN": "x", "TTS_VOXCPM_URL": "http://h:1/"}).voxcpm_url == "http://h:1"
    with pytest.raises(ConfigError, match="TTS_VOXCPM_URL"):
        load_config({"DISCORD_TOKEN": "x", "TTS_VOXCPM_URL": "h:1"})


async def say_and_wait(bench, voice, calls):
    seen = len(calls)
    bench.player.put(Item("글", voice))
    await until(lambda: len(calls) > seen)
    await asyncio.sleep(0.05)
    bench.voice_client.finish()
    await asyncio.sleep(0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize(("voxcpm_up", "expected"), [(True, 1), (False, 2)])
async def test_notice_is_not_repeated_across_engines(bench, monkeypatch, voxcpm_up, expected):
    """한 엔진의 성공이나 실패가 다른 엔진의 안내를 다시 보내게 하지 않는다."""
    calls = []
    real = bench.bot.voxcpm.synthesize

    async def gpt(text, voice):
        calls.append("gpt")
        raise EngineUnavailable("꺼짐")

    async def voxcpm(text, voice):
        calls.append("voxcpm")
        if voxcpm_up:
            return await real(text, voice)
        raise EngineUnavailable("꺼짐", "VoxCPM2")

    monkeypatch.setattr(bench.bot.engine, "synthesize", gpt)
    monkeypatch.setattr(bench.bot.voxcpm, "synthesize", voxcpm)
    bench.server.endless = False
    old = Voice("g", "지", "", "ko", "ref", "대사", engine="gpt-sovits")
    for voice in (old, VOICE, old, VOICE, old):
        await say_and_wait(bench, voice, calls)
    assert len(bench.notices) == expected


@pytest.mark.asyncio
async def test_waiting_for_the_engine_turn_is_not_a_read_timeout(server):
    """여러 서버가 함께 쓸 때 차례를 기다리는 시간은 읽기 제한에 들어가지 않는다."""
    server.serial, server.endless, server.delay = asyncio.Lock(), False, 0.1
    client = VoxCPM(server.url, StreamTiming(timeout=0.6))  # 한 문장 약 0.4초
    streams = await asyncio.gather(*(client.synthesize("글", VOICE) for _ in range(3)))
    await until(lambda: all(stream.ended for stream in streams))
    assert [stream.error for stream in streams] == [None] * 3
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "close"])
async def test_waiting_for_the_engine_turn_can_be_abandoned(server, action):
    server.hold_headers = True
    client = VoxCPM(server.url, FAST)
    first = asyncio.create_task(client.synthesize("하나", VOICE))
    await until(lambda: server.opened == 1)
    second = asyncio.create_task(client.synthesize("둘", VOICE))
    await asyncio.sleep(0.05)
    assert server.opened == 1  # 둘째는 보내지도 않았다
    if action == "cancel":
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        first.cancel()
    else:
        async with asyncio.timeout(2):
            await client.close()
    results = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 2)
    if action == "cancel":
        assert all(isinstance(result, asyncio.CancelledError) for result in results)
    await until(lambda: server.closed == 1)
    assert server.opened == 1
    await client.close()


@pytest.mark.asyncio
async def test_read_timeout_is_not_reported_as_unreachable(bench):
    bench.server.hold_headers = True
    bench.bot.voxcpm = VoxCPM(bench.server.url, StreamTiming(timeout=0.2))
    bench.say()
    await until(lambda: bench.notices)
    assert "늦" in bench.notices[0] and "연결할 수 없" not in bench.notices[0]


@pytest.mark.asyncio
async def test_ref_text_is_sent_only_when_present(server):
    server.endless = False
    client = VoxCPM(server.url, FAST)
    await client.synthesize("응", Voice("v", "브이", "", "ko", VOICE.ref_audio, "녹음한 말"))
    await client.synthesize("응", VOICE)
    assert server.bodies == [
        {"text": "응", "ref_audio": VOICE.ref_audio, "ref_text": "녹음한 말"},
        {"text": "응", "ref_audio": VOICE.ref_audio},
    ]
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("length", "frames"), [(2, 25), (100, 60)])
async def test_start_buffer_grows_with_the_text(server, length, frames):
    """max(0.5, 0.012 x 글자 수)초가 모인 뒤 돌려준다."""
    server.delay = 0.02
    client = VoxCPM(server.url, StreamTiming())
    stream = await client.synthesize("가" * length, VOICE)
    count = 0
    while stream.read() != SILENCE:
        count += 1
    assert frames <= count < frames + 16
    stream.cleanup()
    await client.close()


# --- 재생 시작 시점 (가상 시계: 기다리지 않고 실제 비율 그대로) ---


class VirtualLoop(asyncio.SelectorEventLoop):
    """할 일이 없으면 다음 예약 시각으로 시계를 바로 넘긴다."""

    def __init__(self):
        super().__init__()
        self.now = 0.0
        self._clock_resolution = 1e-9  # Windows 기본값(15.6ms)이면 타이머가 그만큼 일찍 울린다
        select = self._selector.select

        def jump(timeout=None):
            self.now += timeout or 0
            return select(0)

        self._selector.select = jump

    def time(self):
        return self.now


def play_virtually(length, ratio, chunks=None, stall=False, text=None):
    """0.16초 조각을 ratio 배 느리게 받는다. (시작 시각, 재생 중 끊긴 횟수, 시작 때 다 받았는지)를 돌려준다."""
    text = text or "가" * length
    chunks = chunks or round(length * 0.12 / 0.16)

    class Source(VoxCPM):
        async def _receive(self, stream, body):
            for index in range(chunks):
                await asyncio.sleep(0.16 * ratio)
                stream.feed(CHUNK)
                if stall:
                    await asyncio.sleep(3600)
            stream.finish(None, complete=True)

    async def run():
        loop = asyncio.get_running_loop()
        client = Source("http://unused")
        stream = await client.synthesize(text, VOICE)
        started, ended, gaps, silent = loop.time(), stream.ended, 0, False
        while not stall and (frame := stream.read()):
            gaps += frame == SILENCE and not silent
            silent = frame == SILENCE
            await asyncio.sleep(0.02)
        stream.cleanup()
        await client.close()
        return started, gaps, ended

    with asyncio.Runner(loop_factory=VirtualLoop) as runner:
        return runner.run(run())


@pytest.mark.parametrize(("ratio", "latest"), [(1.05, 3), (1.1, 3.5), (1.15, 4.0)])
def test_long_text_starts_soon_and_does_not_break_up(ratio, latest):
    started, gaps, _ = play_virtually(168, ratio)
    print(f"속도 {ratio}: 시작 {started:.2f}초, 끊김 {gaps}번")
    assert started <= latest and gaps == 0


@pytest.mark.parametrize("ratio", [2.0, 3.0])
def test_very_slow_engine_starts_at_the_limit(ratio):
    started, gaps, ended = play_virtually(168, ratio)
    print(f"속도 {ratio}: 시작 {started:.2f}초, 끊김 {gaps}번")
    limit = 0.16 * ratio + 168 * 0.012 + 10  # 첫 조각 + start + slow_wait
    assert started == pytest.approx(limit, abs=0.01) and not ended


@pytest.mark.parametrize("ratio", [0.7, 1.1])
def test_short_text_start_is_unchanged(ratio):
    """0.5초(4조각)가 모이면 시작한다."""
    started, gaps, _ = play_virtually(8, ratio, chunks=8)
    assert started == pytest.approx(4 * 0.16 * ratio, abs=0.01) and gaps == 0


def test_server_stall_before_start_is_released_at_the_limit():
    started, _, ended = play_virtually(168, 1.1, stall=True)
    assert started == pytest.approx(0.16 * 1.1 + 168 * 0.012 + 10, abs=0.01) and not ended


def test_fully_received_sentence_starts_at_once():
    started, gaps, ended = play_virtually(168, 2.0, chunks=5)
    assert ended and started == pytest.approx(5 * 0.32, abs=0.01) and gaps == 0


DIGITS = "2026-12-28 15,000원 010-1234-5678 번호 3927"  # 40자 중 숫자 27개


def test_digit_heavy_text_breaks_up_at_most_once():
    """숫자는 읽으면 길어진다. 40자가 실제로는 10초 걸리는 경우."""
    assert len(DIGITS) == 40
    started, gaps, _ = play_virtually(40, 1.1, chunks=63, text=DIGITS)
    print(f"숫자 속도 1.1: 시작 {started:.2f}초, 끊김 {gaps}번")
    assert gaps <= 1  # 두 번 세기 전에는 3번. 마지막 1번은 남는다(0번은 아직 아님)


@pytest.mark.asyncio
async def test_mood_is_sent_with_its_recording(server):
    server.endless = False
    client = VoxCPM(server.url, FAST)
    await client.synthesize("응", Voice("v", "브이", "", "ko", "low.wav", "낮은 말", mood="low"))
    assert server.bodies == [{"text": "응", "ref_audio": "low.wav", "ref_text": "낮은 말", "mood": "low"}]
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("mood", "length", "frames"), [(None, 2, 25), ("low", 2, 40), ("low", 100, 60)])
async def test_mood_voice_buffers_longer_before_starting(server, mood, length, frames):
    server.delay = 0.02
    client = VoxCPM(server.url, StreamTiming())
    stream = await client.synthesize("가" * length, Voice("v", "브이", "", "ko", VOICE.ref_audio, "대사", mood=mood))
    count = 0
    while stream.read() != SILENCE:
        count += 1
    assert frames <= count < frames + 16
    stream.cleanup()
    await client.close()
