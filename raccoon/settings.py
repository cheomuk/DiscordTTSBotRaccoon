"""사용자가 고른 목소리를 서버별로 저장한다."""

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)


class Settings:
    def __init__(self, path: Path):
        self._path = path
        self._lock = asyncio.Lock()
        self._voices: dict[str, dict[str, str]] = self._load()

    def get_voice(self, guild_id: int, user_id: int) -> str | None:
        return self._voices.get(str(guild_id), {}).get(str(user_id))

    async def set_voice(self, guild_id: int, user_id: int, voice_id: str) -> None:
        async with self._lock:
            self._voices.setdefault(str(guild_id), {})[str(user_id)] = voice_id
            content = json.dumps(self._voices, ensure_ascii=False, indent=2)
            await asyncio.to_thread(self._write, content)

    def _load(self) -> dict[str, dict[str, str]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not all(isinstance(users, dict) for users in data.values()):
                raise ValueError("형식이 다릅니다")
            return data
        except FileNotFoundError:
            return {}
        except ValueError as error:
            backup = self._path.with_name(self._path.name + ".bak")
            log.warning("설정 파일을 읽지 못해 %s 로 옮기고 새로 시작합니다: %s", backup.name, error)
            os.replace(self._path, backup)
            return {}

    def _write(self, content: str) -> None:
        """임시 파일에 쓴 뒤 바꿔치기해서 중간에 꺼져도 파일이 깨지지 않게 한다."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=self._path.parent, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, self._path)
        finally:
            Path(temp).unlink(missing_ok=True)
