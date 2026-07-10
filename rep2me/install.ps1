# install.ps1 鈥?璁?rep2me 鍦?Claude Code 閲屽彲鐢?#
# 鐢ㄦ硶锛堝湪 PowerShell 鎴?pwsh 閲岋級:
#   pwsh -File ~/.agents/skills/rep2me/install.ps1
#   pwsh -File ~/.agents/skills/rep2me/install.ps1 -Force   # 瑕嗙洊宸插瓨鍦ㄧ殑鐩爣
#
# 琛屼负:
#   1. 浼樺厛鍒涘缓鐩綍 symlink (闇€瑕?Windows Developer Mode 鎴栫鐞嗗憳鏉冮檺)
#   2. 澶辫触鍒欏洖閫€鍒板鍒?SKILL.md (涓や唤鐙珛,鏀?SKILL.md 鍚庨渶閲嶈窇姝よ剼鏈?
#
# 涔熸敮鎸佷粠浠撳簱鏍圭洰褰曠洿鎺ヨ窇:
#   pwsh -File install.ps1 -Source <path-to-SKILL.md-dir>

param(
    [switch]$Force,
    [string]$Source = (Split-Path -Parent $MyInvocation.MyCommand.Path)
)

$ErrorActionPreference = 'Stop'

$sourceSkill = Join-Path $Source 'SKILL.md'
$claudeSkillsDir = Join-Path $env:USERPROFILE '.claude\skills'
$targetDir = Join-Path $claudeSkillsDir 'rep2me'
$targetSkill = Join-Path $targetDir 'SKILL.md'

if (-not (Test-Path $sourceSkill)) {
    Write-Error "[FAIL] SKILL.md not found at: $sourceSkill"
    Write-Error "       Pass -Source <dir> if running this script from a different location."
    exit 1
}

if (-not (Test-Path $claudeSkillsDir)) {
    Write-Host "[INFO] Creating $claudeSkillsDir"
    New-Item -ItemType Directory -Path $claudeSkillsDir -Force | Out-Null
}

# existing target handling
if (Test-Path $targetDir) {
    if ($Force) {
        Write-Host "[INFO] Removing existing target (Force)"
        Remove-Item -Path $targetDir -Recurse -Force
    } else {
        Write-Warning "[WARN] Target already exists: $targetDir"
        Write-Warning "       Re-run with -Force to overwrite."
        exit 1
    }
}

# 璺緞 1: symlink
try {
    New-Item -ItemType SymbolicLink -Path $targetDir -Target $Source -ErrorAction Stop | Out-Null
    Write-Host ""
    Write-Host "[OK] Symlink installed"
    Write-Host "     $targetDir -> $Source"
    Write-Host "     Mode: symlink (single source of truth, edits propagate)"
    exit 0
} catch {
    $firstLine = ($_.Exception.Message -split "`r?`n" | Select-Object -First 1)
    Write-Warning "[WARN] Symlink failed: $firstLine"
    Write-Warning "        Need Windows Developer Mode or admin."
}

# 璺緞 2: copy
try {
    New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
    Copy-Item -Path $sourceSkill -Destination $targetSkill -Force
    Write-Host ""
    Write-Host "[OK] Copy installed (fallback)"
    Write-Host "     $targetSkill"
    Write-Host "     Mode: copy (re-run this script after editing SKILL.md)"
    Write-Host "     Tip: enable Windows Developer Mode then re-run to switch to symlink."
    exit 0
} catch {
    Write-Error "[FAIL] Both symlink and copy failed: $($_.Exception.Message)"
    exit 1
}