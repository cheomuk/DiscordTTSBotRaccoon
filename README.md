## 디스코드 TTS 봇 "Raccoon"

![다운로드](https://github.com/user-attachments/assets/d0f28f10-28d5-4baf-8a12-88a458aaf1a5)

### 제작 목적
- 기존 TTS 봇들의 목소리가 마음에 들지 않아 바꿔달라는 요청에 제작하게 되었습니다.
- 특정 캐릭터들의 목소리를 지원해달라고 하여 제작 중입니다.
  - 현재 학습 중인 캐릭터 목소리
    - 트릭컬 리바이브 <코미>

### 사용 방법 (2026-12 재시작 버전)

윈도우, NVIDIA GPU(VRAM 8GB 이상 권장), [uv](https://docs.astral.sh/uv/), git, ffmpeg 가 필요합니다.

**1. 설치** (약 8GB 를 내려받습니다)
```powershell
winget install Gyan.FFmpeg    # 설치 후 터미널을 새로 여세요
powershell -ExecutionPolicy Bypass -File engine_setup\setup.ps1
uv venv -p 3.12 .venv; uv pip install -p .venv -r requirements-bot.txt
```

**2. 목소리 만들기** (본인이나 동의한 사람의 녹음, 조용한 곳에서 10분 정도)

다양한 문장과 함께 "응", "네", "아니", "ㅋㅋ(크크)" 같은 짧은 대답과 웃음도 녹음해 주세요. 녹음에 없는 짧은 소리는 발음이 불안정합니다.
원본 녹음은 `datasets` 폴더 밖에 두세요.
```powershell
engine\.venv\Scripts\python tools\prepare_dataset.py my_voice C:\녹음폴더
# datasets\my_voice\train.list 를 열어 받아쓴 문장이 실제 발음과 같은지 고칩니다
engine\.venv\Scripts\python tools\train_voice.py my_voice --name "내 목소리" --consent-type self --consent-note "2026-12-28 본인 녹음"
```
학습이 끝나면 `voices\my_voice` 가 생깁니다. 폴더 형식은 [voices/README.md](voices/README.md) 를 참고하세요.

**3. 봇 실행** (터미널 두 개)
```powershell
engine\.venv\Scripts\python tools\run_engine.py    # 음성 합성 엔진
copy .env.example .env                              # 처음 한 번, DISCORD_TOKEN 입력
.venv\Scripts\python -m raccoon                     # 봇
```
디스코드에서 `/join` 으로 부르고 `/voice` 로 목소리를 고릅니다. 명령 목록은 [raccoon/README.md](raccoon/README.md) 에 있습니다.

### 구조
| 위치 | 내용 |
|---|---|
| `raccoon/` | 디스코드 봇 |
| `tools/` | 데이터 준비, 학습, 엔진 실행 |
| `engine_setup/` | 엔진(GPT-SoVITS v2ProPlus) 설치 |
| `voices/`, `datasets/`, `engine/` | 학습된 목소리, 학습 데이터, 엔진 (git 에 올리지 않음) |
| `tests/` | 봇과 도구의 자동 테스트 |
| `legacy/` | 2024년 시도 (사용하지 않음, 기록용) |

### 2024년 시도 기록 (`legacy/`)
- facebook 의 mms-tts-kor 을 불러와 KSS 음성 데이터를 epochs 20회 정도 학습시킨 뒤 캐릭터 목소리를 fined tuning 하도록 설계했습니다.
- epochs 10회 결과 모델은 생성됐지만 기계음 밖에 나지 않아 학습 옵션을 튜닝 중에 있습니다.
- vocoder 로 hifi_gan 모델을 선정했으며 학습 옵션 튜닝이 끝난 후 테스트해 볼 예정입니다.
  
