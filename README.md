## 디스코드 TTS 봇 "Raccoon"

![다운로드](https://github.com/user-attachments/assets/d0f28f10-28d5-4baf-8a12-88a458aaf1a5)

### 제작 목적
- 기존 TTS 봇들의 목소리가 마음에 들지 않아 바꿔달라는 요청에 제작하게 되었습니다.
- 특정 캐릭터들의 목소리를 지원해달라고 하여 제작 중입니다.
  - 현재 학습 중인 캐릭터 목소리
    - 트릭컬 리바이브 <코미>

### 사용 방법 (2026-12 재시작 버전)

윈도우, NVIDIA GPU(VRAM 8GB 이상 권장), [uv](https://docs.astral.sh/uv/), git, ffmpeg 가 필요합니다.
기본 음성 합성 엔진은 VoxCPM2 입니다. 학습 없이 짧은 녹음 하나로 그 목소리를 흉내 냅니다.

**1. 설치**
```powershell
winget install Gyan.FFmpeg    # 설치 후 터미널을 새로 여세요
powershell -ExecutionPolicy Bypass -File engine_setup\setup_voxcpm.ps1
uv venv -p 3.12 .venv; uv pip install -p .venv -r requirements-bot.txt
```

**2. 목소리 등록** (본인이나 동의한 사람의 녹음만 쓸 수 있습니다)

1. 조용한 곳에서 친구와 얘기하듯 10~20초 말한 것을 wav 로 녹음합니다. 녹음의 말투가 그대로 묻어납니다.
2. `voices\my_voice\` 폴더를 만들어 녹음을 `ref.wav` 로 넣습니다.
3. `voices\example.voice.json` 을 `voices\my_voice\voice.json` 으로 복사해 `id`(폴더 이름과 같게), `name`, `consent` 를 고칩니다. 녹음에서 한 말을 `ref_text` 에 그대로 적으면 "응", "네" 같은 짧은 말이 더 정확해집니다(선택).

폴더 형식은 [voices/README.md](voices/README.md) 를 참고하세요.

**3. 봇 실행** (터미널 두 개)
```powershell
engine\voxcpm\.venv\Scripts\python tools\voxcpm_server.py    # 음성 합성 서버 (느린 PC 는 뒤에 --steps 6)
copy .env.example .env                                        # 처음 한 번, DISCORD_TOKEN 입력
.venv\Scripts\python -m raccoon                               # 봇
```
`.env` 의 `RACCOON_DEFAULT_VOICE` 에 기본 목소리 ID 를 적어 주세요. 비워 두면 ID 순 첫 번째 목소리를 쓰는데, 그 목소리의 엔진이 꺼져 있으면 읽지 못합니다.

디스코드에서 `/join` 으로 부르고 `/voice` 로 목소리를 고릅니다. 명령 목록은 [raccoon/README.md](raccoon/README.md) 에 있습니다.

**알아 둘 점**
- 합성 서버는 GPU 메모리를 약 7GB 씁니다. 게임과 함께 쓰면 합성이 느려져 말이 늦게 나오거나 중간에 잠깐 끊길 수 있습니다.
- "응", "네" 같은 짧은 말에는 가끔 없는 소리가 덧붙습니다.
- VoxCPM2 목소리는 채팅의 괄호 기호를 빼고 안의 글자만 읽습니다. 모델이 문장 앞 괄호를 말투 지시로 받아들이기 때문입니다.

### (선택) GPT-SoVITS 로 학습한 목소리

녹음 10분 정도로 직접 학습해 쓰는 예비 엔진입니다. 설치할 때 약 8GB 를 더 내려받습니다.

```powershell
powershell -ExecutionPolicy Bypass -File engine_setup\setup.ps1
```
다양한 문장과 함께 "응", "네", "아니", "ㅋㅋ(크크)" 같은 짧은 대답과 웃음도 녹음해 주세요. 녹음에 없는 짧은 소리는 발음이 불안정합니다.
원본 녹음은 `datasets` 폴더 밖에 두세요.
```powershell
engine\.venv\Scripts\python tools\prepare_dataset.py my_voice_gpt C:\녹음폴더
# datasets\my_voice_gpt\train.list 를 열어 받아쓴 문장이 실제 발음과 같은지 고칩니다
engine\.venv\Scripts\python tools\train_voice.py my_voice_gpt --name "내 목소리" --consent-type self --consent-note "2026-12-28 본인 녹음"
```
학습이 끝나면 `voices\my_voice_gpt` 가 생깁니다(`"engine": "gpt-sovits"`). 이 목소리를 쓰려면 GPT-SoVITS 엔진도 함께 켭니다.
```powershell
engine\.venv\Scripts\python tools\run_engine.py
```

### 구조
| 위치 | 내용 |
|---|---|
| `raccoon/` | 디스코드 봇 |
| `tools/` | 음성 합성 서버, 데이터 준비, 학습 |
| `engine_setup/` | 엔진(VoxCPM2, GPT-SoVITS v2ProPlus) 설치 |
| `voices/`, `datasets/`, `engine/` | 목소리, 학습 데이터, 엔진 (git 에 올리지 않음) |
| `tests/` | 봇과 도구의 자동 테스트 |

### 2024년 시도 기록
- facebook 의 mms-tts-kor 을 불러와 KSS 음성 데이터를 epochs 20회 정도 학습시킨 뒤 캐릭터 목소리를 fined tuning 하도록 설계했습니다.
- epochs 10회 결과 모델은 생성됐지만 기계음 밖에 나지 않아 학습 옵션을 튜닝 중에 있습니다.
- vocoder 로 hifi_gan 모델을 선정했으며 학습 옵션 튜닝이 끝난 후 테스트해 볼 예정입니다.
  
