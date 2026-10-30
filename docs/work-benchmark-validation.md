# 工作与评测拆分验收（2026-10-26）

使用 Conda `repo` 的 Python 3.12，未调用付费模型，也未执行 Git 操作。真实 .env 未修改。
这份记录验证工程链路，不声称真实模型已经取得任务成功率。

## 自动化检查

- 全量工程测试：445 passed、4 skipped，31.77 秒。
- 跳过项：3 项需要单独开启的 Docker 集成测试、1 项 Windows 符号链接权限测试。
- 已对本轮链路单独完成下述真实 Docker 验收；不将跳过项记为通过。
- mypy：76 个源文件通过；Ruff：本轮修改文件通过。
- 旧测试中的 read_file.path 已同步为当前工具的 file_path；生产工具接口没有改名。

## 普通仓库：真实环境、脚本模型、独立评分

建立一个独立的小型 Python 仓库，包含 pyproject.toml、requirements.txt、生产代码与可见测试。
环境准备、测试与隐藏评分均使用真实 Docker；模型使用 ScriptedModel 固定响应。

验证步骤与结果：

1. 创建会话与静态阅读不调用 Docker。第一次 run_tests 自动发现清单、构建依赖环境。
2. 未修复的可见测试失败，Agent 获得结构化失败反馈。
3. 修改生产文件后，submit_fix 使用同一环境重新测试当前源码并成功提交。
4. 原仓库内容不变，工作目录保存报告、补丁、Trace 与实际镜像配置。
5. 外层 benchmark 的 score 操作将补丁应用到独立评测副本，注入私有测试并执行。
6. F2P 1/1、P2P 1/1；隐藏测试未进入模型请求，评分没有改写工作报告。

原始验收：
`C:/Users/17861/AppData/Local/Temp/rh-separation-real-26/acceptance.json`。
临时目录可能被系统清理；项目中保留了精简的 [验收摘要](../artifacts/work-benchmark-separation.json)。

## 真实 SWE-bench Lite 案例校准

任务：`marshmallow-code__marshmallow-1359`，使用本机已拉取的 SWE-bench 官方镜像。
通过 benchmark 的 calibrate 操作调用公共环境服务和独立评分器。

| 对象 | F2P | P2P | 结果 |
|---|---|---|---|
| 未修复版本 | 0/1 | 保留原始日志 | 正确暴露目标缺陷 |
| 数据集参考修复 | 1/1 | 76/76 | 通过校准 |

该流程模型调用次数为 0，Token 为 0；参考修复通过不计为 Agent 解题成功。
原始配置、环境、测试工件、评分与汇总保存在项目外的数据目录：
`E:/python_code/repo_harness_data/benchmark-runs/54118dedd8ab4d45b73b39640c6083ec/`。

## 当前边界

- 已实现本地 SWE-bench Lite Fix 数据包的适配、校准、模型运行编排与已有工件评分。
- 未发起真实模型的 benchmark run，也没有正式消融或模型效果结论。
- Review 工作模式继续可用；Review 数据集的正确性评分适配器尚未实现。
- 自动环境发现是有界尝试，特殊系统依赖、多服务仓库仍可能需要补充环境配置。
- 其余三个已下载的真实 Fix 任务尚未进行本轮的完整环境与参考补丁校准。

使用与源码阅读顺序见 [工作与评测说明](work-and-benchmark.md)。
