# SP-002 可复用探测说明：Python 3.15 与 8 项代码门禁实测

- 依赖：本机 Python 3.15+（或任意 Python 3.11+）与 `uv`（自动在系统 `/tmp` 隔离目录拉取并安装 `ruff`、`mypy`、`vulture`、`import-linter`、`pytest`，运行结束后自动销毁临时目录）。
- 运行方式（从项目根执行）：
  ```bash
  python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/Python_3_15_与_8_项代码门禁实测/probe_quality_gates.py
  ```
- 安全性：100% 在系统 `/tmp` 临时沙箱构建最小 5 层样本工程，绝不修改正式代码、不留 `.venv` 或任何缓存垃圾在项目目录内。
