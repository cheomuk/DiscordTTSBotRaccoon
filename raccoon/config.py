"""환경 변수에서 읽는 설정."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ConfigError(Exception):
    """설정이 잘못되어 시작할 수 없음."""


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)  # 로그에 남지 않도록 repr 에서 제외
    engine_url: str = "http://127.0.0.1:9880"
    default_voice: str = ""
    dev_guild_id: int | None = None
    voxcpm_url: str = "http://127.0.0.1:9881"
    base_gpt: str = "GPT_SoVITS/pretrained_models/s1v3.ckpt"
    base_sovits: str = "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth"
    voices_dir: Path = ROOT / "voices"
    settings_path: Path = ROOT / "data" / "settings.json"


def load_config(env: Mapping[str, str]) -> Config:
    def get(key: str, default: str = "") -> str:
        return env.get(key, "").strip() or default

    token = get("DISCORD_TOKEN")
    if not token:
        raise ConfigError("DISCORD_TOKEN 이 없습니다. .env.example 을 .env 로 복사하고 봇 토큰을 넣어 주세요.")

    guild = get("RACCOON_DEV_GUILD_ID")
    if guild and not guild.isdecimal():
        raise ConfigError("RACCOON_DEV_GUILD_ID 는 숫자로 된 서버 ID 여야 합니다.")

    def get_url(key: str, default: str) -> str:
        url = get(key, default).rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ConfigError(f"{key} 은 http:// 또는 https:// 로 시작해야 합니다.")
        return url

    return Config(
        token=token,
        engine_url=get_url("TTS_ENGINE_URL", Config.engine_url),
        voxcpm_url=get_url("TTS_VOXCPM_URL", Config.voxcpm_url),
        default_voice=get("RACCOON_DEFAULT_VOICE"),
        dev_guild_id=int(guild) if guild else None,
        base_gpt=get("RACCOON_BASE_GPT", Config.base_gpt),
        base_sovits=get("RACCOON_BASE_SOVITS", Config.base_sovits),
    )
