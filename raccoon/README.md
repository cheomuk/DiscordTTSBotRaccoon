# 라쿤 TTS 봇

디스코드 채팅을 캐릭터 목소리로 읽어 주는 봇입니다.
음성 합성은 따로 실행하는 서버가 맡고, 봇은 HTTP 로만 통신합니다. 목소리마다 `voice.json` 의 `engine` 으로 고릅니다.

| engine | 서버 | 주소 설정 | 재생 |
| --- | --- | --- | --- |
| `voxcpm` (기본) | `tools/voxcpm_server.py` | `TTS_VOXCPM_URL` | 만드는 대로 바로 재생 |
| `gpt-sovits` | GPT-SoVITS `api_v2.py` (`tools/run_engine.py`) | `TTS_ENGINE_URL` | 다 만든 뒤 재생 |

설치와 서버 실행 방법은 저장소 루트의 `README.md` 를 보세요.

## 준비

1. ffmpeg 를 설치하고 PATH 에 추가합니다.
2. 디스코드 개발자 포털의 Bot 설정에서 **Message Content Intent** 를 켭니다.
3. 봇을 초대할 때 `bot`, `applications.commands` 범위와 채널 보기, 메시지 보내기, 연결, 말하기 권한을 줍니다.
4. 저장소 루트에서 실행합니다.

```
uv venv -p 3.12 .venv
uv pip install -p .venv -r requirements-bot.txt
copy .env.example .env      (토큰 입력)
.venv\Scripts\python -m raccoon
```

목소리 추가 방법은 `voices/README.md` 를 보세요.

## 명령

| 명령 | 설명 |
| --- | --- |
| `/join` | 내 음성 채널에 들어오고, 명령을 쓴 채널의 메시지를 읽습니다. |
| `/leave` | 음성 채널에서 나갑니다. |
| `/voice` | 내 목소리를 고릅니다 (서버별로 저장). |
| `/voices` | 목소리 목록을 봅니다. |
| `/say` | 문장을 한 번 읽습니다. |
| `/skip` | 지금 읽는 문장을 건너뜁니다. |
