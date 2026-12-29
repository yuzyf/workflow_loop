# Workflow Loop v2.0 upgrader for native Windows (PowerShell 5.1 / 7+).
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [string[]]$HostIds = @(),
    [string]$PackageSpec = "workflow-loop==2.0.0",
    [switch]$CheckOnly,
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
$ScriptVersion = "2.0.0"

function Show-Usage {
    Write-Host "Workflow Loop v$ScriptVersion 升级脚本（Windows PowerShell 5.1 / 7+）"
    Write-Host "用法："
    Write-Host "  .\update.ps1 [-ProjectRoot DIR] [-HostIds HOST,...] [-PackageSpec SPEC] [-CheckOnly] [-Yes] [-Help]"
    Write-Host "说明：存在未结束旧版轮次时自动阻断；拒绝降级；仅刷新受管文件并保留设计、历史记录、穿刺资产与业务代码。"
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

function Test-SemverDowngrade {
    param([string]$CurrentVer, [string]$TargetVer)
    $curCore = ($CurrentVer.Trim().TrimStart("v", "V") -split "[-+]")[0]
    $tgtCore = ($TargetVer.Trim().TrimStart("v", "V") -split "[-+]")[0]
    try {
        return ([version]$tgtCore -lt [version]$curCore)
    } catch {
        return $false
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

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error "错误：未检测到 uv，无法更新全局工具包。"
    exit 1
}

$hostArgs = @()
foreach ($h in $HostIds) {
    $hostArgs += @("--host", $h)
}

$wfExe = Resolve-WorkflowBin
Write-Host "=== 执行只读升级前置检查（检测未结旧轮次与版本方向）==="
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
    $checkRaw = (& $wfExe --project-root $ProjectRoot maintain update --check --json) -join "`n"
    if ($LASTEXITCODE -ne 0) {
        if ($checkRaw) { Write-Host $checkRaw }
        Write-Error "升级前置检查执行失败，已阻断且未改动任何文件。"
        exit $LASTEXITCODE
    }
    Write-Host $checkRaw
    $checkObj = $checkRaw | ConvertFrom-Json
    if (-not $checkObj.allowed) {
        Write-Error "升级前置检查未通过，已阻断且未改动任何文件。"
        exit 1
    }
} else {
    $projPath = Join-Path $ProjectRoot ".workflow_loop\project.json"
    if (-not (Test-Path -LiteralPath $projPath)) {
        Write-Error "当前项目尚未安装 Workflow Loop，请改用 install.ps1 安装。"
        exit 1
    }
    $projObj = Get-Content -LiteralPath $projPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $curVer = if ($projObj.installed_version) { [string]$projObj.installed_version } elseif ($projObj.installer_version) { [string]$projObj.installer_version } else { "0.0.0" }
    $statePath = Join-Path $ProjectRoot ".workflow_loop\state.json"
    if (($projObj.schema_version -ne 2) -and (Test-Path -LiteralPath $statePath)) {
        $stObj = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
        $runSt = if ($stObj.run_status) { [string]$stObj.run_status } elseif ($stObj.status) { [string]$stObj.status } else { "" }
        if ($runSt -notin @("completed", "done", "aborted", "closed_manually", "")) {
            $wfId = if ($stObj.workflow_id) { $stObj.workflow_id } else { "unknown" }
            $stg = if ($stObj.current_stage) { $stObj.current_stage } elseif ($stObj.stage) { $stObj.stage } else { "unknown" }
            Write-Error "检测到未结束的旧版轮次（workflow_id=$wfId, stage=$stg, status=$runSt），请先在旧版收工或作废后再升级。"
            exit 1
        }
    }
    if (Test-SemverDowngrade -CurrentVer $curVer -TargetVer $ScriptVersion) {
        Write-Error "禁止从高版本 $curVer 降级到低版本 $ScriptVersion。"
        exit 1
    }
    Write-Host "{`"allowed`": true, `"current_version`": `"$curVer`", `"target_version`": `"$ScriptVersion`", `"mode`": `"legacy_preflight`"}"
}

if ($CheckOnly) {
    Write-Host "只读升级检查完成，未修改任何文件。"
    exit 0
}

Confirm-Action `
    -Prompt "确认将全局命令与当前项目受管文件升级至 v$ScriptVersion 吗？输入 yes 继续" `
    -CancelMsg "已取消升级，未做任何修改。"

Write-Host "正在更新全局命令 workflow（$PackageSpec）..."
& uv tool install --upgrade $PackageSpec
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$wfExe = Resolve-WorkflowBin
if (-not $wfExe) {
    Write-Error "错误：更新完成但未在 PATH、UV_TOOL_BIN_DIR 或 ~/.local/bin 找到 workflow.exe。"
    exit 1
}

Write-Host "正在刷新项目受管文件（保留旧设计、历史记录、穿刺资产与业务代码）..."
& $wfExe --project-root $ProjectRoot maintain update @hostArgs --confirm --json
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "升级完成。如项目仍保留旧版 spec/代码架构设计.md，可按需运行："
Write-Host "  workflow --project-root `"$ProjectRoot`" maintain migrate-spec --dry-run --json"
