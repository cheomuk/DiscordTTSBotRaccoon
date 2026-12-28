"""GPT-SoVITS 하위 스크립트를 실행하기 위한 공통 경로와 환경."""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine" / "GPT-SoVITS"
PRETRAINED = ENGINE / "GPT_SoVITS" / "pretrained_models"
SHIMS = ROOT / "engine_setup" / "shims"
DATASETS = ROOT / "datasets"
VOICES = ROOT / "voices"
MODEL_VERSION = "v2ProPlus"

_ID_PATTERN = re.compile(r"[a-z0-9_-]+")


class StepFailed(RuntimeError):
    """하위 단계가 실패했거나 결과물을 만들지 못했다."""


def check_voice_id(voice_id: str) -> str:
    if not _ID_PATTERN.fullmatch(voice_id):
        raise SystemExit("음성 id 는 영문 소문자, 숫자, _, - 만 쓸 수 있습니다.")
    return voice_id


def engine_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    paths = [SHIMS, ENGINE, ENGINE / "GPT_SoVITS", ENGINE / "GPT_SoVITS" / "BigVGAN", ENGINE / "tools"]
    env.update(
        PYTHONPATH=os.pathsep.join(map(str, paths)),
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
        version=MODEL_VERSION,
        is_half="True",
        hz="25hz",
        USE_LIBUV="0",
        _CUDA_VISIBLE_DEVICES="0",
    )
    env.update(extra or {})
    return env


def run_step(title: str, args: list[str], extra: dict[str, str] | None = None) -> None:
    print(f"\n[단계] {title}", flush=True)
    command = [sys.executable, "-s", *args]
    code = subprocess.run(command, cwd=ENGINE, env=engine_env(extra)).returncode
    if code != 0:
        raise StepFailed(f"'{title}' 단계가 실패했습니다 (종료 코드 {code}). 위 로그를 확인하세요.")
