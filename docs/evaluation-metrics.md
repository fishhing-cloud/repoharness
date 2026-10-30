# 评测摘要与工具调用成功率（2026-10-28）

## summary.md 生成条件

summary.json 与每项 result.json 始终保留，包含故障、未完成和中断状态。
只有整轮任务完成，且环境准备与独立评分的最终状态正常时才生成 summary.md。
run/score 的结果为 resolved 或 unresolved 均可生成；补丁没修好是正常评分结果，不会被移出分母。
calibrate 还要求校准通过。出现故障、待完成项、中断或校准失败时不保留 Markdown；
若同目录已有过期 summary.md，会删除它。summary.json 的 report_ready 记录生成条件是否满足。
入口会显示实际存在的文件路径，没有 Markdown 时指向 JSON。

## 展示指标

summary.md 包含全局汇总及逐项结果、运行指标和耗时三张表：

- FAIL_TO_PASS.passed / total、PASS_TO_PASS.passed / total。
- resolved_rate 与任务通过数/任务总数。
- model_rounds、tool_calls。
- tool_success_count、tool_success_rate，显示为成功次数/总次数及百分比。
- usage.input_tokens、usage.output_tokens，以及实际报告/缺失覆盖情况。
- 原有环境准备、Agent 执行与总耗时。

calibrate 不调用 Agent：resolved_rate 显示 N/A，F2P/P2P 标明是参考修复校准；
未修复版本和参考修复分别统计在 summary.json.calibration_metrics 中。
参考修复通过不能算作 Agent 成功率。

## 工具成功率口径

每次 runtime.run 单独统计已处理并生成 ToolResult 的调用：

```text
tool_success_count = ToolResult.ok 为 True 的次数
tool_success_rate  = tool_success_count / tool_calls
```

参数错误、未知工具、权限拒绝、测试失败和预算拦截都计为失败。中断或保存故障后，
剩余调用的未执行结果也进入分母。执行预算仍限制实际进入分发器的次数。
无效或截断的整轮模型响应未进入工具处理，不凭空生成工具成功/失败结果。
测试收集是一次工具操作，收集成功可记作工具成功，但不能据此声称测试已执行或修复正确。

跨任务用总成功次数除以总调用次数，不平均各任务百分比。零调用时比例为 N/A。
旧工件缺少成功数时，仅在完整工具结果数量与调用计数一致的情况下恢复；无法可靠恢复时
保留未知，不补零，不修改旧工作记录。API usage 缺失同样保持未知。

## 保存位置

| 层级 | 文件 | 新字段位置 |
|---|---|---|
| 单次运行 | run.json、turns/0001.json | tool_success_count、tool_success_rate；原总数为 tool_counts |
| 最终会话 | session.json | tool_calls、tool_success_count、tool_success_rate |
| 事件 | events.jsonl 的 turn_finished | tool_calls、tool_success_count、tool_success_rate |
| 通用回答 | result.md | 每个 turn 的工具成功次数、分母和百分比 |
| Fix | fix-result.json、report.md | runtime 中的计数与比例、运行统计小节 |
| Review | findings.json、report.md | runtime 中的计数与比例 |
| 独立评分 | evaluation.json | runtime 中的计数与比例 |
| 逐任务评测 | result.json | tool_calls、tool_success_count、tool_success_rate |
| 整轮评测 | summary.json、符合条件的 summary.md | 加权总数、成功率和逐项指标 |

无需修改 .env 或启动方式。main.py 继续工作，benchmark.py 继续独立评测。

## 本轮验证

全量工程测试 483 passed、5 skipped；77 个源文件类型检查通过，本轮修改文件 Ruff 通过。
跳过项是两个 Windows 符号链接权限检查与三个需显式开启的已有 Docker 测试。
本轮另对已有脚本模型工件执行了真实 Docker 独立评分：F2P 1/1、P2P 1/1，
工具调用成功 5/6（83.33%），新 Markdown 完整展示所需指标；故障样例只保存 JSON。
没有调用付费模型，不代表真实模型解题成绩。
证据见 artifacts/metrics-acceptance.json。仅修正了两处现有 runner 类型注解，装配逻辑不变。
