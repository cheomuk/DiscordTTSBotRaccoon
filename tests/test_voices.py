import json

import pytest

from raccoon.voices import load_voices


def write_voice(root, voice_id="raccoon", **changes):
    folder = root / voice_id
    folder.mkdir(parents=True)
    (folder / "ref.wav").write_bytes(b"ref")
    data = {
        "id": voice_id, "engine": "gpt-sovits", "name": "라쿤", "description": "설명", "language": "ko",
        "gpt_weights": None, "sovits_weights": None, "ref_audio": "ref.wav", "ref_text": "대사",
        "speed": 1.0, "consent": {"type": "self", "note": "본인 녹음"},
    }
    data.update(changes)
    data = {key: value for key, value in data.items() if value != "삭제"}
    (folder / "voice.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return folder


def test_valid_voice_resolves_paths(tmp_path):
    folder = write_voice(tmp_path, sovits_weights="sovits.pth")
    (folder / "sovits.pth").write_bytes(b"w")
    voice = load_voices(tmp_path)["raccoon"]
    assert voice.ref_audio == str((folder / "ref.wav").resolve())
    assert voice.sovits_weights == str((folder / "sovits.pth").resolve())
    assert voice.gpt_weights is None


@pytest.mark.parametrize("changes", [
    {"ref_audio": "../outside.wav"},
    {"ref_audio": "sub/../../outside.wav"},
    {"ref_audio": "/outside.wav"},
    {"ref_audio": "C:\\outside.wav"},
    {"ref_audio": "C:ref.wav"},
    {"ref_audio": "\\\\server\\share\\ref.wav"},
    {"gpt_weights": "../outside.wav"},
    {"gpt_weights": "missing.ckpt"},
    {"ref_audio": "missing.wav"},
    {"consent": "삭제"},
    {"consent": None},
    {"consent": {"type": "stolen", "note": "근거"}},
    {"consent": {"type": "self", "note": "  "}},
    {"consent": {"type": "self"}},
    {"id": "other"},
    {"speed": 0},
    {"speed": True},
    {"name": ""},
])
def test_bad_voice_is_skipped_without_blocking_others(tmp_path, changes, caplog):
    (tmp_path / "outside.wav").write_bytes(b"x")
    write_voice(tmp_path, "bad", **changes)
    write_voice(tmp_path, "good")
    assert list(load_voices(tmp_path)) == ["good"]
    assert "bad" in caplog.text


def test_broken_json_and_loose_files(tmp_path):
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "voice.json").write_text("{", encoding="utf-8")
    (tmp_path / "empty").mkdir()
    (tmp_path / "example.voice.json").write_text("{}", encoding="utf-8")
    write_voice(tmp_path, "good")
    assert list(load_voices(tmp_path)) == ["good"]


def test_shipped_example_is_valid(tmp_path):
    from raccoon.config import ROOT

    folder = tmp_path / "example"
    folder.mkdir()
    (folder / "ref.wav").write_bytes(b"ref")
    (folder / "voice.json").write_bytes((ROOT / "voices" / "example.voice.json").read_bytes())
    assert "example" in load_voices(tmp_path)


def write_voxcpm_voice(root, voice_id="v", **changes):
    """engine 을 적지 않은 기본(VoxCPM2) 목소리. 참조 녹음만 있으면 된다."""
    base = {"engine": "삭제", "gpt_weights": "삭제", "sovits_weights": "삭제", "ref_text": "삭제", "speed": "삭제"}
    return write_voice(root, voice_id, **(base | changes))


def test_default_engine_needs_only_the_recording(tmp_path):
    write_voxcpm_voice(tmp_path, "plain")
    write_voxcpm_voice(tmp_path, "full", engine="voxcpm", ref_text="대사", speed=1, gpt_weights=None)
    write_voice(tmp_path, "gpt")
    voices = load_voices(tmp_path)
    assert {key: voice.engine for key, voice in voices.items()} == {
        "full": "voxcpm", "gpt": "gpt-sovits", "plain": "voxcpm",
    }
    assert voices["plain"].ref_text == ""


@pytest.mark.parametrize("changes", [
    {"gpt_weights": "ref.wav"},
    {"sovits_weights": "ref.wav"},
    {"speed": 1.2},
    {"ref_text": 1},
    {"engine": "other"},
    {"engine": None},
    {"engine": "gpt-sovits"},  # GPT-SoVITS 는 ref_text 가 필요하다
])
def test_fields_the_engine_cannot_use_are_rejected(tmp_path, changes, caplog):
    write_voxcpm_voice(tmp_path, "bad", **changes)
    write_voxcpm_voice(tmp_path, "good")
    assert list(load_voices(tmp_path)) == ["good"]
    assert "bad" in caplog.text
