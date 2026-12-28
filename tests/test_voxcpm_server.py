"""VoxCPM2 서버를 가짜 합성기로 확인한다. torch 와 GPU 없이 실행된다."""

import asyncio
import json
import subprocess
import sys
import threading
import time
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import ClientPayloadError, ClientSession, web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import voxcpm_server  # noqa: E402

CHUNK = b"\x01\x00" * 7680


class FakeSynth:
    def __init__(self):
        self.calls = []
        self.ref_texts = []
        self.moods = []
        self.chunk = CHUNK
        self.count = 3
        self.delay = 0.0
        self.fail_at = None  # 이 순번의 청크에서 실패
        self.active = self.peak = self.produced = 0
        self.closed = []  # 생성기가 닫힌 스레드 이름

    def __call__(self, request):
        self.calls.append((request.text, request.ref_audio))
        self.ref_texts.append(request.ref_text)
        self.moods.append(request.mood)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            for index in range(self.count):
                time.sleep(self.delay)
                if index == self.fail_at:
                    raise RuntimeError("합성 실패")
                self.produced += 1
                yield self.chunk
        finally:
            self.active -= 1
            self.closed.append(threading.current_thread().name)


@pytest_asyncio.fixture
async def server(tmp_path):
    voices = tmp_path / "voices"
    voices.mkdir()
    ref = voices / "ref.wav"
    ref.write_bytes(b"wav")
    synth = FakeSynth()
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fake")
    runner = web.AppRunner(voxcpm_server.make_app(synth, worker, voices), shutdown_timeout=0.1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    async with ClientSession() as session:

        def post(text="안녕", ref_audio=str(ref), **kwargs):
            kwargs.setdefault("json", {"text": text, "ref_audio": ref_audio})
            return session.post(f"{url}/tts", **kwargs)

        post.url, post.session, post.synth, post.ref, post.tmp = url, session, synth, ref, tmp_path
        yield post
    await runner.cleanup()
    worker.shutdown()


@pytest.mark.asyncio
async def test_health(server):
    async with server.session.get(f"{server.url}/health") as response:
        assert response.status == 200
        assert await response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_streams_pcm(server):
    async with server(text="(웃음) 안녕\n회식(7시)에") as response:
        assert response.status == 200
        assert response.headers["X-Sample-Rate"] == "48000"
        assert response.headers["Content-Type"] == "application/octet-stream"
        assert response.headers["Transfer-Encoding"] == "chunked"
        assert await response.read() == CHUNK * 3
    assert server.synth.calls == [("웃음 안녕 회식 7시 에", server.ref.resolve())]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "   ", "()", "（[{}]）!?"])
async def test_rejects_text_without_letters(server, text):
    async with server(text=text) as response:
        assert response.status == 400
        assert (await response.json())["error"] == "읽을 글자가 없습니다."
    assert server.synth.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["outside.wav", "voices/missing.wav", "voices/../outside.wav", "voices", "voices/a\0b"])
async def test_rejects_bad_ref_audio(server, name):
    (server.tmp / "outside.wav").write_bytes(b"wav")
    async with server(ref_audio=f"{server.tmp}/{name}") as response:
        assert response.status == 400
        assert "참조 녹음" in (await response.json())["error"]
    assert server.synth.calls == []


@pytest.mark.asyncio
async def test_rejects_relative_ref_audio(server):
    async with server(ref_audio="voices/ref.wav") as response:
        assert response.status == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("data", ["{", "[1]", json.dumps({"text": 1, "ref_audio": "a"}), json.dumps({"text": "가"})])
async def test_rejects_bad_json(server, data):
    async with server(json=None, data=data, headers={"Content-Type": "application/json"}) as response:
        assert response.status == 400
        assert (await response.json())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_at, count", [(0, 3), (None, 0)])
async def test_failure_before_first_chunk_is_500(server, fail_at, count):
    server.synth.fail_at, server.synth.count = fail_at, count
    async with server() as response:
        assert response.status == 500
        assert (await response.json())["error"]


@pytest.mark.asyncio
async def test_failure_midway_breaks_the_stream(server):
    server.synth.fail_at, server.synth.delay = 2, 0.05
    received = bytearray()
    async with server() as response:
        assert response.status == 200
        with pytest.raises(ClientPayloadError):
            async for data in response.content.iter_any():
                received.extend(data)
    assert received == CHUNK * 2


@pytest.mark.asyncio
async def test_disconnect_stops_generation(server):
    server.synth.count, server.synth.delay = 500, 0.02
    response = await server()
    await response.content.readexactly(len(CHUNK) * 3)
    response.close()
    for _ in range(100):
        if server.synth.closed:
            break
        await asyncio.sleep(0.02)
    assert server.synth.closed and server.synth.closed[0].startswith("fake")
    assert server.synth.produced < 100

    server.synth.count = 1
    async with server() as response:
        assert await response.read() == CHUNK


@pytest.mark.asyncio
async def test_disconnect_while_waiting_skips_synthesis(server):
    server.synth.count, server.synth.delay = 20, 0.02
    async with server(text="첫째") as first:
        waiting = asyncio.create_task(server(text="둘째").__aenter__())
        await asyncio.sleep(0.1)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        assert len(await first.read()) == len(CHUNK) * 20
    server.synth.count = 1
    async with server(text="셋째") as third:
        assert await third.read() == CHUNK
    assert [text for text, _ in server.synth.calls] == ["첫째", "셋째"]


@pytest.mark.asyncio
async def test_one_synthesis_at_a_time(server):
    server.synth.delay = 0.02

    async def fetch():
        async with server() as response:
            return await response.read()

    assert await asyncio.gather(fetch(), fetch()) == [CHUNK * 3] * 2
    assert server.synth.peak == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("text, extra, expected", [
    ("가나다라마", {"ref_text": "대사"}, "대사"),
    ("가나다라마바", {"ref_text": "대사"}, None),
    ("가, 나! 다? 라... 마~", {"ref_text": "(속삭이며) 대사\n둘"}, "속삭이며 대사 둘"),
    ("12345", {"ref_text": "대사"}, "대사"),
    ("123456", {"ref_text": "대사"}, None),
    ("네", {}, None),
    ("네", {"ref_text": ""}, None),
])
async def test_short_text_uses_ref_text(server, text, extra, expected):
    async with server(json={"text": text, "ref_audio": str(server.ref), **extra}) as response:
        assert response.status == 200
        await response.read()
    assert server.synth.ref_texts == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("ref_text", [None, 1, ["대사"]])
async def test_rejects_non_string_ref_text(server, ref_text):
    async with server(json={"text": "네", "ref_audio": str(server.ref), "ref_text": ref_text}) as response:
        assert response.status == 400
        assert "ref_text" in (await response.json())["error"]
    assert server.synth.calls == []


def test_prompt_cache_keeps_modes_apart(tmp_path):
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"wav")
    built = []

    def build(**kwargs):
        built.append(kwargs)
        return kwargs

    prompts = voxcpm_server.cached_prompts(build)
    plain = {"reference_wav_path": str(ref)}
    scripted = {**plain, "prompt_text": "대사", "prompt_wav_path": str(ref)}
    assert [prompts(ref, None), prompts(ref, "대사"), prompts(ref, None), prompts(ref, "대사")] == [plain, scripted] * 2
    assert built == [plain, scripted]
    assert prompts(ref, "다른 대사")["prompt_text"] == "다른 대사"


@pytest.mark.parametrize("text, steps", [
    ("가", 12),  # 1.85초
    ("가, 나!", 14),  # 2.2초
    ("가" * 200, 447),  # 71.5초
    ("010-1234-5678", 58),  # 숫자 11개를 두 번 세어 9.2초
])
def test_length_limit(text, steps):
    assert voxcpm_server.max_steps(text) == steps


@pytest.mark.parametrize("value", [r"\\host\share\a.wav", "//host/share/a.wav", r"\\?\UNC\host\share\a.wav"])
def test_unc_is_rejected_before_file_system(tmp_path, monkeypatch, value):
    touched = []
    real = Path.resolve

    def resolve(self, *args, **kwargs):
        if "host" in str(self):
            touched.append(str(self))
            return self  # 실제 네트워크에는 접근하지 않는다
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(ValueError, match="voices 폴더 안"):
        voxcpm_server.resolve_ref_audio(value, tmp_path)
    assert touched == []


@pytest.mark.asyncio
@pytest.mark.parametrize("headers, status", [
    ({"Content-Type": "text/plain"}, 400),
    ({"Content-Type": "application/x-www-form-urlencoded"}, 400),
    ({"Content-Type": "application/json", "Origin": "http://example.com"}, 403),
    ({"Content-Type": "application/json", "Origin": "null"}, 403),
    ({"Content-Type": "application/json", "Host": "example.com:9881"}, 403),
])
async def test_rejects_requests_from_other_sites(server, headers, status):
    data = json.dumps({"text": "안녕", "ref_audio": str(server.ref)})
    async with server(json=None, data=data, headers=headers) as response:
        assert response.status == status
    assert server.synth.calls == []


@pytest.mark.asyncio
async def test_accepts_localhost_host(server):
    headers = {"Host": "localhost:9881", "Content-Type": "application/json; charset=utf-8"}
    async with server(headers=headers) as response:
        assert response.status == 200
        await response.read()


@pytest.mark.parametrize("text, expected", [
    ("</s>안녕<|im_end|>", "/s 안녕 |im_end|"),
    ("「속삭여」《크게》〈작게〉 안녕", "속삭여 크게 작게 안녕"),
    ("<>", ""),
])
def test_removes_brackets_and_token_marks(text, expected):
    assert voxcpm_server.clean_text(text) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("length, status", [(500, 200), (501, 400)])
async def test_text_length_limit(server, length, status):
    async with server(text="가" * length) as response:
        assert response.status == status
        await response.read()


@pytest.mark.asyncio
async def test_failed_generators_are_closed_on_the_worker_thread(tmp_path, monkeypatch):
    monkeypatch.setattr(voxcpm_server.log, "exception", lambda *args: None)  # 테스트 로그 수집기가 예외를 붙잡지 않게
    closed = []

    def inner():
        try:
            yield CHUNK
            yield CHUNK
        finally:
            closed.append(threading.current_thread().name)

    def synth(request):
        chunks = inner()
        yield next(chunks)
        raise RuntimeError("합성 실패")

    (tmp_path / "ref.wav").write_bytes(b"wav")
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fake")
    runner = web.AppRunner(voxcpm_server.make_app(synth, worker, tmp_path), shutdown_timeout=0.1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    url = f"http://127.0.0.1:{runner.addresses[0][1]}/tts"
    async with ClientSession() as session:
        async with session.post(url, json={"text": "안녕", "ref_audio": str(tmp_path / "ref.wav")}) as response:
            with pytest.raises(ClientPayloadError):
                await response.read()
    worker.shutdown()
    await runner.cleanup()
    assert closed and closed[0].startswith("fake")


@pytest.mark.parametrize("text, expected", [
    ("010-1234-5678로 전화해 줘", "공일공, 일이삼사, 오육칠팔로 전화해 줘"),
    ("010 1234 5678", "공일공, 일이삼사, 오육칠팔"),
    ("02-123-4567", "공이, 일이삼, 사오육칠"),
    ("1588-1234야", "일오팔팔, 일이삼사야"),
    ("2026-12-28에 만나", "이천이십육년 십이월 이십팔일에 만나"),
    ("2026-06-01일", "이천이십육년 유월 일일"),
    ("2010-10-10", "이천십년 시월 십일"),
    ("회비는 15,000원이래", "회비는 만오천 원이래"),
    ("1,000원", "천 원"),
    ("110,000 원", "십일만 원"),
    ("100,010,000원", "일억일만 원"),
    ("1,234,567원", "백이십삼만사천오백육십칠 원"),
    *[(text, text) for text in (
        "점수는 3-1이야", "3명이 9시에", "1:1 하자", "원주율은 3.14", "1.5,000원", "15,00원", "0,000원", "010-1234", "1990-2000년",
        "2026-13-40", "123-010-1234-5678", "010-1234-5678-9", "1 000 000",
    )],
])
def test_reads_numbers(text, expected):
    assert voxcpm_server.read_numbers(text) == expected


@pytest.mark.asyncio
async def test_short_and_length_use_the_spoken_text(server):
    async with server(json={"text": "1588-1234", "ref_audio": str(server.ref), "ref_text": "대사"}) as response:
        await response.read()
    assert server.synth.calls[0][0] == "일오팔팔, 일이삼사"
    assert server.synth.ref_texts == [None]  # 풀어 쓰면 8자라 짧은 말이 아니다


@pytest.mark.parametrize("text", [
    "1592-1598년", "1500-2000원", "1600-1700 원", "1800-2000년", "1588-1234명",
    "계좌 110 010 1234 5678", "좌표 001 200 300",
])
def test_leaves_ranges_and_other_numbers(text):
    assert voxcpm_server.read_numbers(text) == text


@pytest.mark.parametrize("text, expected", [
    ("1544-1234번", "일오사사, 일이삼사번"),
    ("010-1234-5678/010-2222-3333", "공일공, 일이삼사, 오육칠팔/공일공, 이이이이, 삼삼삼삼"),
    ("010-1234-5678 010-2222-3333", "공일공, 일이삼사, 오육칠팔 공일공, 이이이이, 삼삼삼삼"),
    ("2026-12-28일정", "이천이십육년 십이월 이십팔일일정"),
    ("2026-12-28일요일", "이천이십육년 십이월 이십팔일일요일"),
    ("2026-12-28일에", "이천이십육년 십이월 이십팔일에"),
])
def test_reads_numbers_at_boundaries(text, expected):
    assert voxcpm_server.read_numbers(text) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("length, status", [(500, 200), (501, 400)])
async def test_ref_text_length_limit(server, length, status):
    async with server(json={"text": "네", "ref_audio": str(server.ref), "ref_text": "가" * length}) as response:
        assert response.status == status
        await response.read()


@pytest.mark.skipif(sys.platform != "win32", reason="윈도우 전용")
def test_raises_own_priority():
    # pytest 프로세스의 우선순위는 바꾸지 않도록 별도 프로세스에서 확인한다
    code = """
import ctypes, sys
from ctypes import wintypes
sys.path.insert(0, sys.argv[1])
import voxcpm_server
voxcpm_server.raise_priority()
kernel32 = ctypes.WinDLL("kernel32")
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
print(kernel32.GetPriorityClass(kernel32.GetCurrentProcess()))
"""
    tools = str(Path(voxcpm_server.__file__).parent)
    result = subprocess.run([sys.executable, "-c", code, tools], capture_output=True, text=True, check=True)
    assert int(result.stdout) == 0x8000


@pytest.mark.skipif(sys.platform != "win32", reason="윈도우 전용")
@pytest.mark.parametrize("failure", [OSError("없음"), None])
def test_priority_failure_only_warns(monkeypatch, caplog, failure):
    class Function:
        def __call__(self, *args):
            return 0  # 실패

    class Kernel32:
        GetCurrentProcess, SetPriorityClass = Function(), Function()

    def load(*args, **kwargs):
        if failure:
            raise failure
        return Kernel32()

    monkeypatch.setattr("ctypes.WinDLL", load)
    voxcpm_server.raise_priority()
    assert "우선순위" in caplog.text


@pytest.mark.parametrize("text, expected", [
    ("1588-1234 만나서", "일오팔팔, 일이삼사 만나서"),
    ("1588-1234 원래", "일오팔팔, 일이삼사 원래"),
    ("1588-1234 점심에", "일오팔팔, 일이삼사 점심에"),
    ("1588-1234 개통", "일오팔팔, 일이삼사 개통"),
    ("14:00 010-1234-5678", "14:00 공일공, 일이삼사, 오육칠팔"),
    ("방 3 010-1234-5678", "방 3 공일공, 일이삼사, 오육칠팔"),
    ("3 1588-1234", "3 일오팔팔, 일이삼사"),
    ("010 1234 5678 010 2222 3333", "공일공, 일이삼사, 오육칠팔 공일공, 이이이이, 삼삼삼삼"),
])
def test_reads_numbers_followed_or_preceded_by_other_words(text, expected):
    assert voxcpm_server.read_numbers(text) == expected


@pytest.mark.parametrize("text", [
    "1588-1600 원", "1800-2000년에", "1588-1234원이래", "3333-01-1234567", "방 3 010 1234 5678",
])
def test_still_leaves_these(text):
    assert voxcpm_server.read_numbers(text) == text


@pytest.mark.parametrize("text, expected", [
    ("연봉이 1,500만원 올랐대", "연봉이 천오백만원 올랐대"),
    ("3,000명", "삼천명"),
    ("조회수 12,000회", "조회수 만이천회"),
    ("15,000개", "만오천개"),
    ("2,000,000", "이백만"),
    ("10,000~20,000원", "만~이만 원"),
    ("15,000.", "만오천."),
    ("15,000, 그리고", "만오천, 그리고"),
    *[(text, text) for text in (
        "1,234.56", "12,34,567", "1,2,3", "3, 4", "$1,000", "₩ 15,000", "€1,000", "£1,000", "¥1,000", "1,000,5",
    )],
])
def test_reads_comma_numbers(text, expected):
    assert voxcpm_server.read_numbers(text) == expected


def tone(ms, amp=10000):
    """세기가 amp 인 ms 길이의 소리(48kHz s16le). amp 0 은 무음."""
    return array("h", [amp, -amp] * (ms * 24)).tobytes()


def limit(audio, text="가나다. 라마바", mood="normal", size=15360):
    limiter = voxcpm_server.PauseLimiter(text, mood)
    out = [limiter.feed(audio[start : start + size]) for start in range(0, len(audio), size)]
    return b"".join(out) + limiter.flush()


def milliseconds(audio):
    return len(audio) / 96


WORD = tone(540)  # 세 글자를 말하는 길이


@pytest.mark.parametrize("text, mood, kept", [
    ("가나다. 라마바", "normal", 430),
    ("가나다! 라마바", "normal", 430),
    ("가나다? 라마바", "normal", 470),
    ("가나다?! 라마바", "normal", 470),
    ("가나다, 라마바", "normal", 260),
    ("가나다~ 라마바", "normal", 430),
    ("가나다 라마바", "normal", 430),  # 부호가 없으면 덜 자른다
    ("가나다라마바사아자차카타파하, 끝", "normal", 430),  # 먼 부호는 쓰지 않는다
    ("가나다. 라마바", "bright", 340),
    ("가나다. 라마바", "low", 600),
])
def test_long_pause_is_shortened(text, mood, kept):
    out = limit(WORD + tone(1500, 0) + WORD, text, mood)
    assert out == WORD + tone(kept, 0) + WORD


@pytest.mark.parametrize("audio", [
    WORD + tone(200, 0) + WORD,  # 허용 길이보다 짧은 쉼은 늘리지 않는다
    tone(2000, 0) + WORD,  # 첫 소리 전
    tone(2000, 20) + WORD,  # 첫 소리 전의 잡음
    WORD + tone(400, 0) + WORD + tone(5, 300),
])
def test_audio_without_long_pause_is_unchanged(audio):
    assert limit(audio) == audio


@pytest.mark.parametrize("size", [2, 962, 1000, 15360, 10**7])
def test_chunk_boundaries_do_not_matter(size):
    audio = WORD + tone(1300, 0) + tone(100, 800) + tone(700, 20) + WORD + tone(3, 500)
    assert limit(audio, size=size) == limit(audio, size=10**7)


def test_only_long_pause_holds_back_little_audio():
    limiter = voxcpm_server.PauseLimiter("가나다. 라마바", "normal")
    out = limiter.feed(WORD)
    assert out == WORD  # 첫 소리를 늦추지 않는다
    out += limiter.feed(tone(2000, 0))
    assert milliseconds(out) == 540 + 330  # 꼬리 100ms 만 붙잡아 둔다


def test_soft_onset_before_speech_is_kept():
    onset = tone(80, 200)  # -30dB 아래에서 시작하는 첫소리
    out = limit(WORD + tone(1000, 0) + onset + WORD)
    assert out.endswith(onset + WORD)
    assert milliseconds(out) == 540 + 430 + 540


def test_joint_is_smoothed():
    out = array("h", limit(WORD + tone(1000, 200) + tone(1000, 0) + WORD))
    joint = out[(540 + 330) * 48 : (540 + 340) * 48]
    assert abs(joint[0]) == 200 and abs(joint[-1]) == 0 and 0 < abs(joint[240]) < 200


def test_breath_is_kept_and_does_not_split_the_pause():
    breath = tone(100, 800)
    out = limit(WORD + tone(500, 0) + breath + tone(500, 0) + WORD, "가나다, 라마바")
    # 앞 쉼 260ms 를 다 썼으므로 숨 뒤에는 여운 50ms 와 꼬리 100ms 만 남는다
    assert out == WORD + tone(260, 0) + breath + tone(150, 0) + WORD


@pytest.mark.parametrize("sound", [tone(150), tone(300, 800)])
def test_word_between_pauses_is_not_a_breath(sound):
    out = limit(WORD + tone(800, 0) + sound + tone(800, 0) + WORD, "가나다 라 마바사")
    assert out == WORD + tone(430, 0) + sound + tone(430, 0) + WORD


def test_brief_closures_do_not_use_up_punctuation():
    syllables = (tone(100) + tone(80, 0)) * 3
    out = limit(syllables + tone(1500, 0) + WORD, "가나다, 라마바")
    assert out == syllables + tone(260 - 80, 0) + WORD  # 마지막 막힘 80ms 도 같은 쉼이다


def test_passed_punctuation_is_not_reused():
    out = limit(WORD + tone(800, 0) + tone(300) + tone(800, 0) + WORD, "가나다, 라마바사아자")
    assert out == WORD + tone(260, 0) + tone(300) + tone(430, 0) + WORD


def test_trailing_silence_is_not_lengthened():
    assert limit(WORD + tone(2000, 0)) == WORD + tone(430, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("mood", ["happy", "", "Bright", None, 1, ["bright"]])
async def test_rejects_unknown_mood(server, mood):
    async with server(json={"text": "네", "ref_audio": str(server.ref), "ref_text": "대사", "mood": mood}) as response:
        assert response.status == 400
        assert "mood" in (await response.json())["error"]
    assert server.synth.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{}, {"ref_text": ""}, {"ref_text": "()"}])
async def test_mood_requires_ref_text(server, extra):
    async with server(json={"text": "네", "ref_audio": str(server.ref), "mood": "low", **extra}) as response:
        assert response.status == 400
        assert "ref_text" in (await response.json())["error"]
    assert server.synth.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mood", ["bright", "normal", "low"])
async def test_mood_always_uses_ref_text(server, mood):
    body = {"text": "가나다라마바사", "ref_audio": str(server.ref), "ref_text": "(웃으며) 대사", "mood": mood}
    async with server(json=body) as response:
        assert response.status == 200
        await response.read()
    assert server.synth.ref_texts == ["웃으며 대사"]
    assert server.synth.moods == [mood]


@pytest.mark.asyncio
async def test_only_mood_requests_shorten_pauses(server):
    server.synth.chunk = WORD + tone(1500, 0) + WORD
    server.synth.count = 1
    body = {"text": "가나다. 라마바", "ref_audio": str(server.ref), "ref_text": "대사"}
    async with server(json=body) as response:
        assert await response.read() == server.synth.chunk
    async with server(json={**body, "mood": "normal"}) as response:
        assert await response.read() == WORD + tone(430, 0) + WORD
    assert server.synth.moods == [None, "normal"]


@pytest.mark.parametrize("before", [b"", tone(1000, 0)])
@pytest.mark.parametrize("gap", [0, 1500])
def test_click_does_not_silence_quiet_speech(before, gap):
    audio = before + tone(10, 32000) + tone(gap, 0) + tone(2000, 800)
    assert limit(audio) == audio


def test_click_inside_speech_does_not_raise_the_peak():
    audio = tone(540, 800) + tone(10, 32000) + tone(2000, 800)
    assert limit(audio) == audio


@pytest.mark.parametrize("text, plain, with_mood", [
    ("네", 12, 12),
    ("네?", 12, 12),  # 글 끝의 부호는 세지 않는다
    ("가, 나!", 14, 20),
    ("가?! 나", 14, 20),  # 이어진 부호는 쉼 하나
    ("음, 그러니까, 내 말은, 그냥 좀 쉬자고. 응? 알겠지?", 49, 80),  # 쉼 5개에 5초를 더한다
])
def test_mood_adds_a_second_per_pause_to_the_length_limit(text, plain, with_mood):
    assert voxcpm_server.max_steps(text) == plain
    assert voxcpm_server.max_steps(text, "low") == with_mood


class FakeTorch:
    """난수 상태를 숫자 하나로 흉내 낸다."""

    def __init__(self):
        self.state = 123
        self.random = self

    def manual_seed(self, seed):
        self.state = seed

    @contextmanager
    def fork_rng(self):
        saved = self.state
        try:
            yield
        finally:
            self.state = saved


def noise(torch):
    while True:
        torch.state += 1
        yield torch.state


@pytest.mark.parametrize("end", ["exhaust", "close", "error"])
def test_fixed_seed_is_undone_afterwards(end):
    torch = FakeTorch()

    def chunks():
        source = noise(torch)
        yield next(source)
        yield next(source)
        if end == "error":
            raise RuntimeError("합성 실패")

    seeded = voxcpm_server.with_mood_seed(torch, chunks())
    assert [next(seeded), next(seeded)] == [9, 10]  # 씨앗값 8 다음의 난수
    if end == "close":
        seeded.close()
    elif end == "error":
        with pytest.raises(RuntimeError):
            next(seeded)
    else:
        assert list(seeded) == []
    assert torch.state == 123


def test_decimal_point_is_not_a_pause():
    assert voxcpm_server._pause_marks("키가 3.5센티 컸어. 좋아") == [(8, voxcpm_server.END_PAUSE)]


def test_extra_length_for_pauses_is_limited():
    extra = (voxcpm_server.max_steps("가," * 100, "low") - voxcpm_server.max_steps("가," * 100)) * voxcpm_server.SECONDS_PER_STEP
    assert extra == pytest.approx(8, abs=0.2)
