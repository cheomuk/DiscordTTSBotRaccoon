"""실제 aiohttp 가짜 서버로 엔진 클라이언트를 확인한다."""

import asyncio

import pytest
from aiohttp import web

from raccoon.engine import Engine, EngineError, EngineSettings, EngineUnavailable
from raccoon.voices import Voice

from .conftest import make_wav

A = Voice("a", "가", "", "ko", "C:/a.wav", "대사", 1.2, "a.ckpt", "a.pth")
B = Voice("b", "나", "", "ko", "C:/b.wav", "대사")


class FakeEngine:
    def __init__(self):
        self.calls = []
        self.bodies = []
        self.fail = set()  # 다음 한 번 실패시킬 경로
        self.audio = make_wav()
        self.active = self.peak = 0
        self.runner = None
        self.port = 0

    async def start(self):
        app = web.Application()
        app.router.add_get("/set_{kind}_weights", self.weights)
        app.router.add_post("/tts", self.tts)
        self.runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", self.port)
        await site.start()
        self.port = self.runner.addresses[0][1]

    async def stop(self):
        await self.runner.cleanup()

    def failure(self, path):
        if path not in self.fail:
            return None
        self.fail.discard(path)
        return web.json_response({"message": "실패", "Exception": "x"}, status=400)

    async def weights(self, request):
        self.calls.append((request.match_info["kind"], request.query["weights_path"]))
        return self.failure(request.path) or web.json_response({"message": "success"})

    async def tts(self, request):
        self.active += 1
        self.peak = max(self.peak, self.active)
        body = await request.json()
        self.bodies.append(body)
        self.calls.append(("tts", body["ref_audio_path"]))
        await asyncio.sleep(0.02)
        self.active -= 1
        return self.failure("/tts") or web.Response(body=self.audio, content_type="audio/wav")

    def weight_calls(self):
        return [call for call in self.calls if call[0] != "tts"]


@pytest.fixture
def fake():
    return FakeEngine()


def client(fake):
    return Engine(EngineSettings(f"http://127.0.0.1:{fake.port}", "base.ckpt", "base.pth", timeout=5))


@pytest.mark.asyncio
async def test_weights_change_only_when_needed(fake):
    await fake.start()
    engine = client(fake)
    try:
        assert await engine.synthesize("하나", A) == fake.audio
        await engine.synthesize("둘", A)
        assert fake.weight_calls() == [("gpt", "a.ckpt"), ("sovits", "a.pth")]
        await engine.synthesize("셋", B)
        assert fake.weight_calls()[2:] == [("gpt", "base.ckpt"), ("sovits", "base.pth")]
        assert fake.bodies[0]["speed_factor"] == 1.2
        assert fake.bodies[0]["media_type"] == "wav"
        assert fake.bodies[0]["streaming_mode"] is False
    finally:
        await engine.close()
        await fake.stop()


@pytest.mark.asyncio
async def test_concurrent_requests_are_serialized(fake):
    await fake.start()
    engine = client(fake)
    try:
        await asyncio.gather(*(engine.synthesize("글", voice) for voice in (A, B, A, B)))
        assert fake.peak == 1
        # 합성 직전의 가중치가 항상 그 목소리의 것이어야 한다
        loaded = {}
        for kind, value in fake.calls:
            if kind == "tts":
                expected = ("a.ckpt", "a.pth") if value == A.ref_audio else ("base.ckpt", "base.pth")
                assert (loaded["gpt"], loaded["sovits"]) == expected
            else:
                loaded[kind] = value
    finally:
        await engine.close()
        await fake.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "resent"), [
    ("/set_gpt_weights", ["gpt", "sovits"]),
    ("/set_sovits_weights", ["gpt", "sovits"]),  # 교체가 중간에 실패하면 둘 다 다시 설정
    ("/tts", ["gpt", "sovits"]),
])
async def test_failure_resets_cached_weights(fake, path, resent):
    await fake.start()
    engine = client(fake)
    try:
        fake.fail.add(path)
        with pytest.raises(EngineError):
            await engine.synthesize("글", A)
        fake.calls.clear()
        await engine.synthesize("글", A)
        assert [kind for kind, _ in fake.weight_calls()] == resent
    finally:
        await engine.close()
        await fake.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("audio", [make_wav(b"\x00\x00"), b"not a wav"])
async def test_silent_or_broken_audio_is_an_error(fake, audio):
    await fake.start()
    engine = client(fake)
    try:
        fake.audio = audio
        with pytest.raises(EngineError):
            await engine.synthesize("글", A)
    finally:
        await engine.close()
        await fake.stop()


@pytest.mark.asyncio
async def test_restart_while_idle_resends_weights(fake):
    await fake.start()
    engine = client(fake)
    try:
        await engine.synthesize("글", A)
        await fake.stop()
        await fake.start()  # 같은 포트, 그사이 요청 없음
        await asyncio.sleep(0.1)
        fake.calls.clear()
        await engine.synthesize("글", A)
        assert [kind for kind, _ in fake.weight_calls()] == ["gpt", "sovits"]
    finally:
        await engine.close()
        await fake.stop()


@pytest.mark.asyncio
async def test_engine_down_then_up(fake):
    await fake.start()
    await fake.stop()
    engine = client(fake)
    try:
        with pytest.raises(EngineUnavailable):
            await engine.synthesize("글", A)
        await fake.start()
        assert await engine.synthesize("글", A) == fake.audio
    finally:
        await engine.close()
        await fake.stop()
