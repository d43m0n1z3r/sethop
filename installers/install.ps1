# sethop automated setup for Windows
#
# Installs Cloudflare WARP, openhop, unified sethop CLI/dashboard, and
# toggle/uninstall scripts. All sethop files and openhop.exe are SHA-256 verified against
# the pinned release metadata before use.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File installers\install.ps1
#   powershell -ExecutionPolicy Bypass -File installers\install.ps1 -Account
#   powershell -ExecutionPolicy Bypass -File installers\install.ps1 -NoWarp
#   powershell -ExecutionPolicy Bypass -File installers\install.ps1 -OpenhopSha256 <hex>
#   powershell -ExecutionPolicy Bypass -File installers\install.ps1 -AllowUnverifiedOpenhop

param(
    [switch]$Account,
    [switch]$NoWarp,
    [switch]$Rootless,
    [ValidateSet("", "warp", "proxy", "pool")]
    [string]$Backend = "",
    [string]$Proxy = "",
    [switch]$LegacyOpenhop,
    [switch]$SkipDashboard,
    [string]$OpenhopSha256 = "",
    [switch]$AllowUnverifiedOpenhop,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

if ($Help) {
    Write-Host @"
sethop automated setup (Windows)

Usage:
  install.ps1 [options]

Options:
  -Account                 Install without routing (paid OpenCode accounts)
  -NoWarp                  Skip WARP and openhop routing setup
  -Rootless                Install native opencode.cmd shim without Admin, WARP, or openhop.exe
  -Backend <name>          Select router backend: warp, proxy, or pool
  -Proxy <url>             Default proxy URL for native shim (e.g. http://127.0.0.1:1080)
  -LegacyOpenhop           Download and install legacy openhop.exe
  -SkipDashboard           Do not install the dashboard launcher alias (sethop-dash)
  -OpenhopSha256 <hex>     Override the pinned openhop.exe SHA-256
  -AllowUnverifiedOpenhop  Explicitly skip openhop.exe hash verification
  -Help                    Show this help and exit
"@
    exit 0
}

# ---------------------------------------------------------------- styling
function Write-Step([string]$Num, [string]$Msg) {
    Write-Host ""
    Write-Host "[$Num] " -ForegroundColor Cyan -NoNewline
    Write-Host $Msg -ForegroundColor White
}
function Write-Ok([string]$Msg)   { Write-Host "  ● $Msg" -ForegroundColor Green }
function Write-Warn([string]$Msg) { Write-Host "  ◐ $Msg" -ForegroundColor Yellow }
function Write-Muted([string]$Msg){ Write-Host "  $Msg" -ForegroundColor DarkGray }
function Write-Fail([string]$Msg) {
    Write-Host "  ✕ $Msg" -ForegroundColor Red
    exit 1
}

function Write-Box([string]$Line1, [string]$Line2 = "") {
    $w = 58
    $bar = "─" * $w
    Write-Host ""
    Write-Host "╭$bar╮" -ForegroundColor DarkGray
    $p1 = $Line1.PadRight($w - 4)
    Write-Host "│  " -ForegroundColor DarkGray -NoNewline
    Write-Host $p1 -ForegroundColor White -NoNewline
    Write-Host "  │" -ForegroundColor DarkGray
    if ($Line2 -ne "") {
        $p2 = $Line2.PadRight($w - 4)
        Write-Host "│  " -ForegroundColor DarkGray -NoNewline
        Write-Host $p2 -ForegroundColor Gray -NoNewline
        Write-Host "  │" -ForegroundColor DarkGray
    }
    Write-Host "╰$bar╯" -ForegroundColor DarkGray
}

# ---------------------------------------------------------------- constants
$scriptDir = $PSScriptRoot
$shareDir = "$env:LOCALAPPDATA\sethop"
$openhopExe = "$shareDir\openhop.exe"
$repoRawBase = if ($env:SETHOP_RELEASE_BASE) { $env:SETHOP_RELEASE_BASE.TrimEnd("/") } else { "https://raw.githubusercontent.com/d43m0n1z3r/sethop/main" }
$openhopUrl = "https://openhop.cfd/download/openhop.exe"
$SethopReleaseJsonSha256 = "4f8da143f05fe7bc0e030f1453347c54da31736e65bdf62d37a40650f8990b86"

$isRootless = $Rootless -or ($Backend -eq "proxy")
if ($isRootless -and -not $Backend) { $Backend = "proxy" }
$skipRouting = $Account -or $NoWarp -or $isRootless
$modeLabel = if ($Account) { "account" } elseif ($NoWarp) { "no-warp" } else { "unlimited" }

# ---------------------------------------------------------------- helpers
function Get-Sha256([string]$Path) {
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
}

function Assert-Sha256([string]$Path, [string]$Expected, [string]$Label) {
    $actual = Get-Sha256 $Path
    $want = $Expected.Trim().ToLowerInvariant()
    if ($actual -ne $want) {
        Write-Fail "SHA-256 mismatch for ${Label}: expected $want, got $actual"
    }
}

function Test-WindowsStorePythonStub([string]$Path) {
    if (-not $Path) { return $false }
    $norm = $Path.Replace("/", "\").ToLowerInvariant()
    return ($norm -like "*\microsoft\windowsapps\*") -or ($norm -like "*\windowsapps\python*.exe")
}

function Find-Python3 {
    $candidates = @()
    $py = Get-Command "py" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($py -and -not (Test-WindowsStorePythonStub $py.Source)) {
        $candidates += @{ Exe = $py.Source; Prefix = @("-3") }
    }
    foreach ($name in @("python", "python3")) {
        $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
        foreach ($cmd in $cmds) {
            if ($cmd.Source -and -not (Test-WindowsStorePythonStub $cmd.Source)) {
                $candidates += @{ Exe = $cmd.Source; Prefix = @() }
            }
        }
    }
    foreach ($cand in $candidates) {
        try {
            $out = & $cand.Exe @($cand.Prefix + @("-c", "import sys; print(sys.version_info[0])")) 2>$null
            if ($LASTEXITCODE -eq 0 -and ($out | Out-String).Trim() -eq "3") { return $cand }
        } catch { }
    }
    return $null
}

$script:Py = Find-Python3
if (-not $script:Py) {
    Write-Fail "Python 3.9+ is required (Microsoft Store WindowsApps aliases are skipped). Install with 'winget install -e --id Python.Python.3.12' or from https://www.python.org/downloads/ and re-run."
}

function Register-SethopUninstallEntry([string]$Version, [string]$InstallDir) {
    # Per-user HKCU Add/Remove Programs entry (never requires Administrator).
    $regPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\sethop"
    try {
        New-Item -Path $regPath -Force | Out-Null
        Set-ItemProperty -Path $regPath -Name "DisplayName" -Value "sethop"
        Set-ItemProperty -Path $regPath -Name "DisplayVersion" -Value $Version
        Set-ItemProperty -Path $regPath -Name "Publisher" -Value "sethop"
        Set-ItemProperty -Path $regPath -Name "InstallLocation" -Value $InstallDir
        Set-ItemProperty -Path $regPath -Name "UninstallString" -Value "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$InstallDir\uninstall.ps1`""
        Set-ItemProperty -Path $regPath -Name "NoModify" -Value 1 -Type DWord
        Set-ItemProperty -Path $regPath -Name "NoRepair" -Value 1 -Type DWord
        Write-Ok "Registered per-user uninstall entry (Add/Remove Programs)"
    } catch {
        Write-Warn "Could not register per-user uninstall entry: $_"
    }
}

function Invoke-Python {
    param([string[]]$PyArgs)
    & $script:Py.Exe @($script:Py.Prefix + $PyArgs)
    return $LASTEXITCODE
}

function Invoke-SethopModule {
    param([string]$Root, [string[]]$SethopArgs)
    $oldPyPath = $env:PYTHONPATH
    $env:PYTHONPATH = if ($oldPyPath) { "$Root;$oldPyPath" } else { $Root }
    try {
        & $script:Py.Exe @($script:Py.Prefix + @("-m", "sethop") + $SethopArgs)
        return $LASTEXITCODE
    } finally {
        $env:PYTHONPATH = $oldPyPath
    }
}

function Get-ReleaseSource {
    # Verify and stage the release tree (local checkout or verified download).
    $localRoot = if ($scriptDir) { Split-Path -Parent $scriptDir } else { $null }
    if ($localRoot -and (Test-Path (Join-Path $localRoot "release.json")) -and (Test-Path (Join-Path $localRoot "sethop\__main__.py"))) {
        Assert-Sha256 (Join-Path $localRoot "release.json") $SethopReleaseJsonSha256 "release.json"
        $release = Get-Content -Raw -Path (Join-Path $localRoot "release.json") | ConvertFrom-Json
        Write-Ok "Using local source tree ($localRoot)"
        return @{ Dir = $localRoot; Release = $release; Temp = $null; Version = $release.version }
    }

    $tmp = Join-Path $env:TEMP ("sethop-release-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    Write-Muted "Fetching release manifest & verified files..."
    $relPath = Join-Path $tmp "release.json"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri "$repoRawBase/release.json" -OutFile $relPath -UseBasicParsing
    } catch {
        Write-Fail "Could not download release.json: $_"
    }
    Assert-Sha256 $relPath $SethopReleaseJsonSha256 "release.json"
    $release = Get-Content -Raw -Path $relPath | ConvertFrom-Json
    foreach ($prop in $release.files.PSObject.Properties) {
        $rel = [string]$prop.Name
        $digest = [string]$prop.Value
        if ($rel.StartsWith("/") -or $rel -match '(^|/)\.\.(/|$)') {
            Write-Fail "Unsafe path in release.json: $rel"
        }
        $dest = Join-Path $tmp ($rel -replace "/", "\")
        $parent = Split-Path -Parent $dest
        if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
        try {
            Invoke-WebRequest -Uri "$repoRawBase/$rel" -OutFile $dest -UseBasicParsing
        } catch {
            Write-Fail "Could not download ${rel}: $_"
        }
        Assert-Sha256 $dest $digest $rel
    }
    Write-Ok "Release files downloaded & verified against release.json"
    return @{ Dir = $tmp; Release = $release; Temp = $tmp; Version = $release.version }
}

function Install-SethopFiles([hashtable]$Source) {
    $sethopArgs = @("install-files", "--source", $Source.Dir, "--mode", $modeLabel)
    if ($Backend) { $sethopArgs += @("--backend", $Backend) }
    if ($isRootless) { $sethopArgs += "--rootless" }
    if ($SkipDashboard) { $sethopArgs += "--skip-dashboard" }
    $rc = Invoke-SethopModule $Source.Dir $sethopArgs
    if ($Source.Temp -and (Test-Path $Source.Temp)) {
        Remove-Item -Recurse -Force $Source.Temp -ErrorAction SilentlyContinue
    }
    if ($rc -ne 0) { Write-Fail "Failed to install verified sethop files" }

    # Add the install directory to the user PATH so sethop/sethop-dash work.
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) { $userPath = "" }
    $parts = $userPath.Split(";") | Where-Object { $_ -ne "" }
    if ($parts -notcontains $shareDir) {
        $newPath = ($parts + $shareDir) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        Write-Warn "Added $shareDir to user PATH (open a new terminal to use sethop)"
    }

    if (-not $SkipDashboard) {
        $pyCheck = Invoke-Python @("-c", "import blessed")
        if ($pyCheck -ne 0) {
            Write-Warn "Python package 'blessed' is missing (interactive dashboard requires: pip install blessed)"
        } else {
            Write-Ok "Python dependency 'blessed' ready"
        }
    } else {
        Write-Muted "Dashboard installation skipped (-SkipDashboard)"
    }
}

function Find-WarpCli {
    $cmd = Get-Command warp-cli.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        "$env:ProgramFiles\Cloudflare\Cloudflare WARP\warp-cli.exe",
        "$env:LOCALAPPDATA\Cloudflare\Cloudflare WARP\warp-cli.exe"
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    return $null
}

Write-Box "sethop  ·  automated setup (windows)" "https://openhop.cfd  ·  mode: $modeLabel"

# ---------------------------------------------------------------- 1: prerequisites
Write-Step "1/5" "Checking prerequisites"

$osVersion = [Environment]::OSVersion.Version
if ($osVersion.Major -lt 10) {
    Write-Fail "Windows 10 or 11 (64-bit) is required"
}
if (-not [Environment]::Is64BitOperatingSystem) {
    Write-Fail "64-bit Windows is required"
}
if ($skipRouting) {
    Write-Ok "Platform: Windows $($osVersion.Major) (x64)"
} else {
    $isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $isAdmin) {
        Write-Fail "Run this script from an Administrator PowerShell window (or use -Account/-NoWarp without admin)"
    }
    Write-Ok "Platform: Windows $($osVersion.Major) (x64, elevated)"
}
Write-Ok "Python: $($script:Py.Exe)"

$source = Get-ReleaseSource
Write-Ok "Release metadata: sethop $($source.Version)"

# ---------------------------------------------------------------- account / no-warp / rootless path
if ($skipRouting) {
    if ($isRootless) {
        Write-Step "2/2" "Installing sethop (rootless native shim)"
        Write-Muted "Rootless mode ($Backend) — skipping Admin, WARP, and openhop.exe"
        Install-SethopFiles $source
        Register-SethopUninstallEntry $source.Version $shareDir
        $env:SETHOP_BACKEND = $Backend
        $env:SETHOP_ROOTLESS = "1"
        if ($Proxy) { $env:SETHOP_PROXY_URL = $Proxy }
        Invoke-SethopModule $shareDir @("toggle", "unlimited") | Out-Null
        if ((Invoke-SethopModule $shareDir @("desktop", "enable")) -eq 0) {
            Write-Ok "OpenCode Desktop routing & slash commands enabled"
        }
        Write-Box "Setup complete  ·  rootless mode" "No Admin required — run sethop to monitor"
    } else {
        Write-Step "2/2" "Installing sethop (no routing)"
        Write-Muted "Routing skipped ($modeLabel mode) — user-local only, no Administrator required"
        Install-SethopFiles $source
        Register-SethopUninstallEntry $source.Version $shareDir
        Write-Box "Setup complete  ·  $modeLabel mode" "Switch later with: toggle.ps1 unlimited"
    }
    exit 0
}

# ---------------------------------------------------------------- 2: WARP
Write-Step "2/5" "Installing Cloudflare WARP"

$warpPath = Find-WarpCli
if ($warpPath) {
    Write-Ok "warp-cli already installed ($warpPath)"
} else {
    $warpUrl = "https://1111-releases.cloudflareclient.com/windows/Cloudflare_WARP_Release-x64.msi"
    $warpInstaller = Join-Path $env:TEMP "Cloudflare_WARP_Release-x64.msi"
    Write-Muted "Downloading $warpUrl..."
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $warpUrl -OutFile $warpInstaller -UseBasicParsing
    } catch {
        Write-Fail "Failed to download WARP installer: $_"
    }

    Write-Muted "Running silent MSI installer..."
    $proc = Start-Process msiexec.exe -ArgumentList "/i `"$warpInstaller`" /quiet /norestart" -Wait -PassThru
    Remove-Item $warpInstaller -ErrorAction SilentlyContinue
    if ($proc.ExitCode -ne 0 -and $proc.ExitCode -ne 3010) {
        Write-Fail "Cloudflare WARP MSI exited with code $($proc.ExitCode)"
    }
    $warpPath = Find-WarpCli
    if ($proc.ExitCode -eq 3010) {
        Write-Warn "Cloudflare WARP installed (reboot may be required)"
    } else {
        Write-Ok "Cloudflare WARP installed"
    }
}

# ---------------------------------------------------------------- 3: openhop
Write-Step "3/5" "Downloading openhop"

New-Item -ItemType Directory -Force -Path $shareDir | Out-Null
$expectedOpenhopSha = if ($OpenhopSha256) { $OpenhopSha256.Trim().ToLowerInvariant() } else { [string]$source.Release.upstream.openhop.windows_exe.sha256 }
if ($expectedOpenhopSha -notmatch '^[0-9a-f]{64}$' -and -not $AllowUnverifiedOpenhop) {
    Write-Fail "No valid openhop.exe SHA-256 pin in release metadata — refusing unpinned download"
}

$needDownload = -not (Test-Path $openhopExe)
if (-not $needDownload -and -not $AllowUnverifiedOpenhop) {
    $actualExisting = Get-Sha256 $openhopExe
    if ($actualExisting -ne $expectedOpenhopSha) {
        Write-Warn "Existing openhop.exe does not match pinned SHA-256 — re-downloading"
        Remove-Item -Force $openhopExe
        $needDownload = $true
    } else {
        Write-Ok "openhop.exe already present & verified ($openhopExe)"
    }
}
if ($needDownload) {
    $tmpExe = "$openhopExe.tmp"
    Write-Muted "Downloading $openhopUrl..."
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $openhopUrl -OutFile $tmpExe -UseBasicParsing
    } catch {
        Remove-Item -Force $tmpExe -ErrorAction SilentlyContinue
        Write-Fail "Failed to download openhop.exe: $_"
    }
    if ($AllowUnverifiedOpenhop) {
        Write-Warn "Skipping openhop.exe SHA-256 verification (-AllowUnverifiedOpenhop)"
    } else {
        $actualTmpSha = Get-Sha256 $tmpExe
        if ($actualTmpSha -ne $expectedOpenhopSha) {
            Remove-Item -Force $tmpExe -ErrorAction SilentlyContinue
            Write-Fail "SHA-256 mismatch for openhop.exe: expected $expectedOpenhopSha, got $actualTmpSha"
        }
        Write-Ok "openhop.exe SHA-256 verified ($($expectedOpenhopSha.Substring(0, 12))…)"
    }
    Move-Item -Force $tmpExe $openhopExe
    Write-Ok "Downloaded openhop.exe"
}

# ---------------------------------------------------------------- 4: sethop CLI & dashboard
Write-Step "4/5" "Installing sethop CLI & dashboard"

Install-SethopFiles $source
Register-SethopUninstallEntry $source.Version $shareDir
if ((Invoke-SethopModule $shareDir @("desktop", "enable")) -eq 0) {
    Write-Ok "OpenCode Desktop routing & slash commands enabled"
}
if (Test-Path $openhopExe) {
    Invoke-SethopModule $shareDir @("manifest-add-file", "--path", $openhopExe, "--kind", "upstream-exe") | Out-Null
}

# ---------------------------------------------------------------- 5: launch, shortcut & verify
Write-Step "5/5" "Launching openhop & verifying setup"

try {
    Start-Process $openhopExe -ArgumentList "--tray" -WorkingDirectory $shareDir
    Write-Ok "openhop launched in tray"
    Write-Muted "Complete the first-run setup in the openhop window and accept WARP terms"
} catch {
    Write-Warn "Could not launch openhop automatically: $_"
}

$desktopPath = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktopPath "openhop.lnk"
if (-not (Test-Path $shortcutPath)) {
    try {
        $wsh = New-Object -ComObject WScript.Shell
        $shortcut = $wsh.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = $openhopExe
        $shortcut.WorkingDirectory = $shareDir
        $shortcut.Description = "openhop - OpenCode routing control"
        $shortcut.Save()
        Write-Ok "Desktop shortcut created"
    } catch {
        Write-Warn "Could not create desktop shortcut: $_"
    }
} else {
    Write-Ok "Desktop shortcut already exists"
}
if (Test-Path $shortcutPath) {
    Invoke-SethopModule $shareDir @("manifest-add-file", "--path", $shortcutPath, "--kind", "shortcut") | Out-Null
}

$verifyRc = Invoke-SethopModule $shareDir @("verify")
if ($verifyRc -eq 0) {
    Write-Ok "sethop files verified against install manifest"
} else {
    Write-Warn "Installed files differ from manifest — run: sethop verify"
}

$warpPath = Find-WarpCli
if ($warpPath) { Write-Ok "warp-cli verified ($warpPath)" } else { Write-Warn "warp-cli not found yet (check PATH or restart)" }
if (Test-Path $openhopExe) { Write-Ok "openhop.exe verified ($openhopExe)" } else { Write-Fail "openhop.exe missing at $openhopExe" }

Write-Box "Installation complete" "Run sethop (or sethop web) to monitor & control"
Write-Host ""
Write-Muted "Manual controls:"
Write-Host "    sethop                   " -ForegroundColor Cyan -NoNewline; Write-Host "open interactive TUI (or sethop dash)" -ForegroundColor Gray
Write-Host "    sethop web --open        " -ForegroundColor Cyan -NoNewline; Write-Host "open background pixel-cyber web dashboard" -ForegroundColor Gray
Write-Host "    sethop hop               " -ForegroundColor Cyan -NoNewline; Write-Host "force a fresh verified IP now" -ForegroundColor Gray
Write-Host "    sethop status            " -ForegroundColor Cyan -NoNewline; Write-Host "show mode, version and install health" -ForegroundColor Gray
Write-Host "    sethop desktop status    " -ForegroundColor Cyan -NoNewline; Write-Host "show OpenCode Desktop routing & commands" -ForegroundColor Gray
Write-Host "    sethop update            " -ForegroundColor Cyan -NoNewline; Write-Host "verify and install the latest sethop" -ForegroundColor Gray
Write-Host "    sethop uninstall         " -ForegroundColor Cyan -NoNewline; Write-Host "remove sethop and restore opencode" -ForegroundColor Gray
Write-Host "    openhop.exe --doctor     " -ForegroundColor Cyan -NoNewline; Write-Host "run health diagnostics" -ForegroundColor Gray
Write-Host ""
