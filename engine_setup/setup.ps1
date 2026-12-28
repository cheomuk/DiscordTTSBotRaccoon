# 음성 합성 엔진 설치 (윈도우 + NVIDIA GPU). 약 8GB 를 내려받는다. 다시 실행해도 안전하다.
# 사용: powershell -ExecutionPolicy Bypass -File engine_setup\setup.ps1
$ErrorActionPreference = 'Stop'
$Root = Split-Path $PSScriptRoot -Parent
$Engine = Join-Path $Root 'engine\GPT-SoVITS'
$Venv = Join-Path $Root 'engine\.venv'
$Commit = '6d51ffceafbf240145619af4c92408a6e54b7924'
$Models = 'https://huggingface.co/lj1995/GPT-SoVITS/resolve/main'

function Assert-Ok($What) { if ($LASTEXITCODE -ne 0) { throw "$What 실패 (종료 코드 $LASTEXITCODE)" } }

foreach ($tool in 'git', 'uv', 'ffmpeg') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool 이(가) 필요합니다. 설치 후 터미널을 새로 여세요." }
}

if (-not (Test-Path $Engine)) {
    git init -q $Engine; Assert-Ok 'git init'
    git -C $Engine remote add origin https://github.com/RVC-Boss/GPT-SoVITS.git
}
git -C $Engine fetch -q --depth 1 origin $Commit; Assert-Ok '엔진 내려받기'
git -C $Engine checkout -q $Commit; Assert-Ok '엔진 버전 고정'

if (-not (Test-Path $Venv)) { uv venv -p 3.11 $Venv; Assert-Ok '파이썬 환경 생성' }
# PyTorch 와 나머지를 한 번에 설치해야 한다. 나누면 뒤 단계가 GPU 판을 CPU 판으로 덮어쓴다.
uv pip install -p $Venv --torch-backend cu128 torch==2.7.1 torchaudio==2.7.1 -r (Join-Path $PSScriptRoot 'requirements-engine.txt'); Assert-Ok '패키지 설치'
& (Join-Path $Venv 'Scripts\python.exe') -c "import sys, torch; sys.exit(0 if torch.cuda.is_available() else 1)"; Assert-Ok 'GPU 확인 (NVIDIA 드라이버를 점검하세요)'
& (Join-Path $Venv 'Scripts\python.exe') -c "import sys, nltk; sys.exit(0 if all([nltk.download(n) for n in ('averaged_perceptron_tagger', 'averaged_perceptron_tagger_eng', 'cmudict')]) else 1)"; Assert-Ok '영어 발음 자료 내려받기'
New-Item -ItemType Directory -Force (Join-Path $Engine 'GPT_SoVITS/pretrained_models/fast_langdetect') | Out-Null

$Files = @(
    'v2Pro/s2Gv2ProPlus.pth', 'v2Pro/s2Dv2ProPlus.pth', 'sv/pretrained_eres2netv2w24s4ep4.ckpt', 's1v3.ckpt',
    'chinese-hubert-base/pytorch_model.bin', 'chinese-hubert-base/config.json', 'chinese-hubert-base/preprocessor_config.json',
    'chinese-roberta-wwm-ext-large/pytorch_model.bin', 'chinese-roberta-wwm-ext-large/config.json', 'chinese-roberta-wwm-ext-large/tokenizer.json'
)
foreach ($file in $Files) {
    $target = Join-Path $Engine "GPT_SoVITS/pretrained_models/$file"
    if (Test-Path $target) { continue }
    New-Item -ItemType Directory -Force (Split-Path $target) | Out-Null
    curl.exe -fL --retry 3 "$Models/$file" -o "$target.part"; Assert-Ok "$file 내려받기"
    Move-Item "$target.part" $target
}
Write-Host '설치 완료'
