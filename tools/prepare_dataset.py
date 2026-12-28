"""녹음 파일을 문장 단위로 자르고 받아 적어 학습 목록을 만든다.

사용: engine/.venv/Scripts/python tools/prepare_dataset.py <음성id> <녹음 파일 또는 폴더>
결과: datasets/<음성id>/train.list  (파일명|음성id|ko|문장) - 학습 전에 문장을 눈으로 검수할 것
"""
import argparse
import os
import shutil
import sys
from pathlib import Path

from engine_env import DATASETS, StepFailed, check_voice_id, run_step

MIN_SECONDS, MAX_SECONDS = 1.0, 15.0
LOW_CONFIDENCE = -0.8
# 임계값(dB), 최소 길이, 최소 간격, 홉, 남길 무음(ms), 최대 음량, 원음 혼합 비율, 분할 번호, 분할 수
SLICE_OPTIONS = ["-34", "4000", "300", "10", "500", "0.9", "0.25", "0", "1"]


def transcribe(slices: list[Path], model_name: str) -> list[tuple[Path, str, float, float]]:
    import torch

    # 받아쓰기 엔진이 찾는 CUDA 라이브러리는 PyTorch 안에 들어 있다
    os.environ["PATH"] = str(Path(torch.__file__).parent / "lib") + os.pathsep + os.environ["PATH"]
    from faster_whisper import WhisperModel

    model = WhisperModel(model_name, device="cuda", compute_type="float16")
    rows = []
    for path in slices:
        segments, info = model.transcribe(str(path), language="ko", beam_size=5, condition_on_previous_text=False)
        segments = list(segments)
        text = " ".join(s.text.strip() for s in segments).replace("|", " ").strip()
        confidence = min((s.avg_logprob for s in segments), default=-9.0)
        rows.append((path, text, info.duration, confidence))
    return rows


def unread_sources(source: Path, slices: list[Path]) -> list[str]:
    """자르기 스크립트는 파일을 못 읽어도 계속하므로, 조각이 하나도 없는 원본을 찾는다."""
    names = [source.name] if source.is_file() else sorted(item.name for item in source.iterdir())
    done = {path.stem.rsplit("_", 2)[0] for path in slices}
    return [name for name in names if name not in done]


def main() -> None:
    parser = argparse.ArgumentParser(description="녹음을 학습용 데이터로 변환합니다.")
    parser.add_argument("voice_id", type=check_voice_id)
    parser.add_argument("source", type=Path, help="녹음 파일 또는 폴더")
    parser.add_argument("--asr-model", default="large-v3-turbo")
    parser.add_argument("--force", action="store_true", help="이미 검수한 목록이 있어도 다시 만듭니다")
    args = parser.parse_args()

    source = args.source.resolve()
    if not source.exists():
        raise SystemExit(f"녹음을 찾을 수 없습니다: {source}")
    target = DATASETS / args.voice_id
    train_list, wav_dir = target / "train.list", target / "wavs"
    if train_list.exists() and not args.force:
        raise SystemExit(f"이미 목록이 있습니다: {train_list}\n검수한 내용을 버리고 다시 만들려면 --force 를 붙이세요.")
    # 아래에서 wav_dir 를 비우므로 원본 녹음이 그 안팎으로 겹치면 원본이 지워진다
    if source.is_relative_to(wav_dir) or wav_dir.is_relative_to(source):
        raise SystemExit(f"원본 녹음은 {target} 밖의 폴더에 두세요. 결과 폴더와 겹쳐 원본이 지워질 수 있습니다.")
    if train_list.exists():
        shutil.copy2(train_list, target / "train.list.bak")
    if wav_dir.exists():
        shutil.rmtree(wav_dir)
    wav_dir.mkdir(parents=True)

    run_step("음성 자르기", ["tools/slice_audio.py", str(source), str(wav_dir), *SLICE_OPTIONS])
    slices = sorted(wav_dir.glob("*.wav"))
    if not slices:
        raise StepFailed("잘린 음성이 없습니다. 입력 파일 형식을 확인하세요.")
    warnings = [f"읽지 못한 원본: {name}" for name in unread_sources(source, slices)]

    print(f"\n[단계] 받아쓰기 ({len(slices)}개)", flush=True)
    lines, total = [], 0.0
    for path, text, seconds, confidence in transcribe(slices, args.asr_model):
        if not text or not MIN_SECONDS <= seconds <= MAX_SECONDS:
            warnings.append(f"제외 {path.name} ({seconds:.1f}초) {text or '받아쓴 글 없음'}")
            continue
        if confidence < LOW_CONFIDENCE:
            warnings.append(f"확인 필요 {path.name}: {text}")
        lines.append(f"{path.name}|{args.voice_id}|ko|{text}")
        total += seconds
    if not lines:
        raise StepFailed("쓸 수 있는 문장이 없습니다.")
    train_list.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(warnings))
    print(f"\n완료: {len(lines)}문장, {total / 60:.1f}분 -> {train_list}")
    print("학습 전에 문장이 실제 발음과 같은지 검수하세요. 틀린 줄은 고치거나 지우면 됩니다.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except StepFailed as error:
        raise SystemExit(f"[실패] {error}")
