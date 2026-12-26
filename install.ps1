# Workflow Loop v2.0 installer for native Windows (PowerShell 5.1 / 7+).
param(
    [string]$ProjectRoot = (Get-Location).Path,
    [string[]]$HostIds = @(),
    [string]$PackageSpec = "workflow-loop==2.0.0",
    [switch]$PreviewOnly,
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
$ProductName = "workflow-loop"
$ProductVersion = "2.0.0"

if (-not (Test-Path -LiteralPath $ProjectRoot -PathType Container)) {
    Write-Error "错误：项目目录不存在：$ProjectRoot"
    exit 1
}
$ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    Write-Error "错误：未检测到 python，请先安装 Python 3.11 或以上版本。"
    exit 1
}
& python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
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

$wfCmd = Get-Command workflow -ErrorAction SilentlyContinue
if ($wfCmd) {
    & workflow --project-root $ProjectRoot maintain install @hostArgs --json
} else {
    Write-Host "- 项目侧动作：安装全局命令后，将在项目目录生成 AGENTS.md、.workflow_loop/ 及所选宿主受管文件并执行四项自检。"
}

if ($PreviewOnly) {
    Write-Host "仅预览模式结束，未修改任何文件。"
    exit 0
}

if (-not $Yes) {
    $answer = Read-Host "确认按以上预览执行安装吗？输入 yes 继续，其他内容取消"
    if ($answer -ne "yes") {
        Write-Host "已取消安装，电脑侧与项目侧均未做任何修改。"
        exit 0
    }
}

Write-Host "正在安装全局命令 workflow（$PackageSpec）..."
& uv tool install --upgrade $PackageSpec
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$wfBin = Get-Command workflow -ErrorAction SilentlyContinue
if (-not $wfBin) {
    $fallback = Join-Path $env:USERPROFILE ".local\bin\workflow.exe"
    if (-not (Test-Path -LiteralPath $fallback)) {
        Write-Error "错误：全局安装完成但未找到 workflow.exe，请检查 PATH。"
        exit 1
    }
    $wfExe = $fallback
} else {
    $wfExe = $wfBin.Source
}

Write-Host "正在事务化部署项目受管骨架并执行四项自检（失败将自动完整回滚）..."
& $wfExe --project-root $ProjectRoot maintain install @hostArgs --confirm --json
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "安装完成：Workflow Loop v$ProductVersion 已就绪。"
