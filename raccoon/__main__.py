"""`python -m raccoon` 진입점."""

import logging
import os
import shutil
import sys

import discord
from dotenv import load_dotenv

from .bot import RaccoonBot
from .config import ROOT, ConfigError, load_config
from .voices import load_voices


def main() -> None:
    load_dotenv(ROOT / ".env", encoding="utf-8-sig")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        sys.exit(f"설정 오류: {error}")
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg 를 찾을 수 없습니다. ffmpeg 를 설치하고 PATH 에 추가한 뒤 다시 실행해 주세요.")

    bot = RaccoonBot(config, load_voices(config.voices_dir))
    try:
        bot.run(config.token, log_handler=None)
    except discord.LoginFailure:
        sys.exit("로그인에 실패했습니다. DISCORD_TOKEN 값을 확인해 주세요.")
    except discord.PrivilegedIntentsRequired:
        sys.exit("개발자 포털의 Bot 설정에서 Message Content Intent 를 켜 주세요.")


if __name__ == "__main__":
    main()
