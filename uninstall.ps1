# Workflow Loop v2.0 independent project/global uninstaller for native Windows.
param(
    [ValidateSet("project", "global")]
    [string]$Scope = "project",
    [string]$ProjectRoot = (Get-Location).Path,
    [switch]$Yes,
    [Alias("h")]
    [switch]$Help
)

$ErrorActionPreference = "Stop"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = $utf8NoBom
try { [Console]::InputEncoding = $utf8NoBom } catch {}
try { [Console]::OutputEncoding = $utf8NoBom } catch {}
$ProductName = "workflow-loop"
$ProductVersion = "2.0.0"

function Show-Usage {
    Write-Host "Workflow Loop v$ProductVersion 卸载脚本（Windows PowerShell 5.1 / 7+）"
    Write-Host "用法："
    Write-Host "  .\uninstall.ps1 [-Scope project|global] [-ProjectRoot DIR] [-Yes] [-Help]"
    Write-Host "边界说明："
    Write-Host "  - project：仅删独占受管文件与 .workflow_loop/，对合并配置剥离本工具注入项并保留用户原配置、业务代码与 spec/。"
    Write-Host "  - global：仅卸载全局 workflow 命令；不扫描其他项目、不动用户原有 PATH。"
}

function Resolve-WorkflowBin {
    $cmd = Get-Command workflow -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    if ($env:UV_TOOL_BIN_DIR) {
        $uvExe = Join-Path $env:UV_TOOL_BIN_DIR "workflow.exe"
        if (Test-Path -LiteralPath $uvExe) { return $uvExe }
        $uvBin = Join-Path $env:UV_TOOL_BIN_DIR "workflow"
        if (Test-Path -LiteralPath $uvBin) { return $uvBin }
    }
    $fallback = Join-Path $env:USERPROFILE ".local\bin\workflow.exe"
    if (Test-Path -LiteralPath $fallback) { return $fallback }
    return $null
}

function Confirm-Action {
    param([string]$Prompt, [string]$CancelMsg)
    if ($Yes) { return }
    $isNonInteractive = ([Environment]::GetCommandLineArgs() -contains "-NonInteractive")
    if ($isNonInteractive -and -not [Console]::IsInputRedirected) {
        Write-Error "错误：当前处于非交互环境，无法读取确认；未做任何修改。请在交互终端运行确认，或传入 -Yes 跳过确认。"
        exit 1
    }
    try {
        $answer = Read-Host $Prompt
    } catch {
        Write-Error "错误：无法打开交互终端读取确认；未做任何修改。请在交互终端运行确认，或传入 -Yes 跳过确认。"
        exit 1
    }
    if ($null -eq $answer) {
        Write-Error "错误：未收到交互确认输入（非交互或输入流已关闭）；未做任何修改。请在交互终端运行确认，或传入 -Yes 跳过确认。"
        exit 1
    }
    if ($answer.Trim() -ne "yes") {
        Write-Host $CancelMsg
        exit 0
    }
}

function Remove-EmptyParents {
    param([string]$DirPath, [string]$StopAt)
    $cur = $DirPath
    $stopNorm = (Resolve-Path -LiteralPath $StopAt).Path.TrimEnd("\", "/")
    while ($cur -and (Test-Path -LiteralPath $cur)) {
        $curNorm = (Resolve-Path -LiteralPath $cur).Path.TrimEnd("\", "/")
        if ($curNorm -ieq $stopNorm) { break }
        if ((Get-ChildItem -LiteralPath $cur -Force | Measure-Object).Count -gt 0) { break }
        Remove-Item -LiteralPath $cur -Force
        $cur = Split-Path -Parent $cur
    }
}

function Test-WorkflowHookEntry {
    param($Entry, [string]$HostId)
    if ($null -eq $Entry -or -not ($Entry -is [pscustomobject])) { return $false }
    if ($Entry.PSObject.Properties["command"]) {
        $cmd = $Entry.command
        if ($cmd -is [string] -and $cmd.Contains("workflow _hook ") -and $cmd.Contains("--host $HostId")) {
            return $true
        }
        if ($cmd -is [System.Array] -and $cmd.Length -ge 2 -and $cmd[0] -eq "workflow" -and $cmd[1] -eq "_hook" -and ($cmd -contains $HostId)) {
            return $true
        }
    }
    if ($Entry.PSObject.Properties["hooks"] -and $Entry.hooks -is [System.Array] -and $Entry.hooks.Length -gt 0) {
        foreach ($sub in $Entry.hooks) {
            if (-not (Test-WorkflowHookEntry -Entry $sub -HostId $HostId)) { return $false }
        }
        return $true
    }
    return $false
}

function Strip-HookEvents {
    param($Obj, [string]$HostId)
    $changed = $false
    foreach ($ev in @("PreToolUse", "Stop")) {
        if ($Obj.PSObject.Properties[$ev] -and $Obj.$ev -is [System.Array]) {
            $orig = @($Obj.$ev)
            $kept = @($orig | Where-Object { -not (Test-WorkflowHookEntry -Entry $_ -HostId $HostId) })
            if ($kept.Count -ne $orig.Count) {
                $changed = $true
                if ($kept.Count -gt 0) {
                    $Obj.$ev = $kept
                } else {
                    $Obj.PSObject.Properties.Remove($ev)
                }
            }
        }
    }
    return $changed
}

function Write-Utf8NoBom {
    param([string]$Path, [string]$Content)
    [System.IO.File]::WriteAllText($Path, $Content, (New-Object System.Text.UTF8Encoding($false)))
}

function Clean-MergedFileFallback {
    param([string]$RootDir, [string]$TargetPath, [string]$MergeKind)
    if ($MergeKind -eq "codex_toml_drawio") {
        $lines = @(Get-Content -LiteralPath $TargetPath -Encoding UTF8)
        if ($lines.Count -eq 0) { return }
        $kept = New-Object System.Collections.Generic.List[string]
        $skip = $false
        $removed = $false
        foreach ($line in $lines) {
            if ($null -eq $line) { continue }
            if ($line -match '^\s*\[mcp_servers\.drawio\]\s*(?:#.*)?$') {
                $skip = $true; $removed = $true; continue
            }
            if ($skip -and ($line -match '^\s*(?:\[\[[^\]]+\]\]|\[[^\]]+\])\s*(?:#.*)?$')) { $skip = $false }
            if (-not $skip) { $kept.Add($line) }
        }
        if (-not $removed) { return }
        $cleaned = (($kept -join "`n").Trim())
        if (-not $cleaned) {
            Remove-Item -LiteralPath $TargetPath -Force
            Remove-EmptyParents -DirPath (Split-Path -Parent $TargetPath) -StopAt $RootDir
        } else {
            Write-Utf8NoBom -Path $TargetPath -Content ($cleaned + "`n")
        }
        return
    }
    try {
        $obj = Get-Content -LiteralPath $TargetPath -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch { return }
    if ($null -eq $obj -or -not ($obj -is [pscustomobject])) { return }
    $changed = $false
    switch ($MergeKind) {
        "antigravity_hooks" {
            foreach ($k in @("workflow-loop", "workflow_loop_pre_tool", "workflow_loop_stop_guard")) {
                if ($obj.PSObject.Properties[$k]) { $obj.PSObject.Properties.Remove($k); $changed = $true }
            }
        }
        "claude_settings_hooks" {
            if ($obj.PSObject.Properties["hooks"] -and $null -ne $obj.hooks -and $obj.hooks -is [pscustomobject]) {
                $changed = Strip-HookEvents -Obj $obj.hooks -HostId "claude_code"
                if ($changed -and @($obj.hooks.PSObject.Properties).Count -eq 0) {
                    $obj.PSObject.Properties.Remove("hooks")
                }
            }
        }
        "codex_hooks" {
            $changed = Strip-HookEvents -Obj $obj -HostId "codex"
        }
        "mcp_json_drawio" {
            if ($obj.PSObject.Properties["mcpServers"] -and $null -ne $obj.mcpServers -and $obj.mcpServers -is [pscustomobject] -and $obj.mcpServers.PSObject.Properties["drawio"]) {
                $obj.mcpServers.PSObject.Properties.Remove("drawio")
                if (@($obj.mcpServers.PSObject.Properties).Count -eq 0) { $obj.PSObject.Properties.Remove("mcpServers") }
                $changed = $true
            }
        }
        "opencode_mcp_drawio" {
            if ($obj.PSObject.Properties["mcp"] -and $null -ne $obj.mcp -and $obj.mcp -is [pscustomobject] -and $obj.mcp.PSObject.Properties["drawio"]) {
                $obj.mcp.PSObject.Properties.Remove("drawio")
                if (@($obj.mcp.PSObject.Properties).Count -eq 0) { $obj.PSObject.Properties.Remove("mcp") }
                $changed = $true
            }
        }
    }
    if (-not $changed) { return }
    if (@($obj.PSObject.Properties).Count -eq 0) {
        Remove-Item -LiteralPath $TargetPath -Force
        Remove-EmptyParents -DirPath (Split-Path -Parent $TargetPath) -StopAt $RootDir
    } else {
        Write-Utf8NoBom -Path $TargetPath -Content (($obj | ConvertTo-Json -Depth 12) + "`n")
    }
}

function Invoke-FallbackProjectCleanup {
    param([string]$RootDir)
    $wfDir = Join-Path $RootDir ".workflow_loop"
    $managedPath = Join-Path $wfDir "managed_files.json"
    $knownMerged = @{
        ".agents/hooks.json" = "antigravity_hooks"
        ".claude/settings.json" = "claude_settings_hooks"
        ".codex/hooks.json" = "codex_hooks"
        ".mcp.json" = "mcp_json_drawio"
        "opencode.json" = "opencode_mcp_drawio"
        ".codex/config.toml" = "codex_toml_drawio"
    }
    if (Test-Path -LiteralPath $managedPath) {
        try {
            $manifest = Get-Content -LiteralPath $managedPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $files = if ($null -ne $manifest -and $manifest -is [pscustomobject] -and $manifest.PSObject.Properties["files"] -and $null -ne $manifest.files) { @($manifest.files) } else { @() }
        } catch { $files = @() }
        $rootFull = (Resolve-Path -LiteralPath $RootDir).Path.TrimEnd("\", "/") + [System.IO.Path]::DirectorySeparatorChar
        foreach ($rec in $files) {
            if ($null -eq $rec -or -not ($rec -is [pscustomobject])) { continue }
            $rel = if ($rec.PSObject.Properties["rel_path"] -and $null -ne $rec.rel_path) { [string]$rec.rel_path } else { "" }
            if (-not $rel) { continue }
            $candidate = Join-Path $RootDir $rel
            if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
            $full = [System.IO.Path]::GetFullPath($candidate)
            if (-not $full.StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
            $mode = if ($rec.PSObject.Properties["mode"]) { [string]$rec.mode } else { "" }
            $kind = if ($rec.PSObject.Properties["merge_kind"] -and $rec.merge_kind) { [string]$rec.merge_kind } elseif ($knownMerged.ContainsKey($rel)) { $knownMerged[$rel] } else { "" }
            if ($mode -eq "merged" -or (-not $mode -and $kind)) {
                if ($kind) { Clean-MergedFileFallback -RootDir $RootDir -TargetPath $full -MergeKind $kind }
            } else {
                Remove-Item -LiteralPath $full -Force
                Remove-EmptyParents -DirPath (Split-Path -Parent $full) -StopAt $RootDir
            }
        }
    }
    if (Test-Path -LiteralPath $wfDir) {
        Remove-Item -LiteralPath $wfDir -Recurse -Force
    }
}

if ($Help) {
    Show-Usage
    exit 0
}

if ($Scope -eq "project") {
    if (-not (Test-Path -LiteralPath $ProjectRoot -PathType Container)) {
        Write-Error "错误：项目目录不存在：$ProjectRoot"
        exit 1
    }
    $ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path
    Write-Host "=== 项目侧卸载预览（仅删独占受管文件、剥离合并注入项并删 .workflow_loop/，完整保留业务代码与 spec/）==="
    Write-Host "- 目标项目：$ProjectRoot"
    Confirm-Action `
        -Prompt "确认从当前项目卸载 Workflow Loop 吗？输入 yes 继续" `
        -CancelMsg "已取消卸载。"
    $wfExe = Resolve-WorkflowBin
    $hasV2Maintain = $false
    if ($wfExe) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $wfExe maintain --help *> $null
            if ($LASTEXITCODE -eq 0) {
                $hasV2Maintain = $true
            }
        } catch {
            $hasV2Maintain = $false
        } finally {
            $ErrorActionPreference = $prevEap
        }
    }
    if ($hasV2Maintain) {
        & $wfExe --project-root $ProjectRoot maintain uninstall --confirm --json
        exit $LASTEXITCODE
    }
    $wfDir = Join-Path $ProjectRoot ".workflow_loop"
    if (Test-Path -LiteralPath $wfDir) {
        Invoke-FallbackProjectCleanup -RootDir $ProjectRoot
        Write-Host "已依据受管清单清理 $ProjectRoot 的受管文件与 .workflow_loop（未动用户原有配置、业务代码与 spec/）。"
    } else {
        Write-Host "项目已处于未安装状态，无需清理。"
    }
    exit 0
}

Write-Host "=== 全局侧卸载预览（仅删受管 workflow 全局命令，不扫描其他项目、不动用户原有 PATH）==="
Confirm-Action `
    -Prompt "确认卸载电脑全局 workflow 命令吗？输入 yes 继续" `
    -CancelMsg "已取消全局卸载。"

if (Get-Command uv -ErrorAction SilentlyContinue) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & uv tool uninstall $ProductName *>$null
    } catch {
    } finally {
        $ErrorActionPreference = $prevEap
    }
}
Write-Host "全局卸载完成（重复执行幂等通过，未改动用户原有 PATH 或其他项目）。"
exit 0
