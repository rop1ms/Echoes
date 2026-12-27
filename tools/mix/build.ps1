$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$cl = 'C:\msys64\ucrt64\bin\g++.exe'
$old = $env:PATH
try {
    $env:PATH = (Split-Path -Parent $cl) + ';' + $env:PATH
    & $cl -std=c++17 -O2 -ffast-math -fno-finite-math-only -D_WIN32_WINNT=0x0601 -shared -static -static-libgcc -static-libstdc++ -s -Wall -Wno-misleading-indentation `
        -I "$PSScriptRoot\third_party" -I "$PSScriptRoot\third_party\signalsmith-stretch" -o "$root\app\echoes_mix.dll" "$PSScriptRoot\mix.cpp"
    if ($LASTEXITCODE -ne 0) { throw 'mix build failed' }
} finally { $env:PATH = $old }
