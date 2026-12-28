import asyncio

import pytest

from raccoon.settings import Settings


@pytest.mark.asyncio
async def test_saved_per_guild_and_user(tmp_path):
    path = tmp_path / "data" / "settings.json"
    settings = Settings(path)
    assert settings.get_voice(1, 2) is None
    await asyncio.gather(*(settings.set_voice(1, user, f"v{user}") for user in range(20)))
    await settings.set_voice(9, 2, "other")
    loaded = Settings(path)
    assert [loaded.get_voice(1, user) for user in range(20)] == [f"v{user}" for user in range(20)]
    assert loaded.get_voice(9, 2) == "other"
    assert [file.name for file in path.parent.iterdir()] == ["settings.json"]


@pytest.mark.parametrize("content", ["{broken", "[1]"])
def test_corrupt_file_is_backed_up(tmp_path, content):
    path = tmp_path / "settings.json"
    path.write_text(content, encoding="utf-8")
    assert Settings(path).get_voice(1, 2) is None
    assert (tmp_path / "settings.json.bak").read_text(encoding="utf-8") == content
