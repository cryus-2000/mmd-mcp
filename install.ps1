<#
.SYNOPSIS
  One-click setup for mmd-mcp: creates the Python environment and registers the MCP server
  with Claude Code, Claude Desktop and/or OpenAI Codex.

.EXAMPLE
  .\install.ps1                                   # set up + register with every client found
  .\install.ps1 -MmdDir "C:\MikuMikuDanceE_v932x64" -Ffmpeg "C:\ffmpeg\bin\ffmpeg.exe"
  .\install.ps1 -Clients codex                    # only Codex
  .\install.ps1 -Uninstall                        # remove the registrations
#>
param(
    [string[]]$Clients = @("auto"),   # auto | claude-code | claude-desktop | codex | dsh
    [string]$MmdDir = "",             # an MMD install to copy (exe + Data + MME dlls) into .\MMD
    [string]$Ffmpeg = "",             # ffmpeg.exe (default: the one on PATH)
    [string]$RayDir = "",             # ray-mmd folder (optional)
    [string]$Vcodec = "",             # e.g. libx264 if you have no NVIDIA GPU
    [string]$Name = "mmd",            # name of the MCP server in each client
    [switch]$Uninstall
)
$ErrorActionPreference = "Continue"   # native CLIs write to stderr; failures are checked explicitly
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Py = Join-Path $Root ".venv\Scripts\python.exe"
$Server = Join-Path $Root "server.py"
function Say($m) { Write-Host "[mmd-mcp] $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "[mmd-mcp] $m" -ForegroundColor Yellow }
function Has($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

# ---------- which clients ----------
$DesktopCfgs = @((Join-Path $env:APPDATA "Claude\claude_desktop_config.json"))
Get-ChildItem (Join-Path $env:LOCALAPPDATA "Packages") -Directory -Filter "Claude_*" -ErrorAction SilentlyContinue |
    ForEach-Object { $DesktopCfgs += (Join-Path $_.FullName "LocalCache\Roaming\Claude\claude_desktop_config.json") }
$DshHome = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $HOME ".dsh" }
$DshCfg = Join-Path $DshHome "cordis.patch.yml"   # user patch layer for every DeepSeek Harness profile
$DshBegin = "# >>> mmd-mcp:$Name"; $DshEnd = "# <<< mmd-mcp:$Name"
function Remove-DshBlock { if (Test-Path $DshCfg) { $t = Get-Content $DshCfg -Raw -Encoding UTF8; $n = [regex]::Replace($t, "(?ms)\r?\n?^$([regex]::Escape($DshBegin))$.*?^$([regex]::Escape($DshEnd))\r?$", ""); if ($n -ne $t) { [IO.File]::WriteAllText($DshCfg, $n, (New-Object Text.UTF8Encoding $false)); return $true } }; return $false }
if ($Clients -contains "auto") {
    $Clients = @()
    if (Has "claude") { $Clients += "claude-code" }
    if ($DesktopCfgs | Where-Object { Test-Path (Split-Path $_) }) { $Clients += "claude-desktop" }
    if ((Has "codex") -or (Test-Path (Join-Path $HOME ".codex"))) { $Clients += "codex" }
    if ((Has "dsh") -or (Test-Path $DshHome)) { $Clients += "dsh" }
    if (-not $Clients) { Warn "No Claude Code / Claude Desktop / Codex / DeepSeek Harness found; set up only (see README for manual registration)." }
}

# ---------- uninstall ----------
if ($Uninstall) {
    if ($Clients -contains "claude-code" -and (Has "claude")) { claude mcp remove $Name -s user 2>$null; Say "removed from Claude Code" }
    if ($Clients -contains "codex") {
        if (Has "codex") { codex mcp remove $Name 2>$null }
        $cfg = Join-Path $HOME ".codex\config.toml"
        if (Test-Path $cfg) {
            $txt = Get-Content $cfg -Raw -Encoding UTF8
            $new = [regex]::Replace($txt, "(?ms)\r?\n?^\[mcp_servers\.$([regex]::Escape($Name))(\.env)?\]\r?\n.*?(?=^\[|\z)", "")
            if ($new -ne $txt) { [IO.File]::WriteAllText($cfg, $new, (New-Object Text.UTF8Encoding $false)) }
        }
        Say "removed from Codex"
    }
    if ($Clients -contains "dsh") { if (Remove-DshBlock) { Say "removed from DeepSeek Harness ($DshCfg)" } }
    if ($Clients -contains "claude-desktop") {
        foreach ($cfg in $DesktopCfgs | Where-Object { Test-Path $_ }) {
            $j = Get-Content $cfg -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($j.mcpServers -and $j.mcpServers.PSObject.Properties[$Name]) {
                $j.mcpServers.PSObject.Properties.Remove($Name)
                if (-not @($j.mcpServers.PSObject.Properties).Count) { $j.PSObject.Properties.Remove("mcpServers") }
                [IO.File]::WriteAllText($cfg, ($j | ConvertTo-Json -Depth 20), (New-Object Text.UTF8Encoding $false))
                Say "removed from Claude Desktop ($cfg)"
            }
        }
    }
    exit 0
}

# ---------- python environment ----------
if (-not (Test-Path $Py)) {
    Say "creating Python environment (.venv)"
    if (Has "uv") { uv venv --python 3.12 (Join-Path $Root ".venv") }
    elseif (Has "py") { py -3 -m venv (Join-Path $Root ".venv") }
    elseif (Has "python") { python -m venv (Join-Path $Root ".venv") }
    else { throw "Python 3.11+ not found. Install Python (https://www.python.org) or uv (https://docs.astral.sh/uv/) and run again." }
}
Say "installing dependencies"
$Deps = @("mcp>=2.3", "pywin32>=306", "psutil>=5.9")
if (Has "uv") { uv pip install --python $Py @Deps | Out-Host } else { & $Py -m pip install -q @Deps }
& $Py -c "import mcp, win32gui, psutil" ; if ($LASTEXITCODE) { throw "dependency install failed" }

# ---------- MMD copy ----------
$MmdHere = Join-Path $Root "MMD"
if ($MmdDir) {
    $exe = Join-Path $MmdDir "MikuMikuDance.exe"
    if (-not (Test-Path $exe)) { throw "MikuMikuDance.exe not found in $MmdDir" }
    New-Item -ItemType Directory -Force $MmdHere | Out-Null
    Copy-Item $exe $MmdHere -Force
    Copy-Item (Join-Path $MmdDir "Data") $MmdHere -Recurse -Force
    foreach ($dll in "d3d9.dll", "MMEffect.dll", "MMHack.dll") {
        $p = Join-Path $MmdDir $dll; if (Test-Path $p) { Copy-Item $p $MmdHere -Force }
    }
    Say "copied MMD (+MME if present) into $MmdHere"
    if (-not $RayDir -and (Test-Path (Join-Path $MmdDir "UserFile\ray-mmd\ray.x"))) { $RayDir = Join-Path $MmdDir "UserFile\ray-mmd" }
}
if (-not (Test-Path (Join-Path $MmdHere "MikuMikuDance.exe"))) {
    Warn "No MMD in $MmdHere yet. Copy MikuMikuDance.exe + Data there (or rerun with -MmdDir)."
}

# ---------- settings passed to the server ----------
if (-not $Ffmpeg -and (Has "ffmpeg")) { $Ffmpeg = (Get-Command ffmpeg).Source }
if (-not $Ffmpeg) { Warn "ffmpeg not found: mp4 export and previews need it (rerun with -Ffmpeg C:\path\ffmpeg.exe)." }
$Env = [ordered]@{}
if ($Ffmpeg) { $Env["MMD_FFMPEG"] = $Ffmpeg }
if ($RayDir) { $Env["MMD_RAY_DIR"] = $RayDir }
if ($Vcodec) { $Env["MMD_VCODEC"] = $Vcodec }

# ---------- register ----------
if ($Clients -contains "claude-code") {
    if (Has "claude") {
        claude mcp remove $Name -s user 2>$null | Out-Null
        $a = @("mcp", "add", "-s", "user", $Name)
        foreach ($k in $Env.Keys) { $a += @("-e", "$k=$($Env[$k])") }
        $a += @("--", $Py, $Server)
        & claude @a | Out-Host
        Say "registered with Claude Code (user scope)"
    } else { Warn "claude CLI not found; skipped Claude Code" }
}
if ($Clients -contains "claude-desktop") {
    foreach ($cfg in $DesktopCfgs | Where-Object { Test-Path (Split-Path $_) }) {
        $j = if (Test-Path $cfg) { Get-Content $cfg -Raw -Encoding UTF8 | ConvertFrom-Json } else { [pscustomobject]@{} }
        if (-not $j.PSObject.Properties["mcpServers"]) { $j | Add-Member mcpServers ([pscustomobject]@{}) }
        $entry = [pscustomobject]@{ command = $Py; args = @($Server); env = [pscustomobject]$Env }
        if ($j.mcpServers.PSObject.Properties[$Name]) { $j.mcpServers.PSObject.Properties.Remove($Name) }
        $j.mcpServers | Add-Member $Name $entry
        if (Test-Path $cfg) { Copy-Item $cfg "$cfg.bak" -Force }
        [IO.File]::WriteAllText($cfg, ($j | ConvertTo-Json -Depth 20), (New-Object Text.UTF8Encoding $false))
        Say "registered with Claude Desktop ($cfg); restart Claude Desktop to load it"
    }
}
if ($Clients -contains "codex") {
    if (Has "codex") {
        codex mcp remove $Name 2>$null | Out-Null
        $a = @("mcp", "add", $Name)
        foreach ($k in $Env.Keys) { $a += @("--env", "$k=$($Env[$k])") }
        $a += @("--", $Py, $Server)
        & codex @a | Out-Host
    } else {
        # no CLI on PATH: append a [mcp_servers.<name>] table to ~/.codex/config.toml
        $cfg = Join-Path $HOME ".codex\config.toml"
        New-Item -ItemType Directory -Force (Split-Path $cfg) | Out-Null
        $txt = if (Test-Path $cfg) { Get-Content $cfg -Raw -Encoding UTF8 } else { "" }
        if ($txt -match "(?m)^\[mcp_servers\.$([regex]::Escape($Name))\]") { Warn "$cfg already has [mcp_servers.$Name]; left unchanged" }
        else {
            $q = { param($s) "'" + $s + "'" }   # TOML literal strings: no escaping of backslashes
            $block = "`n[mcp_servers.$Name]`ncommand = $(& $q $Py)`nargs = [$(& $q $Server)]`n"
            if ($Env.Count) { $block += "env = { " + (($Env.Keys | ForEach-Object { "$_ = $(& $q $Env[$_])" }) -join ", ") + " }`n" }
            [IO.File]::AppendAllText($cfg, $block, (New-Object Text.UTF8Encoding $false))
        }
    }
    Say "registered with Codex"
}
if ($Clients -contains "dsh") {
    # DeepSeek Harness: one @deepseek-ai/dsh-mcp-client entry, as an `insert` patch in the user patch layer
    New-Item -ItemType Directory -Force $DshHome | Out-Null
    Remove-DshBlock | Out-Null
    $q = { param($s) "'" + ($s -replace "'", "''") + "'" }
    $y = @("$DshBegin", "- insert:", "    - id: mcp-$Name", "      name: '@deepseek-ai/dsh-mcp-client'", "      config:",
           "        serverName: $Name", "        transport: stdio", "        command: $(& $q $Py)", "        args: [$(& $q $Server)]",
           "        cwd: $(& $q $Root)", "        toolCallTimeoutMs: 600000")
    if ($Env.Count) { $y += "        env:"; foreach ($k in $Env.Keys) { $y += "          ${k}: $(& $q $Env[$k])" } } else { $y += "        env: {}" }
    $y += $DshEnd
    $prefix = if ((Test-Path $DshCfg) -and (Get-Content $DshCfg -Raw -Encoding UTF8).Trim()) { "`n" } else { "" }
    [IO.File]::AppendAllText($DshCfg, $prefix + ($y -join "`n") + "`n", (New-Object Text.UTF8Encoding $false))
    Say "registered with DeepSeek Harness ($DshCfg); start a new dsh session, tools appear as mcp__${Name}__*"
}
Say "done. Ask your assistant to call mmd_start, or see README.md for the tool list."
