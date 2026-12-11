# Builds the Unity demosaic plugin (Mono + IL2CPP) into ..\..\치트데이터\unity\Demosaic_*.
# Uses the Roslyn compiler that ships with the .NET SDK; no NuGet download.
# refs\mono   : Managed dlls of one Unity (Mono) game  + BepInEx 5 core
# refs\il2cpp : BepInEx\interop dlls of one Unity (IL2CPP) game
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$cheatName = -join ([char[]](0xCE58, 0xD2B8, 0xB370, 0xC774, 0xD130))   # cheat data folder name
$data = Join-Path (Split-Path -Parent (Split-Path -Parent $here)) $cheatName
$unity = Join-Path $data "unity"
$sdk = Get-ChildItem "C:\Program Files\dotnet\sdk" -Directory | Sort-Object { [version]($_.Name -replace '-.*$','') } | Select-Object -Last 1
$csc = Join-Path $sdk.FullName "Roslyn\bincore\csc.dll"
if (-not (Test-Path $csc)) { throw "Roslyn csc.dll not found under $($sdk.FullName)" }
$src = Join-Path $here "Demosaic.cs"

function Invoke-Csc($out, $refs, $extra) {
    New-Item -ItemType Directory -Force (Split-Path $out) | Out-Null
    $cargs = @("exec", $csc, "-nologo", "-noconfig", "-nostdlib+", "-target:library", "-optimize+",
              "-langversion:7.3", "-nowarn:1701,1702,618", "-out:$out") + $extra
    foreach ($r in $refs) { $cargs += "-r:$r" }
    $cargs += $src
    & dotnet @cargs
    if ($LASTEXITCODE -ne 0) { throw "compile failed: $out" }
    "built: $out"
}

# Mono (BepInEx 5)
$m = Join-Path $here "refs\mono"
$monoRefs = Get-ChildItem $m -Filter *.dll | ForEach-Object FullName
$monoRefs += Join-Path $unity "BepInEx5_x64\BepInEx\core\BepInEx.dll"
Invoke-Csc (Join-Path $unity "Demosaic_Mono\plugins\Gameloc-Demosaic\Gameloc.Demosaic.dll") $monoRefs @()

# IL2CPP (BepInEx 6)
$core = Join-Path $unity "BepInEx6_IL2CPP_x64\BepInEx\core"
$net = Join-Path $unity "BepInEx6_IL2CPP_x64\dotnet"
$i = Join-Path $here "refs\il2cpp"
$ilRefs = Get-ChildItem $i -Filter *.dll | ForEach-Object FullName
$ilRefs += @("BepInEx.Core.dll", "BepInEx.Unity.IL2CPP.dll", "Il2CppInterop.Runtime.dll", "Il2CppInterop.Common.dll") | ForEach-Object { Join-Path $core $_ }
$ilRefs += @("System.Private.CoreLib.dll", "System.Runtime.dll", "System.Collections.dll", "System.Linq.dll", "netstandard.dll", "mscorlib.dll") | ForEach-Object { Join-Path $net $_ }
Invoke-Csc (Join-Path $unity "Demosaic_IL2CPP\plugins\Gameloc-Demosaic\Gameloc.Demosaic.dll") $ilRefs @("-define:IL2CPP")
