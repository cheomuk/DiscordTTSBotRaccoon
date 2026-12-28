## 디스코드 TTS 봇 "Raccoon"

![다운로드](https://github.com/user-attachments/assets/d0f28f10-28d5-4baf-8a12-88a458aaf1a5)

### 제작 목적
- 기존 TTS 봇들의 목소리가 마음에 들지 않아 제작하게 되었습니다.
- 짧은 녹음으로 원하는 목소리를 등록해서 사용할 수 있습니다.

### 명령어
- 입장 : `/join` (명령어를 쓴 채널의 채팅을 읽습니다)
- 퇴장 : `/leave`
- 목소리 선택 : `/voice`
- 목소리 목록 : `/voices`
- 한 문장 읽기 : `/say`
- 건너뛰기 : `/skip`

### 실행 방법
윈도우와 NVIDIA 그래픽카드(VRAM 8GB 이상)가 필요합니다. [uv](https://docs.astral.sh/uv/) 와 git 도 설치해 주세요.

**1. 설치** (약 8GB 다운로드)
```powershell
winget install Gyan.FFmpeg
```
터미널을 새로 열고 이어서 실행합니다.
```powershell
powershell -ExecutionPolicy Bypass -File engine_setup\setup_voxcpm.ps1
uv venv -p 3.12 .venv
uv pip install -p .venv -r requirements-bot.txt
```

**2. 목소리 등록**

`voices\my_voice` 폴더를 만들고 파일 두 개를 넣습니다.
- `ref.wav` : 10~20초 정도 말한 녹음. 본인이나 허락받은 사람의 목소리만 사용해 주세요.
- `voice.json` : `voices\example.voice.json` 을 복사해서 `id`, `name`, `consent` 를 수정합니다. `id` 는 폴더 이름과 같아야 합니다.

나머지 항목은 [voices/README.md](voices/README.md) 에 있습니다.

**3. 봇 설정**

`.env.example` 을 `.env` 로 복사해서 채웁니다.
- `DISCORD_TOKEN` : 봇 토큰. Discord Developer Portal 에서 Message Content Intent 도 켜야 합니다.
- `RACCOON_DEFAULT_VOICE` : 기본 목소리의 `id`

**4. 실행**

터미널 두 개에서 하나씩 실행합니다.
```powershell
engine\voxcpm\.venv\Scripts\python tools\voxcpm_server.py
```
```powershell
.venv\Scripts\python -m raccoon
```
VRAM 을 7GB 정도 써서 게임과 같이 켜면 끊길 수 있습니다. 느리면 첫 번째 명령어 뒤에 `--steps 6` 을 붙여 주세요.

목소리를 직접 학습시키려면 [engine_setup/README.md](engine_setup/README.md) 를 참고해 주세요.

### 제작 기록
- 2024년 : facebook 의 mms-tts-kor 에 KSS 음성 데이터를 학습시켰지만 기계음밖에 나지 않았습니다.
- 2026년 12월 : 봇을 새로 만들고 음성 합성을 VoxCPM2 로 바꿨습니다. 남은 작업은 [#1](https://github.com/cheomuk/DiscordTTSBotRaccoon/issues/1) 에 있습니다.
