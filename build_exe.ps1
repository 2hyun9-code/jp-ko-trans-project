# 자동번역기.exe 만들기 (PyInstaller)
#   사용: powershell -ExecutionPolicy Bypass -File build_exe.ps1 [-Out <폴더>]
#   기본 출력: 바탕화면\번역기\자동번역기.exe (+ _internal 폴더)
param(
    [string]$Out = (Join-Path ([Environment]::GetFolderPath("Desktop")) "번역기")
)
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Build = Join-Path $env:LOCALAPPDATA "GamelocBuild"
$Py = Join-Path $Build "venv\Scripts\python.exe"
$Name = "자동번역기"

if (-not (Test-Path $Py)) {
    Write-Host "빌드용 파이썬 환경을 만듭니다 (한 번만)..."
    New-Item -ItemType Directory -Force $Build | Out-Null
    python -m venv (Join-Path $Build "venv")
    & $Py -m pip install --upgrade pip -q
    & $Py -m pip install -q "UnityPy==1.25.4" "TypeTreeGeneratorAPI==0.0.10" openpyxl click certifi pillow pywebview pyinstaller
}

$Dist = Join-Path $Build "dist"
& $Py -m PyInstaller --noconfirm --clean --windowed --name $Name `
    --distpath $Dist --workpath (Join-Path $Build "work") --specpath $Build `
    --paths $Here `
    --add-data "$Here\gameloc\web;gameloc\web" `
    --add-data "$Here\gameloc\bundled;gameloc\bundled" `
    --collect-submodules gameloc `
    --collect-all UnityPy --collect-all TypeTreeGeneratorAPI --collect-all webview `
    --collect-data certifi `
    (Join-Path $Here "gameloc\app.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 실패 ($LASTEXITCODE)" }

# 결과를 출력 폴더로: 실행 중이면 덮어쓸 수 없으니 먼저 끄세요.
New-Item -ItemType Directory -Force $Out | Out-Null
$Src = Join-Path $Dist $Name
if (Test-Path (Join-Path $Out "_internal")) { Remove-Item -Recurse -Force (Join-Path $Out "_internal") }
Copy-Item -Recurse -Force (Join-Path $Src "*") $Out
Copy-Item -Force (Join-Path $Here "LICENSE"), (Join-Path $Here "THIRD-PARTY-NOTICES.txt") $Out
Write-Host "완료: $(Join-Path $Out "$Name.exe")"
