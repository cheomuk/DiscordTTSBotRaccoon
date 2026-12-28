"""datasets/<음성id> 로 GPT-SoVITS v2ProPlus 를 미세조정해 voices/<음성id> 를 만든다.

사용: engine/.venv/Scripts/python tools/train_voice.py <음성id> --name 이름 \
        --consent-type self --consent-note "본인 녹음"
"""
import argparse
import hashlib
import json
import re
import shutil
import sys
import wave
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from engine_env import (
    DATASETS, ENGINE, MODEL_VERSION, PRETRAINED, VOICES, StepFailed, check_voice_id, run_step,
)

BASE_GPT = PRETRAINED / "s1v3.ckpt"
BASE_S2G = PRETRAINED / "v2Pro" / "s2Gv2ProPlus.pth"
BASE_S2D = PRETRAINED / "v2Pro" / "s2Dv2ProPlus.pth"
S2_CONFIG = f"GPT_SoVITS/configs/s2{MODEL_VERSION}.json"
# 엔진이 허용하는 참조 음성 길이는 3~10초
REF_MIN, REF_MAX, REF_IDEAL = 3.2, 9.5, 6.0
MIN_SUCCESS = 0.9  # 이 비율보다 적게 처리되면 학습을 멈춘다


@dataclass(frozen=True)
class Paths:
    dataset: Path
    work: Path
    weights: Path
    voice: Path

    @classmethod
    def of(cls, voice_id: str) -> "Paths":
        dataset = DATASETS / voice_id
        return cls(dataset, dataset / "work", dataset / "weights", VOICES / voice_id)


def read_rows(paths: Paths) -> list[tuple[str, str]]:
    train_list = paths.dataset / "train.list"
    if not train_list.exists():
        raise SystemExit(f"학습 목록이 없습니다: {train_list}\n먼저 tools/prepare_dataset.py 를 실행하세요.")
    rows = []
    for number, line in enumerate(train_list.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split("|")
        if len(parts) != 4 or not parts[3].strip():
            raise SystemExit(f"{train_list} {number}번째 줄 형식이 잘못됐습니다: {line}")
        if not (paths.dataset / "wavs" / parts[0]).exists():
            raise SystemExit(f"{number}번째 줄의 음성 파일이 없습니다: {parts[0]}")
        rows.append((parts[0], parts[3].strip()))
    return rows


def wav_seconds(path: Path) -> float:
    with wave.open(str(path)) as file:
        return file.getnframes() / file.getframerate()


def pick_reference(paths: Paths, rows: list[tuple[str, str]], wanted: str | None) -> tuple[str, str]:
    candidates = [(name, text, wav_seconds(paths.dataset / "wavs" / name)) for name, text in rows]
    if wanted:
        candidates = [c for c in candidates if c[0] == wanted]
    candidates = [c for c in candidates if REF_MIN <= c[2] <= REF_MAX]
    if not candidates:
        raise SystemExit(f"참조로 쓸 {REF_MIN}~{REF_MAX}초 문장이 없습니다.")
    name, text, _ = min(candidates, key=lambda c: abs(c[2] - REF_IDEAL))
    return name, text


def check_count(title: str, done: int, expected: int) -> None:
    """하위 스크립트는 문장별 오류를 삼키고 0 을 반환하므로 결과 수를 직접 확인한다."""
    if done < expected * MIN_SUCCESS:
        raise StepFailed(f"'{title}' 결과가 부족합니다 ({expected}문장 중 {done}문장). 위 로그의 오류를 확인하세요.")
    if done < expected:
        print(f"[주의] '{title}' 에서 {expected}문장 중 {done}문장만 처리됐습니다.")


def merge_part(part: Path, merged: Path, expected: int, header: str | None = None) -> None:
    """0번 분할 결과를 최종 파일로 옮긴다."""
    lines = part.read_text(encoding="utf-8").strip().splitlines() if part.exists() else []
    check_count(merged.name, len(lines), expected)
    merged.write_text("\n".join(([header] if header else []) + lines) + "\n", encoding="utf-8")
    part.unlink()


def extract_features(voice_id: str, paths: Paths, count: int) -> None:
    env = {
        "inp_text": str(paths.dataset / "train.list"),
        "inp_wav_dir": str(paths.dataset / "wavs"),
        "exp_name": voice_id,
        "opt_dir": str(paths.work),
        "bert_pretrained_dir": str(PRETRAINED / "chinese-roberta-wwm-ext-large"),
        "cnhubert_base_dir": str(PRETRAINED / "chinese-hubert-base"),
        "sv_path": str(PRETRAINED / "sv" / "pretrained_eres2netv2w24s4ep4.ckpt"),
        "pretrained_s2G": str(BASE_S2G),
        "s2config_path": S2_CONFIG,
        "i_part": "0",
        "all_parts": "1",
    }
    scripts = "GPT_SoVITS/prepare_datasets"
    run_step("문장을 발음으로 변환", [f"{scripts}/1-get-text.py"], env)
    merge_part(paths.work / "2-name2text-0.txt", paths.work / "2-name2text.txt", count)
    run_step("음성 특징 추출", [f"{scripts}/2-get-hubert-wav32k.py"], env)
    check_count("음성 특징 추출", len(list((paths.work / "4-cnhubert").glob("*.pt"))), count)
    run_step("화자 특징 추출", [f"{scripts}/2-get-sv.py"], env)
    check_count("화자 특징 추출", len(list((paths.work / "7-sv_cn").glob("*.pt"))), count)
    run_step("의미 토큰 추출", [f"{scripts}/3-get-semantic.py"], env)
    merge_part(
        paths.work / "6-name2semantic-0.tsv", paths.work / "6-name2semantic.tsv", count, "item_name\tsemantic_audio"
    )


def train_sovits(voice_id: str, paths: Paths, epochs: int, batch_size: int) -> Path:
    config = json.loads((ENGINE / S2_CONFIG).read_text(encoding="utf-8"))
    config["train"].update(
        batch_size=batch_size, epochs=epochs, text_low_lr_rate=0.4, pretrained_s2G=str(BASE_S2G),
        pretrained_s2D=str(BASE_S2D), if_save_latest=True, if_save_every_weights=True,
        save_every_epoch=epochs, gpu_numbers="0", grad_ckpt=False, lora_rank="32",
    )
    config["model"]["version"] = MODEL_VERSION
    config["data"]["exp_dir"] = config["s2_ckpt_dir"] = str(paths.work)
    config.update(save_weight_dir=str(paths.weights), name=voice_id, version=MODEL_VERSION)
    (paths.work / f"logs_s2_{MODEL_VERSION}").mkdir(parents=True, exist_ok=True)
    config_path = paths.work / "s2.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    run_step(f"음색 모델 학습 ({epochs} epoch)", ["GPT_SoVITS/s2_train.py", "--config", str(config_path)])
    return newest_weight(paths.weights, rf"{re.escape(voice_id)}_e(\d+)_s\d+.*\.pth", epochs)


def train_gpt(voice_id: str, paths: Paths, epochs: int, batch_size: int) -> Path:
    config = yaml.safe_load((ENGINE / "GPT_SoVITS/configs/s1longer-v2.yaml").read_text(encoding="utf-8"))
    config["train"].update(
        batch_size=batch_size, epochs=epochs, save_every_n_epoch=epochs, if_save_every_weights=True,
        if_save_latest=True, if_dpo=False, half_weights_save_dir=str(paths.weights), exp_name=voice_id,
    )
    config.update(
        pretrained_s1=str(BASE_GPT), train_semantic_path=str(paths.work / "6-name2semantic.tsv"),
        train_phoneme_path=str(paths.work / "2-name2text.txt"), output_dir=str(paths.work / f"logs_s1_{MODEL_VERSION}"),
    )
    (paths.work / "logs_s1").mkdir(parents=True, exist_ok=True)
    config_path = paths.work / "s1.yaml"
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    run_step(f"말투 모델 학습 ({epochs} epoch)", ["GPT_SoVITS/s1_train.py", "--config_file", str(config_path)])
    return newest_weight(paths.weights, rf"{re.escape(voice_id)}-e(\d+)\.ckpt", epochs)


def newest_weight(folder: Path, pattern: str, epochs: int) -> Path:
    found = [(int(m[1]), p) for p in folder.iterdir() if (m := re.fullmatch(pattern, p.name))]
    if not found or max(found)[0] < epochs:
        raise StepFailed(f"{epochs} epoch 가중치가 만들어지지 않았습니다 (찾은 것: {[p.name for _, p in found]}).")
    weight = max(found)[1]
    if not zipfile.is_zipfile(weight):  # 디스크가 차서 잘린 파일을 걸러낸다
        raise StepFailed(f"가중치 파일이 온전하지 않습니다: {weight}")
    return weight


def backup_voice(paths: Paths) -> None:
    if paths.voice.exists():
        backup = paths.dataset / f"voice_backup_{datetime.now():%Y%m%d_%H%M%S}"
        shutil.move(str(paths.voice), str(backup))
        print(f"기존 음성을 옮겨 두었습니다: {backup}")


def main() -> None:
    parser = argparse.ArgumentParser(description="동의받은 목소리를 학습해 봇에서 쓸 음성을 만듭니다.")
    parser.add_argument("voice_id", type=check_voice_id)
    parser.add_argument("--name", required=True, help="봇에 표시할 이름")
    parser.add_argument("--description", default="")
    parser.add_argument("--consent-type", required=True, choices=["self", "granted", "licensed"],
                        help="self=본인, granted=당사자 동의, licensed=라이선스 있음")
    parser.add_argument("--consent-note", required=True, help="동의 근거 (예: 2026-12-28 본인 녹음)")
    parser.add_argument("--ref", help="참조로 쓸 wavs 안의 파일명 (생략하면 자동 선택)")
    parser.add_argument("--replace", action="store_true", help="같은 id 의 음성을 백업하고 교체합니다")
    parser.add_argument("--sovits-epochs", type=int, default=8)
    parser.add_argument("--gpt-epochs", type=int, default=15)
    parser.add_argument("--batch-size", type=int, default=4)
    args = parser.parse_args()
    if not args.consent_note.strip():
        raise SystemExit("--consent-note 에 동의 근거를 적어 주세요.")

    if min(args.sovits_epochs, args.gpt_epochs, args.batch_size) < 1:
        raise SystemExit("epoch 과 batch size 는 1 이상이어야 합니다.")

    paths = Paths.of(args.voice_id)
    if paths.voice.exists() and not args.replace:
        raise SystemExit(f"이미 음성이 있습니다: {paths.voice}\n백업하고 교체하려면 --replace 를 붙이세요.")
    rows = read_rows(paths)
    ref_name, ref_text = pick_reference(paths, rows, args.ref)
    for folder in (paths.work, paths.weights):
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)

    extract_features(args.voice_id, paths, len(rows))
    sovits = train_sovits(args.voice_id, paths, args.sovits_epochs, args.batch_size)
    gpt = train_gpt(args.voice_id, paths, args.gpt_epochs, args.batch_size)

    backup_voice(paths)
    paths.voice.mkdir(parents=True)
    shutil.copy2(gpt, paths.voice / "gpt.ckpt")
    shutil.copy2(sovits, paths.voice / "sovits.pth")
    # 엔진은 참조 음성을 경로로 기억하므로 내용이 바뀌면 파일명도 바뀌어야 한다
    ref_source = paths.dataset / "wavs" / ref_name
    ref_file = f"ref_{hashlib.sha256(ref_source.read_bytes()).hexdigest()[:8]}.wav"
    shutil.copy2(ref_source, paths.voice / ref_file)
    voice = {
        "id": args.voice_id, "engine": "gpt-sovits", "name": args.name, "description": args.description, "language": "ko",
        "gpt_weights": "gpt.ckpt", "sovits_weights": "sovits.pth", "ref_audio": ref_file, "ref_text": ref_text,
        "speed": 1.0, "consent": {"type": args.consent_type, "note": args.consent_note.strip()},
    }
    (paths.voice / "voice.json").write_text(json.dumps(voice, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n완료: {paths.voice}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except StepFailed as error:
        raise SystemExit(f"[실패] {error}")
