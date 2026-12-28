"""음성 폴더(voices/<id>/voice.json)를 읽고 검증한다."""

import json
import logging
import math
import re
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath

log = logging.getLogger(__name__)

VOICE_ID = re.compile(r"[a-z0-9_-]{1,100}")
CONSENT_TYPES = ("self", "granted", "licensed")
ENGINES = ("voxcpm", "gpt-sovits")
MOODS = ("bright", "normal", "low")
MAX_REF_TEXT = 500  # tools/voxcpm_server.py 의 MAX_TEXT_LENGTH 와 같다


@dataclass(frozen=True)
class Recording:
    """분위기 하나의 참조 녹음."""

    ref_audio: str  # 절대 경로
    ref_text: str


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    description: str
    language: str
    ref_audio: str  # 절대 경로
    ref_text: str  # voxcpm 은 선택 (있으면 짧은 말이 더 정확)
    speed: float = 1.0
    gpt_weights: str | None = None  # None 이면 기본 모델
    sovits_weights: str | None = None
    engine: str = "voxcpm"
    moods: dict[str, Recording] = field(default_factory=dict, hash=False)
    mood: str | None = None  # with_mood 로 고른 분위기


def with_mood(voice: Voice, mood: str) -> Voice:
    """그 분위기의 녹음을 쓰는 목소리를 돌려준다. 없으면 normal, 그것도 없으면 그대로."""
    name = mood if mood in voice.moods else "normal"
    recording = voice.moods.get(name)
    if recording is None:
        return voice
    return replace(voice, ref_audio=recording.ref_audio, ref_text=recording.ref_text, mood=name)


def load_voices(voices_dir: Path) -> dict[str, Voice]:
    """올바른 음성만 ID 순으로 돌려준다. 잘못된 음성은 이유를 남기고 건너뛴다."""
    voices: dict[str, Voice] = {}
    if not voices_dir.is_dir():
        log.warning("음성 폴더가 없습니다: %s", voices_dir)
        return voices
    for folder in sorted(voices_dir.iterdir()):
        if not folder.is_dir():
            continue
        try:
            voices[folder.name] = _load_voice(folder)
        except (OSError, ValueError, RuntimeError) as error:
            log.warning("음성 '%s' 을(를) 불러오지 않습니다: %s", folder.name, error)
    return voices


def _load_voice(folder: Path) -> Voice:
    data = json.loads((folder / "voice.json").read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("voice.json 의 최상위는 객체여야 합니다")

    voice_id = _text(data, "id")
    if not VOICE_ID.fullmatch(voice_id) or voice_id != folder.name:
        raise ValueError("id 는 [a-z0-9_-] 형식이며 폴더 이름과 같아야 합니다")

    _check_consent(data.get("consent"))

    speed = data.get("speed", 1.0)
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or speed <= 0:
        raise ValueError("speed 는 0보다 큰 숫자여야 합니다")

    description = data.get("description", "")
    if not isinstance(description, str):
        raise ValueError("description 은 문자열이어야 합니다")

    engine = data.get("engine", "voxcpm")
    if engine not in ENGINES:
        raise ValueError(f"engine 은 {', '.join(ENGINES)} 중 하나여야 합니다")
    ref_text = data.get("ref_text", "")
    if engine == "gpt-sovits":
        ref_text = _text(data, "ref_text")
        if data.get("moods") is not None:
            raise ValueError("gpt-sovits 에서는 moods 를 쓸 수 없습니다")
    else:
        unused = [key for key in ("gpt_weights", "sovits_weights") if data.get(key) is not None]
        if speed != 1.0:
            unused.append("speed")
        if unused:
            raise ValueError(f"voxcpm 에서는 쓸 수 없는 값입니다: {', '.join(unused)} (GPT-SoVITS 는 engine 을 적어 주세요)")
        if not isinstance(ref_text, str):
            raise ValueError("ref_text 는 문자열이어야 합니다")

    return Voice(
        id=voice_id,
        name=_text(data, "name"),
        description=description.strip(),
        language=_text(data, "language").lower(),
        ref_audio=_file(folder, data, "ref_audio"),
        ref_text=ref_text.strip(),
        speed=float(speed),
        gpt_weights=None if data.get("gpt_weights") is None else _file(folder, data, "gpt_weights"),
        sovits_weights=None if data.get("sovits_weights") is None else _file(folder, data, "sovits_weights"),
        engine=engine,
        moods=_moods(folder, data.get("moods")),
    )


def _moods(folder: Path, moods: object) -> dict[str, Recording]:
    if moods is None:
        return {}
    if not isinstance(moods, dict):
        raise ValueError("moods 는 객체여야 합니다")
    recordings = {}
    for name, entry in moods.items():
        if name not in MOODS or not isinstance(entry, dict):
            raise ValueError(f"moods 에는 {', '.join(MOODS)} 만 객체로 적을 수 있습니다: {name}")
        try:
            recordings[name] = Recording(_file(folder, entry, "ref_audio"), _mood_text(entry))
        except ValueError as error:
            raise ValueError(f"moods.{name}: {error}") from error
    return recordings


def _mood_text(entry: dict) -> str:
    """서버가 거절할 대사는 미리 막는다. 서버는 괄호와 꺾쇠를 지운 뒤 읽을 글자를 찾는다."""
    text = _text(entry, "ref_text")
    if len(text) > MAX_REF_TEXT:
        raise ValueError(f"ref_text 는 {MAX_REF_TEXT}자까지 쓸 수 있습니다")
    # 괄호 자체는 글자가 아니므로, 남는 글자가 있는지만 보면 된다
    if not any(char.isalnum() for char in text):
        raise ValueError("ref_text 에 읽을 글자가 없습니다")
    return text


def _text(data: dict, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} 값이 필요합니다")
    return value.strip()


def _check_consent(consent: object) -> None:
    if not isinstance(consent, dict):
        raise ValueError("consent(사용 동의 근거)가 없습니다")
    if consent.get("type") not in CONSENT_TYPES:
        raise ValueError(f"consent.type 은 {', '.join(CONSENT_TYPES)} 중 하나여야 합니다")
    note = consent.get("note")
    if not isinstance(note, str) or not note.strip():
        raise ValueError("consent.note 에 근거를 적어야 합니다")


def _file(folder: Path, data: dict, key: str) -> str:
    """음성 폴더 안의 파일인지 확인하고 절대 경로를 돌려준다."""
    value = _text(data, key)
    if PurePosixPath(value).anchor or PureWindowsPath(value).anchor:
        raise ValueError(f"{key} 에는 절대 경로를 쓸 수 없습니다")
    root = folder.resolve()
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"{key} 가 음성 폴더를 벗어납니다")
    if not path.is_file():
        raise ValueError(f"{key} 파일이 없습니다: {value}")
    return str(path)
