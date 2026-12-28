"""테스트 공용 도우미."""

import io
import wave


def make_wav(sample: bytes = b"\x01\x02") -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(32000)
        wav.writeframes(sample * 100)
    return buffer.getvalue()
