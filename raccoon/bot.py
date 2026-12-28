"""디스코드 이벤트와 슬래시 명령."""

import asyncio
import io
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field

import discord
from discord import app_commands

from .config import Config
from .engine import Engine, EngineError, EngineSettings, EngineTimeout, EngineUnavailable
from .mood import MoodMemory
from .player import Item, Player, PlayerHooks, play_audio
from .settings import Settings
from .text import clean_text, drop_laughs, join_digits
from .voices import Voice, with_mood
from .voxcpm import PcmStream, VoxCPM

log = logging.getLogger(__name__)

KICK_CHECK_DELAY = 5.0  # 초. discord.py 의 자체 재접속과 강제 퇴장을 구분하기 위한 대기


@dataclass
class Session:
    channel_id: int  # 읽기 채널
    player: Player | None = None
    notices: dict[str, str] = field(default_factory=dict)  # 엔진별 마지막 오류 안내 (반복 방지)
    moods: MoodMemory = field(default_factory=MoodMemory)  # 세션과 함께 지워진다


def should_read(message, channel_id: int, voice_channel) -> bool:
    """읽기 채널에 사람이 쓴 글이고, 작성자가 봇과 같은 음성 채널에 있을 때만 읽는다."""
    if message.author.bot or message.webhook_id is not None:
        return False
    if message.type not in (discord.MessageType.default, discord.MessageType.reply):
        return False
    if message.channel.id != channel_id:
        return False
    return _is_in(message.author, voice_channel)


def is_alone(voice_channel, guild, self_id: int) -> bool:
    """봇 말고 사람이 없는지. 누구인지 모르는 참가자는 사람으로 본다."""
    for user_id in voice_channel.voice_states:
        member = guild.get_member(user_id)
        if user_id != self_id and not (member and member.bot):
            return False
    return True


def error_notice(error: Exception) -> str:
    if isinstance(error, EngineUnavailable):
        return f"이 목소리의 음성 합성 엔진({error.engine_name})에 연결할 수 없습니다. 그 엔진을 켜 주세요."
    if isinstance(error, EngineTimeout):
        return f"음성 합성 엔진({error.engine_name})의 응답이 너무 늦어 읽지 못했습니다. GPU 를 쓰는 다른 프로그램이 있는지 확인해 주세요."
    if isinstance(error, EngineError):
        return "음성 합성에 실패했습니다. 자세한 내용은 봇과 엔진의 로그를 확인해 주세요."
    return "음성을 재생하지 못했습니다. 자세한 내용은 봇 로그를 확인해 주세요."


def _is_in(member, voice_channel) -> bool:
    state = getattr(member, "voice", None)
    return bool(voice_channel and state and state.channel and state.channel.id == voice_channel.id)


def read_text(content: str, names: dict[int, str], voice: Voice | None) -> str:
    """읽을 글. 분위기 목소리는 웃음·울음 글자를 읽지 않는다(그것뿐이면 그대로 읽는다)."""
    muted = clean_text(drop_laughs(content), names) if voice and voice.mood else ""
    return muted or clean_text(content, names)


def _ffmpeg_source(audio: bytes) -> discord.AudioSource:
    return discord.FFmpegPCMAudio(io.BytesIO(audio), pipe=True)


def _mention_names(guild: discord.Guild, raw: str, mentioned=()) -> dict[int, str]:
    names = {}
    for found in map(int, re.findall(r"<(?:@[!&]?|#)(\d+)>", raw)):
        target = guild.get_member(found) or guild.get_role(found) or guild.get_channel_or_thread(found)
        if target:
            names[found] = getattr(target, "display_name", target.name)
    names.update({user.id: user.display_name for user in mentioned})
    return names


class RaccoonBot(discord.Client):
    def __init__(self, config: Config, voices: dict[str, Voice]):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.config = config
        self.voices = voices
        self.settings = Settings(config.settings_path)
        self.engine = Engine(EngineSettings(config.engine_url, config.base_gpt, config.base_sovits))
        self.voxcpm = VoxCPM(config.voxcpm_url)
        self.sessions: dict[int, Session] = {}
        self._guild_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.tree = app_commands.CommandTree(self)
        _register_commands(self)

    async def setup_hook(self) -> None:
        if self.config.dev_guild_id is None:
            await self.tree.sync()
            return
        guild = discord.Object(self.config.dev_guild_id)
        self.tree.copy_global_to(guild=guild)
        try:
            await self.tree.sync(guild=guild)
        except discord.Forbidden:
            log.error("개발 서버에 명령을 등록할 권한이 없습니다. 서버 ID 와 초대 범위를 확인해 주세요.")

    async def on_ready(self) -> None:
        log.info("로그인했습니다: %s (목소리 %d개)", self.user, len(self.voices))

    async def close(self) -> None:
        for guild_id in list(self.sessions):
            await self.end_session(guild_id)
        await super().close()
        await self.engine.close()
        await self.voxcpm.close()

    def voice_for(self, guild_id: int, user_id: int) -> Voice | None:
        """고른 목소리, 기본 목소리, 첫 번째 목소리 순으로 찾는다."""
        for voice_id in (self.settings.get_voice(guild_id, user_id), self.config.default_voice):
            if voice_id in self.voices:
                return self.voices[voice_id]
        return next(iter(self.voices.values()), None)

    async def on_message(self, message: discord.Message) -> None:
        guild = message.guild
        if guild is None:
            return
        session, voice_client = self.sessions.get(guild.id), guild.voice_client
        if session is None or voice_client is None:
            return
        if not should_read(message, session.channel_id, voice_client.channel):
            return
        mood, content = session.moods.judge(message.content, (message.channel.id, message.author.id))
        voice = self.voice_for(guild.id, message.author.id)
        voice = voice and with_mood(voice, mood)
        text = read_text(content, _mention_names(guild, content, message.mentions), voice)
        if text and voice and not session.player.put(Item(text, voice)):
            log.warning("대기열이 가득 차 메시지를 건너뜁니다 (서버 %s)", guild.id)

    async def on_voice_state_update(self, member: discord.Member, before, after) -> None:
        guild = member.guild
        if member.id == self.user.id and after.channel is None:
            # discord.py 는 재접속할 때도 채널에서 잠시 빠진다. 그때는 voice_client 가 남아 있고,
            # 강제로 내보내진 경우에는 라이브러리가 voice_client 를 정리한다.
            await asyncio.sleep(KICK_CHECK_DELAY)
            async with self._guild_locks[guild.id]:
                if guild.voice_client is None:
                    await self.end_session(guild.id)
            return
        async with self._guild_locks[guild.id]:
            voice_client = guild.voice_client
            if voice_client and voice_client.is_connected() and is_alone(voice_client.channel, guild, self.user.id):
                await self._disconnect(guild)

    async def join(self, guild: discord.Guild, channel, text_channel_id: int) -> None:
        async with self._guild_locks[guild.id]:
            voice_client = guild.voice_client
            if voice_client and voice_client.is_connected():
                if voice_client.channel.id != channel.id:
                    await self.end_session(guild.id)  # 이전 채널의 대기열을 새 채널에서 읽지 않는다
                    await voice_client.move_to(channel)
            else:
                await self._disconnect(guild)
                try:
                    await channel.connect(self_deaf=True)
                except Exception:
                    await self._disconnect(guild)
                    raise
            session = self.sessions.get(guild.id)
            if session is None:
                session = self.sessions[guild.id] = Session(text_channel_id)
                session.player = self._new_player(guild, session)
            session.channel_id = text_channel_id

    async def leave(self, guild: discord.Guild) -> None:
        async with self._guild_locks[guild.id]:
            await self._disconnect(guild)

    async def end_session(self, guild_id: int) -> None:
        session = self.sessions.pop(guild_id, None)
        if session and session.player:
            await session.player.close()

    async def _disconnect(self, guild: discord.Guild) -> None:
        await self.end_session(guild.id)
        if guild.voice_client:
            await guild.voice_client.disconnect(force=True)

    def _new_player(self, guild: discord.Guild, session: Session) -> Player:
        engine = ""  # 지금 읽는 문장의 엔진. 대기열은 한 문장씩 처리한다

        async def synthesize(item: Item) -> bytes | PcmStream:
            nonlocal engine
            engine = item.voice.engine
            if item.voice.engine == "voxcpm":
                return await self.voxcpm.synthesize(item.text, item.voice)
            return await self.engine.synthesize(join_digits(item.text), item.voice)

        async def play(audio: bytes | PcmStream) -> None:
            voice_client = guild.voice_client
            if not (voice_client and voice_client.is_connected()):
                return
            if not isinstance(audio, PcmStream):
                await play_audio(voice_client, audio, _ffmpeg_source)
                return
            await play_audio(voice_client, audio, lambda stream: stream)
            if audio.error:  # 받은 데까지 재생한 뒤 알린다
                raise audio.error

        async def report(error: Exception | None) -> None:
            notice = None if error is None else error_notice(error)
            if notice and notice != session.notices.get(engine):
                try:
                    await self.get_partial_messageable(session.channel_id).send(notice)
                except discord.HTTPException:
                    log.warning("읽기 채널에 안내를 보내지 못했습니다 (서버 %s)", guild.id)
                    return
            if notice:
                session.notices[engine] = notice
            else:
                session.notices.pop(engine, None)  # 다른 엔진의 안내 기록은 남긴다

        return Player(PlayerHooks(synthesize, play, report, lambda item: item.voice.engine == "voxcpm"))


def _register_commands(bot: RaccoonBot) -> None:
    tree = bot.tree

    async def reply(interaction: discord.Interaction, content: str) -> None:
        await interaction.response.send_message(content, ephemeral=True)

    async def current_session(interaction: discord.Interaction) -> Session | None:
        """명령한 사람이 봇과 같은 음성 채널에 있을 때만 세션을 돌려준다."""
        session = bot.sessions.get(interaction.guild_id)
        voice_client = interaction.guild.voice_client
        if session is None or voice_client is None:
            await reply(interaction, "아직 음성 채널에 없어요. 먼저 `/join` 을 써 주세요.")
        elif not _is_in(interaction.user, voice_client.channel):
            await reply(interaction, "저와 같은 음성 채널에 들어와야 쓸 수 있어요.")
        else:
            return session
        return None

    @tree.command(name="join", description="내 음성 채널에 들어오고, 이 채널의 메시지를 읽습니다")
    @app_commands.guild_only()
    async def join(interaction: discord.Interaction) -> None:
        state = interaction.user.voice
        if state is None or state.channel is None:
            await reply(interaction, "먼저 음성 채널에 들어가 주세요.")
            return
        voice_client = interaction.guild.voice_client
        if (
            voice_client
            and voice_client.is_connected()
            and voice_client.channel.id != state.channel.id
            and not is_alone(voice_client.channel, interaction.guild, bot.user.id)
        ):
            await reply(interaction, "지금 다른 음성 채널에서 쓰고 있어요. 그쪽에서 `/leave` 한 뒤 불러 주세요.")
            return
        permissions = state.channel.permissions_for(interaction.guild.me)
        if not (permissions.connect and permissions.speak):
            await reply(interaction, "그 음성 채널에 연결하거나 말할 권한이 없어요.")
            return
        await interaction.response.defer(thinking=True)
        try:
            await bot.join(interaction.guild, state.channel, interaction.channel_id)
        except Exception:
            log.exception("음성 채널 연결 실패")
            await interaction.followup.send("음성 채널에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.")
            return
        notice = "" if bot.voices else "\n아직 사용할 수 있는 목소리가 없어요. 음성 폴더를 확인해 주세요."
        await interaction.followup.send(f"들어왔어요. 이제 이 채널의 메시지를 읽어 드릴게요.{notice}")

    @tree.command(name="leave", description="음성 채널에서 나갑니다")
    @app_commands.guild_only()
    async def leave(interaction: discord.Interaction) -> None:
        if await current_session(interaction) is None:
            return
        await interaction.response.defer(thinking=True)
        await bot.leave(interaction.guild)
        await interaction.followup.send("음성 채널에서 나왔어요.")

    @tree.command(name="voice", description="내 메시지를 읽을 목소리를 고릅니다")
    @app_commands.guild_only()
    @app_commands.rename(character="캐릭터")
    @app_commands.describe(character="목소리 이름을 입력해 고르세요")
    async def voice(interaction: discord.Interaction, character: str) -> None:
        chosen = bot.voices.get(character)
        if chosen is None:
            await reply(interaction, "그런 목소리는 없어요. `/voices` 로 목록을 확인해 주세요.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await bot.settings.set_voice(interaction.guild_id, interaction.user.id, chosen.id)
        except OSError:
            log.exception("설정 저장 실패")
            await interaction.followup.send("이번 실행에는 적용했지만 저장하지 못했어요.")
            return
        await interaction.followup.send(f"이제 '{chosen.name}' 목소리로 읽어 드릴게요.")

    @voice.autocomplete("character")
    async def voice_choices(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        typed = current.casefold()
        matches = [v for v in bot.voices.values() if typed in v.name.casefold() or typed in v.id]
        return [app_commands.Choice(name=v.name[:100], value=v.id) for v in matches[:25]]

    @tree.command(name="voices", description="사용할 수 있는 목소리 목록을 봅니다")
    @app_commands.guild_only()
    async def voices(interaction: discord.Interaction) -> None:
        current = bot.voice_for(interaction.guild_id, interaction.user.id)
        if current is None:
            await reply(interaction, "아직 사용할 수 있는 목소리가 없어요.")
            return
        lines = [
            f"- {v.name} (`{v.id}`) {v.description}{' **(현재 선택)**' if v.id == current.id else ''}"
            for v in bot.voices.values()
        ]
        content = "\n".join(lines)
        if len(content) > 2000:  # 디스코드 메시지 길이 제한
            content = content[:1980].rsplit("\n", 1)[0] + "\n(이하 생략)"
        await reply(interaction, content)

    @tree.command(name="say", description="문장을 한 번 읽습니다")
    @app_commands.guild_only()
    @app_commands.rename(sentence="문장")
    @app_commands.describe(sentence="읽을 문장")
    async def say(interaction: discord.Interaction, sentence: str) -> None:
        session = await current_session(interaction)
        if session is None:
            return
        mood, content = session.moods.judge(sentence, (interaction.channel_id, interaction.user.id))
        chosen = bot.voice_for(interaction.guild_id, interaction.user.id)
        chosen = chosen and with_mood(chosen, mood)
        text = read_text(content, _mention_names(interaction.guild, content), chosen)
        if chosen is None:
            await reply(interaction, "아직 사용할 수 있는 목소리가 없어요.")
        elif not text:
            await reply(interaction, "읽을 수 있는 글자가 없어요.")
        elif not session.player.put(Item(text, chosen)):
            await reply(interaction, "대기열이 가득 찼어요. 잠시 후 다시 시도해 주세요.")
        else:
            await reply(interaction, "읽기 대기열에 넣었어요.")

    @tree.command(name="skip", description="지금 읽는 문장을 건너뜁니다")
    @app_commands.guild_only()
    async def skip(interaction: discord.Interaction) -> None:
        session = await current_session(interaction)
        if session is None:
            return
        await reply(interaction, "건너뛰었어요." if session.player.skip() else "지금 읽는 문장이 없어요.")
