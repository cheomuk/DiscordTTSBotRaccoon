# 음성 폴더

목소리 하나는 `voices/<id>/` 폴더 하나입니다. 봇은 시작할 때 이 폴더들을 읽습니다.
목소리를 추가하거나 고쳤다면 봇을 다시 시작해 주세요.
참조 녹음은 본인이나 동의한 사람의 목소리만 쓸 수 있습니다.

```
voices/
  raccoon/
    voice.json
    ref.wav
    gpt.ckpt      (gpt-sovits 만, 선택)
    sovits.pth    (gpt-sovits 만, 선택)
```

`example.voice.json` 을 `voices/<id>/voice.json` 으로 복사해서 시작하고 `id`, `name`, `consent` 를 고치세요. `description` 은 적으면 디스코드 `/voices` 목록에 보입니다.

| 항목 | 설명 |
| --- | --- |
| `id` | 영문 소문자, 숫자, `_`, `-` 만 사용. 폴더 이름과 같아야 합니다. |
| `engine` | `voxcpm`(기본, 생략 가능) 또는 `gpt-sovits` |
| `name`, `description` | 디스코드에 보이는 이름과 한 줄 설명 |
| `language` | 언어 코드 (예: `ko`) |
| `ref_audio` | 참조 녹음. voxcpm 은 10~20초, gpt-sovits 는 3~10초 |
| `ref_text` | 참조 녹음의 대사. gpt-sovits 는 필수. voxcpm 은 선택이지만 적으면 짧은 말이 더 정확해집니다. |
| `moods` | voxcpm 전용, 선택. 분위기별 참조 녹음 (아래) |
| `gpt_weights`, `sovits_weights` | gpt-sovits 전용 가중치 파일. 없거나 `null` 이면 기본 모델을 씁니다. |
| `speed` | gpt-sovits 말하기 속도 (1.0 이 기본) |
| `consent` | 목소리 사용 근거. `type` 은 `self`(본인), `granted`(허락받음), `licensed`(이용허락) 중 하나, `note` 에는 근거를 적습니다. |

voxcpm 목소리에 `gpt_weights`, `sovits_weights` 나 1.0 이 아닌 `speed` 를 적으면 불러오지 않습니다.
`engine` 을 적지 않으면 voxcpm 이므로, 전에 만든 GPT-SoVITS 목소리에는 `"engine": "gpt-sovits"` 를 넣어 주세요.

voxcpm 의 참조 녹음은 친구와 얘기하듯 말해 주세요. 읽는 말투로 녹음하면 읽는 말투가 그대로 나옵니다.
채팅의 괄호는 빼고 안의 글자만 읽습니다. voxcpm 이 괄호 안의 글을 말투 지시로 받아들이기 때문입니다.
gpt-sovits 는 참조 녹음의 내용을 바꿀 때 파일 이름도 바꿔야 합니다. 엔진이 같은 이름의 음성은 다시 읽지 않습니다.

파일 경로는 그 음성 폴더 기준 상대 경로만 쓸 수 있습니다.
`consent` 가 없거나 잘못되었거나 파일이 없는 목소리는 불러오지 않으며, 이유가 로그에 남습니다.

## 분위기

`moods` 를 적으면 메시지의 분위기에 맞는 녹음으로 읽습니다. 이름은 `bright`(쾌활), `normal`(보통), `low`(안 좋음)이고, 녹음마다 `ref_audio` 와 `ref_text` 를 모두 적어야 합니다.

```json
"moods": {
  "bright": {"ref_audio": "bright.wav", "ref_text": "대박, 나 드디어 해냈어!"},
  "normal": {"ref_audio": "normal.wav", "ref_text": "오늘은 집에서 좀 쉬었어."},
  "low": {"ref_audio": "low.wav", "ref_text": "요즘 좀 지쳤나 봐."}
}
```

분위기 녹음으로 읽을 때는 ㅋㅋ, ㅎㅎ, ㅠㅠ 를 읽지 않고 말투만 바꿉니다(그것만 보내면 읽습니다).
적지 않은 분위기는 `normal` 녹음을 씁니다. `normal` 도 없으면 바깥의 `ref_audio` 로 분위기 없이 읽습니다.
