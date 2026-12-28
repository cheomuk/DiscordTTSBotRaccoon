"""학습 도구의 안전장치. GPU 와 엔진 없이 실행된다."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import prepare_dataset  # noqa: E402
import train_voice  # noqa: E402
from engine_env import StepFailed  # noqa: E402


@pytest.mark.parametrize("source", ["me/wavs", "me", "me/wavs/a.wav", "."])
def test_prepare_refuses_source_overlapping_output(tmp_path, monkeypatch, source):
    recording = tmp_path / "me" / "wavs" / "a.wav"
    recording.parent.mkdir(parents=True)
    recording.write_bytes(b"original")
    monkeypatch.setattr(prepare_dataset, "DATASETS", tmp_path)
    monkeypatch.setattr(sys, "argv", ["prepare_dataset.py", "me", str(tmp_path / source)])
    with pytest.raises(SystemExit, match="밖의 폴더"):
        prepare_dataset.main()
    assert recording.read_bytes() == b"original"


def test_unread_sources_are_reported(tmp_path):
    for name in ("a.wav", "b_1.mp3"):
        (tmp_path / name).touch()
    slices = [Path("a.wav_0000000000_0000000100.wav")]
    assert prepare_dataset.unread_sources(tmp_path, slices) == ["b_1.mp3"]


def test_partial_preprocessing_fails():
    train_voice.check_count("단계", 95, 100)
    with pytest.raises(StepFailed):
        train_voice.check_count("단계", 1, 100)


def test_truncated_weight_is_rejected(tmp_path):
    (tmp_path / "me-e3.ckpt").write_bytes(b"PK broken")
    with pytest.raises(StepFailed, match="온전하지"):
        train_voice.newest_weight(tmp_path, r"me-e(\d+)\.ckpt", 3)
    with pytest.raises(StepFailed, match="만들어지지"):
        train_voice.newest_weight(tmp_path, r"me-e(\d+)\.ckpt", 5)


def test_existing_voice_is_not_overwritten(tmp_path, monkeypatch):
    voice = tmp_path / "voices" / "me"
    voice.mkdir(parents=True)
    (voice / "voice.json").write_text("mine", encoding="utf-8")
    monkeypatch.setattr(train_voice, "VOICES", tmp_path / "voices")
    monkeypatch.setattr(train_voice, "DATASETS", tmp_path / "datasets")
    monkeypatch.setattr(sys, "argv", ["x", "me", "--name", "나", "--consent-type", "self", "--consent-note", "본인"])
    with pytest.raises(SystemExit, match="이미 음성이 있습니다"):
        train_voice.main()
    assert (voice / "voice.json").read_text(encoding="utf-8") == "mine"
