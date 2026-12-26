# Workflow Loop v2.0 independent project/global uninstaller for native Windows.
param(
    [ValidateSet("project", "global")]
    [string]$Scope = "project",
    [string]$ProjectRoot = (Get-Location).Path,
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
$ProductName = "workflow-loop"
$ProductVersion = "2.0.0"

if ($Scope -eq "project") {
    $ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path
    Write-Host "=== 项目侧卸载预览（仅删受管清单文件与 .workflow_loop/，完整保留业务代码与 spec/）==="
    Write-Host "- 目标项目：$ProjectRoot"
    if (-not $Yes) {
        $answer = Read-Host "确认从当前项目卸载 Workflow Loop 吗？输入 yes 继续"
        if ($answer -ne "yes") {
            Write-Host "已取消卸载。"
            exit 0
        }
    }
    $wfCmd = Get-Command workflow -ErrorAction SilentlyContinue
    if ($wfCmd) {
        & $wfCmd.Source --project-root $ProjectRoot maintain uninstall --confirm --json
        exit $LASTEXITCODE
    }
    $wfDir = Join-Path $ProjectRoot ".workflow_loop"
    if (Test-Path -LiteralPath $wfDir) {
        Remove-Item -LiteralPath $wfDir -Recurse -Force
        Write-Host "已移除 $wfDir（未动任何业务代码与 spec/）。"
    } else {
        Write-Host "项目已处于未安装状态，无需清理。"
    }
    exit 0
}

Write-Host "=== 全局侧卸载预览（仅删受管 workflow 全局命令，不扫描其他项目、不动用户原有 PATH）==="
if (-not $Yes) {
    $answer = Read-Host "确认卸载电脑全局 workflow 命令吗？输入 yes 继续"
    if ($answer -ne "yes") {
        Write-Host "已取消全局卸载。"
        exit 0
    }
}

if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv tool uninstall $ProductName 2>$null | Out-Null
}
Write-Host "全局卸载完成（重复执行幂等通过，未改动用户原有 PATH 或其他项目）。"
