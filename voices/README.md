# 음성 폴더

목소리 하나는 `voices/<id>/` 폴더 하나입니다. 봇은 시작할 때 이 폴더들을 읽습니다.
목소리를 추가하거나 고쳤다면 봇을 다시 시작해 주세요.
참조 음성의 내용을 바꿀 때는 파일 이름도 바꿔 주세요. 엔진이 같은 이름의 음성은 다시 읽지 않습니다.

```
voices/
  raccoon/
    voice.json
    ref.wav
    gpt.ckpt      (선택)
    sovits.pth    (선택)
```

`example.voice.json` 을 `voices/<id>/voice.json` 으로 복사해서 시작하세요.

| 항목 | 설명 |
| --- | --- |
| `id` | 영문 소문자, 숫자, `_`, `-` 만 사용. 폴더 이름과 같아야 합니다. |
| `name`, `description` | 디스코드에 보이는 이름과 한 줄 설명 |
| `language` | 언어 코드 (예: `ko`) |
| `gpt_weights`, `sovits_weights` | 전용 가중치 파일. `null` 이면 기본 모델을 씁니다. |
| `ref_audio` | 참조 음성. GPT-SoVITS 는 3~10초 길이만 받습니다. |
| `ref_text` | 참조 음성의 대사 |
| `speed` | 말하기 속도 (1.0 이 기본) |
| `consent` | 목소리 사용 근거. `type` 은 `self`(본인), `granted`(허락받음), `licensed`(이용허락) 중 하나, `note` 에는 근거를 적습니다. |

파일 경로는 그 음성 폴더 기준 상대 경로만 쓸 수 있습니다.
`consent` 가 없거나 잘못되었거나 파일이 없는 목소리는 불러오지 않으며, 이유가 로그에 남습니다.
