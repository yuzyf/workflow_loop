# Workflow Loop v2.0 upgrader for native Windows (PowerShell 5.1 / 7+).
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [string[]]$HostIds = @(),
    [string]$PackageSpec = "workflow-loop==2.0.0",
    [switch]$CheckOnly,
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
$ProductName = "workflow-loop"
$ScriptVersion = "2.0.0"

$ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error "错误：未检测到 uv，无法更新全局工具包。"
    exit 1
}

$hostArgs = @()
foreach ($h in $HostIds) {
    $hostArgs += @("--host", $h)
}

$wfCmd = Get-Command workflow -ErrorAction SilentlyContinue
Write-Host "=== 执行只读升级前置检查（检测未结旧轮次与版本方向）==="
$hasV2Maintain = $false
if ($wfCmd) {
    & $wfCmd.Source maintain --help *> $null
    if ($LASTEXITCODE -eq 0) {
        $hasV2Maintain = $true
    }
}
if ($hasV2Maintain) {
    $checkRaw = & $wfCmd.Source --project-root $ProjectRoot maintain update --check --json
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
    Write-Host "{`"allowed`": true, `"target_version`": `"$ScriptVersion`", `"mode`": `"legacy_preflight`"}"
}

if ($CheckOnly) {
    Write-Host "只读升级检查完成，未修改任何文件。"
    exit 0
}

if (-not $Yes) {
    $answer = Read-Host "确认将全局命令与当前项目受管文件升级至 v$ScriptVersion 吗？输入 yes 继续"
    if ($answer -ne "yes") {
        Write-Host "已取消升级，未做任何修改。"
        exit 0
    }
}

Write-Host "正在更新全局命令 workflow（$PackageSpec）..."
& uv tool install --upgrade $PackageSpec
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$wfBin = Get-Command workflow -ErrorAction SilentlyContinue
$wfExe = if ($wfBin) { $wfBin.Source } else { Join-Path $env:USERPROFILE ".local\bin\workflow.exe" }

Write-Host "正在刷新项目受管文件（保留旧设计、历史记录、穿刺资产与业务代码）..."
& $wfExe --project-root $ProjectRoot maintain update @hostArgs --confirm --json
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "升级完成。如项目仍保留旧版 spec/代码架构设计.md，可按需运行："
Write-Host "  workflow --project-root `"$ProjectRoot`" maintain migrate-spec --dry-run --json"
