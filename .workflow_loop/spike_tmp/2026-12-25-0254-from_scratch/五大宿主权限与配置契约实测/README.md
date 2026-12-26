# SP-001 可复用探测说明：五大宿主权限与配置契约实测

- 依赖：Python 3.11+ 标准库（零三方依赖），以及本机已安装的宿主命令行（`agy`、`claude`、`codex`、`opencode`、`dsh`）。
- 运行方式（从项目根执行）：
  ```bash
  python3 .workflow_loop/spike_tmp/2026-12-25-0254-from_scratch/五大宿主权限与配置契约实测/probe_hosts.py
  ```
- 安全性：100% 本地只读，绝不改动用户全局宿主配置，绝不读取或输出任何密钥、令牌、密码或会话凭据；OpenCode 隔离测试仅在系统 `/tmp` 临时目录创建非敏感示例文件，运行完自动清理。
