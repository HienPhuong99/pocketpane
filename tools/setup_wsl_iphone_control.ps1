<#
.SYNOPSIS
Helper script to install and wire official Derrors/iphone-control (Linux) via WSL2 + usbipd-win on Windows.
Run PowerShell as Administrator for -InstallPrereqs and -AttachBusId.

.EXAMPLES
  # 1. Install WSL2 (Ubuntu) + usbipd-win (run as Administrator):
  powershell -ExecutionPolicy Bypass -File tools\setup_wsl_iphone_control.ps1 -InstallPrereqs

  # 2. After reboot/Ubuntu setup, install usbmuxd + Derrors/iphone-control inside WSL2:
  powershell -ExecutionPolicy Bypass -File tools\setup_wsl_iphone_control.ps1 -InstallInWsl

  # 3. List USB devices and attach iPhone BusId to WSL2 (run as Administrator):
  usbipd list
  powershell -ExecutionPolicy Bypass -File tools\setup_wsl_iphone_control.ps1 -AttachBusId 1-2

  # 4. Print MCP JSON block to connect Antigravity/Claude Code to WSL2 iphone-control:
  powershell -ExecutionPolicy Bypass -File tools\setup_wsl_iphone_control.ps1 -PrintMcpConfig
#>
param(
    [switch]$InstallPrereqs,
    [switch]$InstallInWsl,
    [string]$AttachBusId,
    [switch]$PrintMcpConfig,
    [string]$Distro = "Ubuntu"
)

$ErrorActionPreference = "Stop"

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not ($InstallPrereqs -or $InstallInWsl -or $AttachBusId -or $PrintMcpConfig)) {
    $InstallPrereqs = $true
}

if ($InstallPrereqs) {
    if (-not (Test-IsAdmin)) {
        Write-Warning "Please run PowerShell as Administrator for -InstallPrereqs (wsl --install & winget usbipd-win)."
        exit 1
    }
    Write-Host "[1/2] Installing WSL2 ($Distro)..." -ForegroundColor Cyan
    wsl.exe --install -d $Distro
    Write-Host "[2/2] Installing usbipd-win..." -ForegroundColor Cyan
    winget.exe install --id dorssel.usbipd-win -e --accept-source-agreements --accept-package-agreements
    Write-Host "Done. If WSL was just enabled, reboot Windows, open Ubuntu once to create your Linux user, then run -InstallInWsl." -ForegroundColor Green
}

if ($InstallInWsl) {
    Write-Host "Installing usbmuxd + Derrors/iphone-control inside WSL2 ($Distro)..." -ForegroundColor Cyan
    $cmd = @'
set -euo pipefail
sudo apt-get update
sudo apt-get install -y usbmuxd curl ca-certificates
curl -fsSL https://github.com/Derrors/iphone-control/releases/latest/download/install.sh | sh
echo "--- Installed! Run: sudo service usbmuxd start && iphone-control doctor ---"
'@
    wsl.exe -d $Distro -- bash -lc $cmd
    if ($LASTEXITCODE -ne 0) {
        Write-Error "WSL setup failed with exit code $LASTEXITCODE"
        exit $LASTEXITCODE
    }
}

if ($AttachBusId) {
    if (-not (Test-IsAdmin)) {
        Write-Warning "Please run PowerShell as Administrator to bind/attach USB devices with usbipd."
        exit 1
    }
    Write-Host "Binding and attaching USB BusId $AttachBusId to WSL2..." -ForegroundColor Cyan
    usbipd.exe bind --busid $AttachBusId
    usbipd.exe attach --wsl --busid $AttachBusId
    Write-Host "Attached. Inside WSL2, start usbmuxd and check: wsl -d $Distro -- bash -lc 'sudo service usbmuxd start && iphone-control doctor'" -ForegroundColor Green
}

if ($PrintMcpConfig) {
    $snippet = @'
{
  "mcpServers": {
    "iphone-control-wsl": {
      "command": "wsl.exe",
      "args": [
        "-d", "Ubuntu",
        "--", "bash", "-lc", "iphone-control mcp"
      ]
    }
  }
}
'@
    Write-Output $snippet
}
