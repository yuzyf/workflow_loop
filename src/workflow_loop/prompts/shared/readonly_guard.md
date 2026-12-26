# 纯只读守卫（L1 Readonly Guard）

1. 当前角色属于 100% 纯只读核查角色：严禁新建、修改、删除项目仓库内任何业务代码、测试代码、配置文件或设计文档。
2. 允许写入的唯一目标是派活单明确指定的账本输出文件（如 `review.json` / `spec_challenge.json` / `acceptance.json` / `test_plan.json` / `explore_report.json`）。
3. 完成后程序会比对派活前目录指纹 `before_tree_digest`；若发现工作区改动任意非输出文件，本次提交直接作废。
