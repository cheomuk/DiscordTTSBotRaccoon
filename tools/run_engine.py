"""음성 합성 엔진(GPT-SoVITS API)을 이 PC 에서만 접속 가능한 주소로 실행한다.

사용: engine/.venv/Scripts/python tools/run_engine.py
"""
import shutil
import subprocess
import sys

from engine_env import ENGINE, ROOT, engine_env

HOST, PORT = "127.0.0.1", "9880"


def main() -> int:
    # 엔진이 가중치를 바꿀 때마다 설정 파일을 덮어쓰므로 사본을 넘긴다
    config = ENGINE / "tts_infer.raccoon.yaml"
    shutil.copy2(ROOT / "engine_setup" / "tts_infer.yaml", config)
    command = [sys.executable, "-s", "api_v2.py", "-a", HOST, "-p", PORT, "-c", str(config)]
    try:
        return subprocess.run(command, cwd=ENGINE, env=engine_env()).returncode
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
