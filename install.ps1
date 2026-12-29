# Workflow Loop v2.0 installer for native Windows (PowerShell 5.1 / 7+).
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [string[]]$HostIds = @(),
    [string]$PackageSpec = "workflow-loop==2.0.0",
    [switch]$PreviewOnly,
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
    Write-Host "Workflow Loop v$ProductVersion 安装脚本（Windows PowerShell 5.1 / 7+）"
    Write-Host "用法："
    Write-Host "  .\install.ps1 [-ProjectRoot DIR] [-HostIds HOST,...] [-PackageSpec SPEC] [-PreviewOnly] [-Yes] [-Help]"
    Write-Host "支持宿主：antigravity, claude_code, codex, opencode, deepseek_harness"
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

if ($Help) {
    Show-Usage
    exit 0
}

if (-not (Test-Path -LiteralPath $ProjectRoot -PathType Container)) {
    Write-Error "错误：项目目录不存在：$ProjectRoot"
    exit 1
}
$ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    $pythonCmd = Get-Command python3 -ErrorAction SilentlyContinue
}
if (-not $pythonCmd) {
    Write-Error "错误：未检测到 python，请先安装 Python 3.11 或以上版本。"
    exit 1
}
& $pythonCmd.Source -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Error "错误：需要 Python 3.11 或以上版本。"
    exit 1
}

$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uvCmd) {
    Write-Error "错误：未检测到 uv，请先安装 uv 后再重试。"
    exit 1
}

$hostArgs = @()
foreach ($h in $HostIds) {
    $hostArgs += @("--host", $h)
}

Write-Host "=== Workflow Loop v$ProductVersion 安装预览（只读，未修改任何文件）==="
Write-Host "- 电脑侧动作：通过 uv tool install 安装或更新全局命令 workflow（来源：$PackageSpec，不修改用户已有 PATH）"
Write-Host "- 项目侧目录：$ProjectRoot"

$existingWf = Resolve-WorkflowBin
if ($existingWf) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $existingWf maintain --help *> $null
        if ($LASTEXITCODE -eq 0) {
            $previewOut = (& $existingWf --project-root $ProjectRoot maintain install @hostArgs --json 2>$null) -join "`n"
            if ($LASTEXITCODE -eq 0 -and $previewOut) {
                Write-Host $previewOut
            } else {
                Write-Host "- 项目侧动作：安装全局命令后，将在项目目录生成 AGENTS.md、.workflow_loop/ 及所选宿主受管文件并执行四项自检。"
            }
        } else {
            Write-Host "- 项目侧动作：检测到旧版 workflow 命令，升级全局命令后将在项目目录生成受管文件并执行四项自检。"
        }
    } catch {
        Write-Host "- 项目侧动作：检测到旧版 workflow 命令，升级全局命令后将在项目目录生成受管文件并执行四项自检。"
    } finally {
        $ErrorActionPreference = $prevEap
    }
} else {
    Write-Host "- 项目侧动作：安装全局命令后，将在项目目录生成 AGENTS.md、.workflow_loop/ 及所选宿主受管文件并执行四项自检。"
}

if ($PreviewOnly) {
    Write-Host "仅预览模式结束，未修改任何文件。"
    exit 0
}

Confirm-Action `
    -Prompt "确认按以上预览执行安装吗？输入 yes 继续，其他内容取消" `
    -CancelMsg "已取消安装，电脑侧与项目侧均未做任何修改。"

Write-Host "正在安装全局命令 workflow（$PackageSpec）..."
& uv tool install --upgrade $PackageSpec
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$wfExe = Resolve-WorkflowBin
if (-not $wfExe) {
    Write-Error "错误：全局安装完成但未在 PATH、UV_TOOL_BIN_DIR 或 ~/.local/bin 找到 workflow.exe。"
    exit 1
}

Write-Host "正在事务化部署项目受管骨架并执行四项自检（失败将自动完整回滚）..."
& $wfExe --project-root $ProjectRoot maintain install @hostArgs --confirm --json
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "安装完成：Workflow Loop v$ProductVersion 已就绪。"
