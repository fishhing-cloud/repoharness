# 第二天工程验收记录

日期：2026-10-17。环境：E:/anaconda3/envs/repo/python.exe（Conda repo）。

## 已完成验证

- 第二天新增工具验收：62 项通过。
- 全量工程测试：182 项通过、1 项跳过。
- Ruff：源代码和测试检查通过。
- mypy：核心源代码类型检查通过。
- 唯一跳过项：当前 Windows 权限不能创建测试所需符号链接。越界/秘密文件/Windows 数据流参数仍有可执行测试；不把跳过项写成已通过。

## 真实目录烟雾验证

目标仓库：E:/python_code/repo_harness。通过真实 ToolRegistry 和真实文件工具完成：

1. read_file 读取不存在的 tools/not_a_tool.py，返回 file_not_found。
2. list_files 列出 tools，确认 registry.py 存在。
3. find_files 在 src 中定位 src/repoharness/tools/registry.py。
4. search_text 定位 registry.py 内的 def execute。
5. read_file 以原始行号读取该函数的代码片段。

读取成功；没有调用 Git、模型 API 或 Shell 工具，没有读取实际 .env。

## Runtime 恢复验证

离线脚本模型先请求错误路径；真实分发器把失败写入观察结果，下一轮请求可看到 error_type。后续工具成功执行，所有 tool_call_id 与结果配对，最终状态 completed。

另有参数 start_line=0 → invalid_arguments → 下一轮 start_line=1 → 读取成功的恢复案例。

这证明控制流、工具与反馈链路可用，不代表真实模型在任意任务上都会自行纠正。真实模型效果与成本尚未评测。

## 与原有测试的同步

开始本次工作时，全量测试因用户已删除 models/fake.py 而不能收集；离线模型迁移到 tests/fakes.py，没有恢复生产模块。

运行计数字段按现有 tool_counts 更新断言。原来的动态工具缓存测试改为验证已确定的固定工具首次编码后复用。旧 URL 自动修正测试改为检查当前支持的显式 SDK 基址：OpenAI 使用完整 API 基址（通常以 /v1 结尾），Anthropic 使用 SDK 将要追加 v1/messages 的服务基址。模型生产代码未改动，也未增加原来已移除的 URL 自动修正行为。

没有通过排除这些测试来获得全量通过。
