"""디스코드에 접속하지 않고 확인할 수 있는 부분."""

import asyncio
import os
import subprocess
import sys
from types import SimpleNamespace as NS

import discord
import pytest

from raccoon.bot import RaccoonBot, Session, error_notice, is_alone, read_text, should_read
from raccoon.config import ROOT, Config, ConfigError, load_config
from raccoon.engine import EngineUnavailable
from raccoon.voices import Recording, Voice


def message(**changes):
    values = {
        "author": NS(bot=False, voice=NS(channel=NS(id=5))),
        "webhook_id": None,
        "type": discord.MessageType.default,
        "channel": NS(id=10),
    }
    values.update(changes)
    return NS(**values)


def test_should_read():
    room = NS(id=5)
    assert should_read(message(), 10, room)
    assert not should_read(message(author=NS(bot=True, voice=NS(channel=room))), 10, room)
    assert not should_read(message(webhook_id=1), 10, room)
    assert not should_read(message(type=discord.MessageType.pins_add), 10, room)
    assert not should_read(message(channel=NS(id=11)), 10, room)
    assert not should_read(message(author=NS(bot=False, voice=None)), 10, room)
    assert not should_read(message(), 10, NS(id=6))


def test_is_alone():
    members = {1: NS(bot=True), 2: NS(bot=True), 3: NS(bot=False)}
    guild = NS(get_member=members.get)
    assert is_alone(NS(voice_states={1: 0, 2: 0}), guild, 1)
    assert not is_alone(NS(voice_states={1: 0, 3: 0}), guild, 1)
    assert not is_alone(NS(voice_states={1: 0, 4: 0}), guild, 1)


@pytest.mark.asyncio
async def test_commands_and_voice_fallback(tmp_path):
    voices = {key: Voice(key, key, "", "ko", "ref", "대사") for key in ("a", "b", "c")}
    config = Config(token="x", default_voice="b", settings_path=tmp_path / "s.json")
    bot = RaccoonBot(config, voices)
    assert {command.name for command in bot.tree.get_commands()} == {"join", "leave", "voice", "voices", "say", "skip"}
    assert bot.voice_for(1, 2).id == "b"
    await bot.settings.set_voice(1, 2, "c")
    assert bot.voice_for(1, 2).id == "c"
    await bot.settings.set_voice(1, 2, "deleted")
    assert bot.voice_for(1, 2).id == "b"
    await bot.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("voice_client", "kept"), [(NS(is_connected=lambda: False), True), (None, False)])
async def test_own_voice_leave_distinguishes_reconnect_from_kick(tmp_path, monkeypatch, voice_client, kept):
    monkeypatch.setattr("raccoon.bot.KICK_CHECK_DELAY", 0)
    monkeypatch.setattr(RaccoonBot, "user", NS(id=1))
    bot = RaccoonBot(Config(token="x", settings_path=tmp_path / "s.json"), {})
    bot.sessions[7] = Session(channel_id=10)
    member = NS(id=1, guild=NS(id=7, voice_client=voice_client))
    await bot.on_voice_state_update(member, NS(), NS(channel=None))
    assert (7 in bot.sessions) is kept
    bot.sessions.clear()
    await bot.close()


class FakeChannel:
    def __init__(self, guild):
        self.id = 5
        self.guild = guild
        self.voice_states = {1: 0, 2: 0}

    def permissions_for(self, member):
        return NS(connect=True, speak=True)

    async def connect(self, *, self_deaf):
        channel = self

        async def disconnect(*, force):
            channel.guild.voice_client = None

        self.guild.voice_client = NS(channel=self, is_connected=lambda: True, disconnect=disconnect)


class Replies:
    def __init__(self):
        self.sent = []

    async def send_message(self, content, *, ephemeral=False):
        self.sent.append(content)

    async def send(self, content):
        self.sent.append(content)

    async def defer(self, **kwargs):
        pass


@pytest.mark.asyncio
async def test_command_bodies_and_message_reading(tmp_path, monkeypatch):
    """가짜 객체로 /join 부터 /leave 까지 명령 본문과 on_message 를 실행한다."""
    monkeypatch.setattr(RaccoonBot, "user", NS(id=1))
    spoken = []

    async def synthesize(text, voice):
        spoken.append((text, voice.id))
        raise EngineUnavailable("꺼짐")

    notices = []

    async def send_notice(content):
        notices.append(content)

    voices = {key: Voice(key, f"이름{key}", "", "ko", "ref", "대사", engine="gpt-sovits") for key in ("a", "b")}
    bot = RaccoonBot(Config(token="x", settings_path=tmp_path / "s.json"), voices)
    monkeypatch.setattr(bot.engine, "synthesize", synthesize)
    monkeypatch.setattr(bot, "get_partial_messageable", lambda channel_id: NS(send=send_notice))

    friend = NS(id=3, bot=False, display_name="친구", name="friend")
    guild = NS(
        id=7, voice_client=None, me=NS(), get_member=lambda i: friend if i == 3 else None,
        get_role=lambda i: None, get_channel_or_thread=lambda i: None,
    )
    channel = FakeChannel(guild)
    user = NS(id=2, bot=False, voice=NS(channel=channel))
    replies = Replies()
    interaction = NS(guild=guild, guild_id=7, channel_id=10, user=user, response=replies, followup=replies)

    async def run(name, *args):
        await bot.tree.get_command(name).callback(interaction, *args)
        return replies.sent[-1]

    assert "join" in await run("say", "아직")
    assert "들어왔어요" in await run("join")
    assert "그런 목소리는 없어요" in await run("voice", "zzz")
    assert "이름b" in await run("voice", "b")
    assert "(현재 선택)" in await run("voices")
    autocomplete = bot.tree.get_command("voice")._params["character"].autocomplete
    assert [choice.value for choice in await autocomplete(interaction, "이름b")] == ["b"]
    assert "지금 읽는 문장이 없어요" in await run("skip")
    assert "넣었어요" in await run("say", "<@3> 안녕")
    await bot.on_message(NS(
        guild=guild, author=user, webhook_id=None, type=discord.MessageType.default,
        channel=NS(id=10), content="<@3> 하이 <#9>", mentions=[friend],
    ))
    for _ in range(50):
        await asyncio.sleep(0)
    assert spoken == [("친구 안녕", "b"), ("친구 하이", "b")]
    assert len(notices) == 1  # 같은 안내는 반복하지 않는다
    # 다른 채널에서 쓰는 중이면 옮기지 않는다
    current, session = guild.voice_client.channel, bot.sessions[7]
    current.voice_states = {1: None, 3: None}
    user.voice = NS(channel=NS(id=999))
    assert "다른 음성 채널에서 쓰고" in await run("join")
    assert guild.voice_client.channel is current and bot.sessions[7] is session
    user.voice = NS(channel=current)
    assert "나왔어요" in await run("leave")
    assert bot.sessions == {} and guild.voice_client is None
    await bot.close()


def test_config():
    with pytest.raises(ConfigError):
        load_config({})
    with pytest.raises(ConfigError):
        load_config({"DISCORD_TOKEN": "x", "RACCOON_DEV_GUILD_ID": "abc"})
    config = load_config({"DISCORD_TOKEN": "비밀토큰", "TTS_ENGINE_URL": ""})
    assert config.engine_url == "http://127.0.0.1:9880"
    assert "비밀토큰" not in repr(config)
    assert "엔진" in error_notice(EngineUnavailable("x"))


def test_missing_token_exits_with_message():
    env = {**os.environ, "DISCORD_TOKEN": "", "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(
        [sys.executable, "-m", "raccoon"], cwd=ROOT, env=env, capture_output=True, encoding="utf-8", timeout=30
    )
    assert result.returncode == 1
    assert "DISCORD_TOKEN 이 없습니다" in result.stderr


@pytest.mark.asyncio
async def test_mood_reaches_the_engine_from_messages_and_say(tmp_path, monkeypatch):
    spoken = []

    async def synthesize(text, voice):
        spoken.append((text, voice.ref_audio, voice.mood))
        raise EngineUnavailable("꺼짐", "VoxCPM2")

    async def send_notice(content):
        pass

    moods = {name: Recording(f"{name}.wav", f"{name} 대사") for name in ("bright", "normal", "low")}
    voices = {"v": Voice("v", "브이", "", "ko", "top.wav", "대사", moods=moods)}
    bot = RaccoonBot(Config(token="x", settings_path=tmp_path / "s.json"), voices)
    monkeypatch.setattr(bot.voxcpm, "synthesize", synthesize)
    monkeypatch.setattr(bot, "get_partial_messageable", lambda channel_id: NS(send=send_notice))
    guild = NS(id=7, voice_client=None, me=NS(), get_member=lambda i: None, get_role=lambda i: None,
               get_channel_or_thread=lambda i: None)
    channel = FakeChannel(guild)
    user = NS(id=2, bot=False, voice=NS(channel=channel))
    replies = Replies()
    interaction = NS(guild=guild, guild_id=7, channel_id=10, user=user, response=replies, followup=replies)

    async def run(name, *args):
        await bot.tree.get_command(name).callback(interaction, *args)
        return replies.sent[-1]

    async def write(content):
        await bot.on_message(NS(
            guild=guild, author=user, webhook_id=None, type=discord.MessageType.default,
            channel=NS(id=10), content=content, mentions=[],
        ))
        for _ in range(20):
            await asyncio.sleep(0)

    await run("join")
    await write("😢")  # 읽을 글자는 없지만 분위기는 남는다
    await write("그래")
    await write("쾌활: 좋아")
    await run("say", "또 봐")  # 바로 앞 분위기를 이어 간다
    await run("say", "안 좋음: 가자")
    assert "읽을 수 있는 글자가 없어요" in await run("say", "보통:")
    for _ in range(50):
        await asyncio.sleep(0)
    assert spoken == [
        ("그래", "low.wav", "low"),
        ("좋아", "bright.wav", "bright"),
        ("또 봐", "bright.wav", "bright"),
        ("가자", "low.wav", "low"),
    ]
    # 세션이 끝나면 기억도 지워진다
    await write("ㅠㅠ 힝")
    await run("leave")
    await run("join")
    await write("안녕")
    assert spoken[-1] == ("안녕", "normal.wav", "normal")
    await bot.close()


@pytest.mark.parametrize(("mood", "content", "expected"), [
    ("low", "망했어 ㅠㅠ 어떡해", "망했어, 어떡해"),
    ("bright", "ㅋㅋㅋ", "크크크"),  # 빼면 읽을 것이 없으면 그대로 읽는다
    (None, "망했어 ㅠㅠ 어떡해", "망했어 흑흑 어떡해"),
])
def test_laughs_are_muted_only_for_mood_voices(mood, content, expected):
    assert read_text(content, {}, Voice("v", "v", "", "ko", "ref", "대사", mood=mood)) == expected
