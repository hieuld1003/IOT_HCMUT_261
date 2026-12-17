# Build va nap song song ca 3 mach ESP32-S3 (slots_node, gate_node, display_node)
# Cach dung:
#   .\nap_tat_ca.ps1                -> Build ca 3 + Nap song song ca 3 cung luc
#   .\nap_tat_ca.ps1 -Sequential    -> Build ca 3 + Nap lan luot tung mach
#   .\nap_tat_ca.ps1 -BuildOnly     -> Chi build kiem tra, khong nap
#   .\nap_tat_ca.ps1 -SkipPortCheck -> Bo qua kiem tra cong COM truoc khi nap

[CmdletBinding()]
param(
    [switch]$Sequential,
    [switch]$BuildOnly,
    [switch]$SkipPortCheck
)

$ErrorActionPreference = "Continue"

$ProjectDir = $PSScriptRoot
$IniPath = Join-Path $ProjectDir "platformio.ini"
$TargetEnvs = @("slots_node", "gate_node", "display_node")

function Resolve-PioExe {
    $candidates = @(
        "C:\.platformio\penv\Scripts\pio.exe",
        (Join-Path $env:USERPROFILE ".platformio\penv\Scripts\pio.exe")
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) {
            return $c
        }
    }
    $cmd = Get-Command pio -ErrorAction SilentlyContinue
    if ($cmd) {
        return $cmd.Source
    }
    Write-Host "[LOI] Khong tim thay pio.exe! Kiem tra lai PlatformIO." -ForegroundColor Red
    exit 1
}

function Get-UploadPortsFromIni {
    param(
        [string]$Path,
        [string[]]$Envs
    )
    $map = @{}
    foreach ($e in $Envs) {
        $map[$e] = "(auto)"
    }
    if (-not (Test-Path -LiteralPath $Path)) {
        return $map
    }
    $currentEnv = $null
    foreach ($rawLine in (Get-Content -LiteralPath $Path)) {
        $line = $rawLine.Trim()
        if ($line -match '^\[env:([^\]]+)\]$') {
            $currentEnv = $Matches[1].Trim()
        } elseif ($line -match '^\[') {
            $currentEnv = $null
        } elseif ($currentEnv -and $map.ContainsKey($currentEnv) -and ($line -match '^upload_port\s*=\s*([^\s;#]+)')) {
            $map[$currentEnv] = $Matches[1].Trim()
        }
    }
    return $map
}

function Test-SerialPortFree {
    param([string]$PortName)
    $sp = $null
    try {
        $sp = New-Object System.IO.Ports.SerialPort($PortName, 115200)
        $sp.DtrEnable = $false
        $sp.RtsEnable = $false
        $sp.Open()
        return $true
    } catch {
        return $false
    } finally {
        if ($sp -and $sp.IsOpen) { $sp.Close() }
        if ($sp) { $sp.Dispose() }
    }
}

$pioExe = Resolve-PioExe
$portMap = Get-UploadPortsFromIni -Path $IniPath -Envs $TargetEnvs
$availablePorts = [System.IO.Ports.SerialPort]::GetPortNames()
$missing = @()
$locked = @()

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  SMART PARKING - BUILD & NAP 3 MACH ESP-NOW" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "Project : $ProjectDir"
Write-Host "PIO     : $pioExe"
Write-Host ""
Write-Host "[1/3] Kiem tra cong COM theo platformio.ini:" -ForegroundColor Yellow

foreach ($envName in $TargetEnvs) {
    $port = $portMap[$envName]
    $isPresent = ($port -eq "(auto)") -or ($availablePorts -contains $port)
    if ($isPresent) {
        if (($port -ne "(auto)") -and (-not $BuildOnly) -and (-not (Test-SerialPortFree -PortName $port))) {
            Write-Host ("  [KHOA]  {0,-14} -> {1} (dang bi app khac chiem!)" -f $envName, $port) -ForegroundColor Red
            $locked += "$envName ($port)"
        } else {
            Write-Host ("  [OK]    {0,-14} -> {1}" -f $envName, $port) -ForegroundColor Green
        }
    } else {
        Write-Host ("  [THIEU] {0,-14} -> {1}" -f $envName, $port) -ForegroundColor Red
        $missing += "$envName ($port)"
    }
}

$portsSummary = if ($availablePorts.Count -gt 0) { $availablePorts -join ", " } else { "(khong thay cong nao)" }
Write-Host "  COM dang ket noi: $portsSummary" -ForegroundColor DarkGray

if ((($missing.Count -gt 0) -or ($locked.Count -gt 0)) -and (-not $SkipPortCheck) -and (-not $BuildOnly)) {
    Write-Host ""
    if ($missing.Count -gt 0) {
        Write-Host "[DUNG] Chua thay du cong COM: $($missing -join ', ')" -ForegroundColor Red
        Write-Host "  - Kiem tra lai day USB hoac so COM trong platformio.ini"
    }
    if ($locked.Count -gt 0) {
        Write-Host "[DUNG] Cong COM dang bi chiem quyen truy cap: $($locked -join ', ')" -ForegroundColor Red
        Write-Host "  - Tat cua so Backend (run_backend / uvicorn) va dong tat ca Serial Monitor truoc khi nap!"
    }
    Write-Host "  - Hoac them -SkipPortCheck neu muon ep chay"
    exit 1
}

Write-Host ""
Write-Host "[2/3] Dang build ca 3 environment (slots_node, gate_node, display_node)..." -ForegroundColor Yellow
$buildSw = [System.Diagnostics.Stopwatch]::StartNew()
& $pioExe run -d $ProjectDir -e slots_node -e gate_node -e display_node
$buildExit = $LASTEXITCODE
$buildSw.Stop()

if ($buildExit -ne 0) {
    Write-Host ""
    Write-Host ("[LOI] Build that bai (exit code $buildExit). Dung nap.") -ForegroundColor Red
    exit $buildExit
}
Write-Host ("[OK] Build thanh cong ca 3 mach trong {0:N1}s." -f $buildSw.Elapsed.TotalSeconds) -ForegroundColor Green

if ($BuildOnly) {
    Write-Host ""
    Write-Host "[DONE] Che do -BuildOnly: bo qua buoc nap firmware." -ForegroundColor Cyan
    exit 0
}

Write-Host ""
$uploadSw = [System.Diagnostics.Stopwatch]::StartNew()
$results = @()

if ($Sequential) {
    Write-Host "[3/3] Dang nap lan luot tung mach..." -ForegroundColor Yellow
    foreach ($envName in $TargetEnvs) {
        $port = $portMap[$envName]
        Write-Host "  -> Uploading $envName ($port)..." -ForegroundColor Cyan
        & $pioExe run -d $ProjectDir -e $envName -t upload
        $code = $LASTEXITCODE
        $results += [PSCustomObject]@{
            Env      = $envName
            Port     = $port
            ExitCode = $code
            Output   = ""
        }
    }
} else {
    Write-Host "[3/3] Dang nap SONG SONG ca 3 mach cung luc (nho dong het Serial Monitor)..." -ForegroundColor Yellow
    $jobMap = @{}
    $pendingJobs = @()

    foreach ($envName in $TargetEnvs) {
        $port = $portMap[$envName]
        $job = Start-Job -ArgumentList $pioExe, $ProjectDir, $envName, $port -ScriptBlock {
            param($Exe, $Proj, $EnvName, $Port)
            $ErrorActionPreference = "Continue"
            $outLines = & $Exe run -d $Proj -e $EnvName -t upload 2>&1
            $code = $LASTEXITCODE
            [PSCustomObject]@{
                Env      = $EnvName
                Port     = $Port
                ExitCode = $code
                Output   = ($outLines | Out-String)
            }
        }
        $jobMap[$job.Id] = $envName
        $pendingJobs += $job
        Write-Host ("  -> Da bat dau upload {0,-14} ({1})" -f $envName, $port) -ForegroundColor DarkCyan
    }

    while ($pendingJobs.Count -gt 0) {
        $done = Wait-Job -Job $pendingJobs -Any
        $res = Receive-Job -Job $done
        Remove-Job -Job $done -Force
        $pendingJobs = @($pendingJobs | Where-Object { $_.Id -ne $done.Id })

        if ($null -eq $res) {
            $envLabel = $jobMap[$done.Id]
            $results += [PSCustomObject]@{
                Env      = $envLabel
                Port     = $portMap[$envLabel]
                ExitCode = 1
                Output   = "Job failed without output."
            }
            Write-Host ("  [FAIL] {0,-14} -> Khong co output" -f $envLabel) -ForegroundColor Red
        } else {
            $results += $res
            if ($res.ExitCode -eq 0) {
                Write-Host ("  [OK]   {0,-14} ({1}) nap xong!" -f $res.Env, $res.Port) -ForegroundColor Green
            } else {
                Write-Host ("  [FAIL] {0,-14} ({1}) loi exit code {2}" -f $res.Env, $res.Port, $res.ExitCode) -ForegroundColor Red
            }
        }
    }
}

$uploadSw.Stop()
$failed = @($results | Where-Object { $_.ExitCode -ne 0 })

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ("  KET QUA NAP ({0:N1}s)" -f $uploadSw.Elapsed.TotalSeconds) -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
foreach ($r in $results) {
    $tag = if ($r.ExitCode -eq 0) { "PASS" } else { "FAIL" }
    $color = if ($r.ExitCode -eq 0) { "Green" } else { "Red" }
    Write-Host ("  [{0}] {1,-14} ({2})" -f $tag, $r.Env, $r.Port) -ForegroundColor $color
}

if ($failed.Count -gt 0) {
    Write-Host ""
    Write-Host "--- CHI TIET LOI ---" -ForegroundColor Red
    foreach ($f in $failed) {
        Write-Host ">>> $($f.Env) ($($f.Port)):" -ForegroundColor Red
        if ($f.Output) {
            Write-Host $f.Output
        }
    }
    Write-Host "Goi y: Neu bao 'Access is denied' / 'could not open port', hay dong Serial Monitor roi chay lai." -ForegroundColor Yellow
    exit 1
}

Write-Host ""
Write-Host "Mo Serial Monitor thu cong cho tung mach (115200 baud):" -ForegroundColor Yellow
foreach ($envName in $TargetEnvs) {
    Write-Host ("  {0,-14} ({1,-5}) : `"$pioExe`" device monitor -d `"$ProjectDir`" -e {0}" -f $envName, $portMap[$envName])
}
Write-Host ""
exit 0
