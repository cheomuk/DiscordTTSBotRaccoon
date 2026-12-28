# VoxCPM2 음성 합성 엔진 설치 (윈도우 + NVIDIA GPU). 약 8GB 를 내려받는다. 다시 실행해도 안전하다.
# 사용: powershell -ExecutionPolicy Bypass -File engine_setup\setup_voxcpm.ps1
$ErrorActionPreference = 'Stop'
$Root = Split-Path $PSScriptRoot -Parent
$Engine = Join-Path $Root 'engine\voxcpm'
$Venv = Join-Path $Engine '.venv'
$Model = Join-Path $Engine 'model'
$Python = Join-Path $Venv 'Scripts\python.exe'
$Revision = '7936080b41163874f38610f46f438e2c0757f9fd'
$Base = "https://huggingface.co/openbmb/VoxCPM2/resolve/$Revision"

function Assert-Ok($What) { if ($LASTEXITCODE -ne 0) { throw "$What 실패 (종료 코드 $LASTEXITCODE)" } }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw 'uv 가 필요합니다. 설치 후 터미널을 새로 여세요.' }

New-Item -ItemType Directory -Force $Model | Out-Null
# 도중에 멈춰 일부만 남은 가상환경은 지우고 다시 만든다 (pyvenv.cfg 가 없으면 uv 가 덮어쓰지 않는다)
if (-not ((Test-Path -LiteralPath $Python) -and (Test-Path -LiteralPath (Join-Path $Venv 'pyvenv.cfg')))) {
    if (Test-Path -LiteralPath $Venv) {
        if (-not $Venv.EndsWith('\engine\voxcpm\.venv')) { throw "지울 수 없는 경로입니다: $Venv" }
        Remove-Item -Recurse -Force -LiteralPath $Venv
    }
    uv venv -p 3.11 $Venv; Assert-Ok '파이썬 환경 생성'
}
# 두 단계로 나눠야 한다. torchcodec 은 cu128 윈도우 휠이 없어 한 번에 설치하면 실패한다.
# 둘째 단계에서는 GPU 판 PyTorch 를 고정해 CPU 판으로 덮어쓰지 않게 한다.
uv pip install -p $Venv --torch-backend cu128 torch==2.8.0 torchaudio==2.8.0; Assert-Ok 'PyTorch 설치'
$Constraints = Join-Path $Engine 'constraints.txt'
Set-Content -LiteralPath $Constraints -Encoding ascii -Value 'torch==2.8.0+cu128', 'torchaudio==2.8.0+cu128'
uv pip install -p $Venv -c $Constraints voxcpm==2.0.3 torchcodec==0.7.0 'aiohttp>=3.14.5,<4'; Assert-Ok '패키지 설치'
& $Python -c "import sys, torch; sys.exit(0 if torch.cuda.is_available() else 1)"; Assert-Ok 'GPU 확인 (NVIDIA 드라이버를 점검하세요)'

# 큰 파일은 SHA256 까지 확인한다. 값이 없는 작은 파일은 있으면 건너뛴다.
$Files = [ordered]@{
    'config.json' = $null
    'special_tokens_map.json' = $null
    'tokenization_voxcpm2.py' = $null
    'tokenizer.json' = $null
    'tokenizer_config.json' = $null
    'audiovae.pth' = '94b5d51e107e0507d4acc976cfdadb64edd6fd06d1f751dadbf2fd1594274bf1'
    'model.safetensors' = 'f7f964cfa9da23653baec6e6f7750719977ad944ed9f95fe52fe3a620506891d'
}
foreach ($file in $Files.Keys) {
    $target = Join-Path $Model $file
    $hash = $Files[$file]
    if ((Test-Path -LiteralPath $target) -and (-not $hash -or (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -eq $hash)) { continue }
    Write-Host "$file 내려받는 중"
    # 대상에 바로 쓰지 않는다. 받은 파일이 온전한지 확인한 뒤에 바꿔 넣는다.
    curl.exe -fL --retry 3 "$Base/$file" -o "$target.part"; Assert-Ok "$file 내려받기"
    if ($hash -and (Get-FileHash -LiteralPath "$target.part" -Algorithm SHA256).Hash -ne $hash) {
        Remove-Item -LiteralPath "$target.part"
        throw "$file 의 SHA256 이 다릅니다. 다시 실행하세요."
    }
    Move-Item -Force -LiteralPath "$target.part" -Destination $target
}
Write-Host '설치 완료. 실행: engine\voxcpm\.venv\Scripts\python tools\voxcpm_server.py'
