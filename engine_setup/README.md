## GPT-SoVITS 로 목소리 학습하기

기본 엔진인 VoxCPM2 는 학습이 필요 없습니다. 10분 정도 녹음해서 직접 학습시킨 목소리를 쓰고 싶을 때만 따라 하세요.

**1. 설치** (약 8GB 다운로드)
```powershell
powershell -ExecutionPolicy Bypass -File engine_setup\setup.ps1
```

**2. 녹음**

녹음 파일은 `datasets` 폴더 밖에 둡니다. "응", "네", "아니", "크크" 같은 짧은 말도 같이 녹음해 주세요. 빠지면 그 발음이 불안정합니다.

**3. 학습**
```powershell
engine\.venv\Scripts\python tools\prepare_dataset.py my_voice_gpt C:\녹음폴더
```
`datasets\my_voice_gpt\train.list` 를 열어 받아쓴 문장이 실제 발음과 다르면 고칩니다.
```powershell
engine\.venv\Scripts\python tools\train_voice.py my_voice_gpt --name "내 목소리" --consent-type self --consent-note "2026-12-28 본인 녹음"
```
끝나면 `voices\my_voice_gpt` 폴더가 생깁니다.

**4. 실행**

봇과 함께 GPT-SoVITS 엔진도 켭니다.
```powershell
engine\.venv\Scripts\python tools\run_engine.py
```
