# TripSorter setup. Everything goes inside this folder; nothing is installed system-wide.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$root = $PSScriptRoot
Set-Location -LiteralPath $root
$tmp = Join-Path $root 'setup-temp'
$py = Join-Path $root '.venv\Scripts\python.exe'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $root 'python'
$env:UV_CACHE_DIR = Join-Path $tmp 'uv-cache'
$env:PYTHONUTF8 = '1'

function Step($n, $t) { Write-Host "`n[$n/6] $t" -ForegroundColor Yellow }
function Get-File($url, $out, $sha) {
    for ($i = 1; $i -le 3; $i++) {
        try {
            if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
                & curl.exe -L --fail --retry 3 --progress-bar -o $out $url
                if ($LASTEXITCODE) { throw "download failed (curl $LASTEXITCODE)" }
            } else { Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $out }
            if ($sha -and (Get-FileHash -LiteralPath $out -Algorithm SHA256).Hash -ne $sha) { throw 'the file arrived damaged' }
            return
        } catch { if ($i -eq 3) { throw "Could not get $url : $_" }; Write-Host "  Retrying: $_" }
    }
}
function Run($exe) { & $exe @args; if ($LASTEXITCODE) { throw "$exe failed with code $LASTEXITCODE" } }

try {
    New-Item -ItemType Directory -Force $tmp, (Join-Path $root 'models'), (Join-Path $root 'tools') | Out-Null

    Step 1 'Checking the graphics driver'
    $drv = $null
    try { $drv = (& nvidia-smi --query-gpu=name,driver_version --format=csv,noheader | Select-Object -First 1) } catch { }
    if ($drv) {
        Write-Host "  $drv"
        if ([double](($drv -split ',')[-1].Trim() -replace '^(\d+\.\d+).*', '$1') -lt 572) {
            Write-Host '  This driver is old. Update it in the NVIDIA app, then run this again if the last step reports NO.' -ForegroundColor Red
        }
    } else { Write-Host '  No NVIDIA driver found. TripSorter will work, but slowly.' -ForegroundColor Red }

    Step 2 'Python (private copy)'
    $uv = Join-Path $root 'tools\uv.exe'
    if (-not (Test-Path -LiteralPath $uv)) {
        Get-File 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip' "$tmp\uv.zip"
        Expand-Archive -LiteralPath "$tmp\uv.zip" -DestinationPath "$tmp\uv" -Force
        Copy-Item (Get-ChildItem "$tmp\uv" -Recurse -Filter uv.exe | Select-Object -First 1).FullName $uv
    }
    if (-not (Test-Path -LiteralPath $py)) { Run $uv venv --python 3.12 --managed-python .venv }

    Step 3 'AI and GPU libraries (about 2 GB, the longest step)'
    & $uv pip uninstall --quiet --python $py onnxruntime-directml
    Run $uv pip install --python $py -r requirements.txt

    Step 4 'AI models'
    $m = Join-Path $root 'models'
    if (-not ((Test-Path "$m\det_10g.onnx") -and (Test-Path "$m\w600k_r50.onnx"))) {
        Get-File 'https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip' "$tmp\faces.zip" '80ffe37d8a5940d59a7384c201a2a38d4741f2f3c51eef46ebb28218a7b0ca2f'
        Expand-Archive -LiteralPath "$tmp\faces.zip" -DestinationPath "$tmp\faces" -Force
        foreach ($f in 'det_10g.onnx', 'w600k_r50.onnx') {
            Copy-Item (Get-ChildItem "$tmp\faces" -Recurse -Filter $f | Select-Object -First 1).FullName $m
        }
    }
    if (-not (Test-Path "$m\yolox_m.onnx")) {
        Get-File 'https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_m.onnx' "$tmp\yolox_m.onnx" '21ff6cfdeb53b013bac2249599e55f00bff3cfdfdab37ed7a4620818c1d15b3f'
        Move-Item -Force "$tmp\yolox_m.onnx" $m
    }

    # Best of, highlight videos and search. Everything else works without these two, so a failed download does not stop the setup.
    # GitHub limits the size of a file, so they are stored in pieces on the branch "models".
    $extra = @(@('clip_b32.onnx', 4, '0b0d741f6aa72e14e398d747bc28ed195bf78d454edf6d257943d9179dc00b64'),
               @('clip_text.onnx', 2, 'dd27efa0d1501fe1a35de7144f06bf629facb0ffab1782e7ddc5b1534196a529'))
    foreach ($x in $extra) {
        $f, $parts, $sha = $x
        if (Test-Path (Join-Path $m $f)) { continue }
        try {
            $whole = Join-Path $tmp $f
            foreach ($i in 1..$parts) { Get-File "https://raw.githubusercontent.com/Nabeeh-AlSawaf/trip_sorter/models/$f.$i" "$whole.$i" }
            $out = [IO.File]::Create($whole)
            try {
                foreach ($i in 1..$parts) { $in = [IO.File]::OpenRead("$whole.$i"); try { $in.CopyTo($out) } finally { $in.Dispose() } }
            } finally { $out.Dispose() }
            if ((Get-FileHash -LiteralPath $whole -Algorithm SHA256).Hash -ne $sha) { throw 'the file arrived damaged' }
            Move-Item -Force -LiteralPath $whole -Destination $m
        } catch { Write-Host "  $f could not be downloaded. Best of, highlight videos and search need it, everything else works without it. Run this again to retry." -ForegroundColor Yellow }
    }

    Step 5 'FFmpeg (video decoding and encoding)'
    if (-not (Test-Path 'ffmpeg\bin\ffmpeg.exe')) {
        Get-File 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip' "$tmp\ffmpeg.zip"
        Expand-Archive -LiteralPath "$tmp\ffmpeg.zip" -DestinationPath "$tmp\ffmpeg" -Force
        New-Item -ItemType Directory -Force 'ffmpeg\bin' | Out-Null
        foreach ($f in 'ffmpeg.exe', 'ffprobe.exe') {
            Copy-Item (Get-ChildItem "$tmp\ffmpeg" -Recurse -Filter $f | Select-Object -First 1).FullName 'ffmpeg\bin'
        }
    }

    Step 6 'Testing your hardware'
    & $py app\selftest.py --ai-only
    if ($LASTEXITCODE -eq 3 -and $drv) {
        Write-Host '  CUDA did not start. Switching the AI to DirectML, which also uses the GPU.' -ForegroundColor Yellow
        Run $uv pip uninstall --python $py onnxruntime-gpu
        Run $uv pip install --python $py --reinstall onnxruntime-directml
    }
    & $py app\selftest.py

    & (Join-Path $root 'app\shortcut.ps1')
    $icon = $LASTEXITCODE -eq 0
    Remove-Item -Recurse -Force -LiteralPath $tmp -ErrorAction SilentlyContinue
    if ($icon) { Write-Host "`nReady. Start TripSorter from the icon on your desktop." -ForegroundColor Green }
    else { Write-Host "`nReady, but the desktop icon could not be made. Start TripSorter with `"2 - Start TripSorter`"." -ForegroundColor Yellow }
} catch {
    Write-Host "`nSetup stopped: $_" -ForegroundColor Red
    Write-Host 'Run "1 - Install" again to continue where it left off. If it stops at the same place, copy this window''s text into an issue on GitHub.'
}
