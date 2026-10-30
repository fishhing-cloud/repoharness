# Review 指标、数据来源与评测模块

## 数据从哪里来

当前八个开发任务来自 [ReviewBench GitHub](https://github.com/review-bench/ReviewBench)，
固定版本 `228f2a8d662c9c1c12d25757e23c52c9a6170d5a`。
来源依据在项目外 `repo_harness_data/sources/reviewbench-20261030/provenance.json`。
此次下载来源是 GitHub manifest、golden JSON 与固定提交 ZIP，未使用 Hugging Face 数据页；
截至本次核对没有确认其官方 Hugging Face 发布页，不能把同名第三方数据集称为本项目来源。
旧 Martian/Sentry 三例来自 [withmartian/code-review-benchmark](https://github.com/withmartian/code-review-benchmark)，
不是本轮八项 ReviewBench 任务。

固定版本的全量源数据：219 个 PR、187 个仓库、4,632 条标注（2,623 TP、2,009 FP），
其中 41 个 Python PR。这是数据集规模，不是本地 Agent 成绩。
八项本地子集有 150 条原始标注：72 TP、78 FP。已有适配记录为 66 个有效参考根因：
相同根因显式合并，且只纳入 PR 引入、文件含 head 变更行的源 TP。原始标签保持不变。

每条 finding 的 15 个原始字段是：`file`、`start_line`、`end_line`、`message`、`tp_fp`、
`severity`、`category`、`scope`、`difficulty`、`context_required`、`tp_fp_justification`、
`severity_justification`、`category_justification`、`producer`、`source`。
其中主要分类维度是 TP/FP、严重级别、问题类别、范围、难度和所需上下文；
文件/行号是定位信息，理由与 producer/source 是解释和溯源信息。原始数据没有 Agent 的
Precision、Recall、Token 数或工具成功率，它们需要运行结果才能计算。

## 指标怎么算

评分将候选与参考按相同根因一对一匹配；人工或独立模型判定语义，代码强制一对一约束，
相同行号或标题相似不等于匹配。独立模型判定属于 `llm_proxy`，需要人工抽查。

- TP：引用有效、成功匹配唯一参考根因的候选数。
- FP：候选总数减 TP，包含重复、引用无效和未匹配项。
- FN：有效参考根因总数减 TP。
- Precision = TP / (TP + FP)。
- Recall = TP / (TP + FN)。
- F1 = 2TP / (2TP + FP + FN)。
- invalid_citation_rate = 引用无效的候选数 / 候选总数。
  引用有效率可由 `1 - invalid_citation_rate` 得到；当前保存字段为无效比例。
  固定版本、路径、侧别、行号、代码原文、哈希和已签发证据对应关系由程序复核，
  无效候选不得计为 TP。引用有效并不证明问题成立。
- duplicate_rate = 判为重复的候选数 / 候选总数，重复不再次获得 TP。
- severity_accuracy = 严重级别与参考一致的匹配数 / TP。
  合并根因的多个原始严重级别中任一一致即可。
- clean_task_false_positive_rate = 无参考根因且产出候选的任务数 / 无参考根因任务数。
  当前八项都有参考问题，此项为 N/A；参考集无标注也不充分证明仓库绝对无缺陷。

例如参考有 5 个根因，Agent 提交 4 条候选，其中 3 条匹配：TP=3、FP=1、FN=2，
Precision=75%、Recall=60%、F1=66.67%。跨任务先加 TP/FP/FN，再算 micro 比例，
不是平均每个任务的百分比。无对应分母时保存 null、展示 N/A。

这些是本地固定参考匹配指标，不能与官方排行榜直接比较。官方方法另有 grounded 和
augmented 两类 Precision/Recall：grounded precision 只对已匹配候选计分，augmented
还分类未匹配候选；本实现将未匹配保留在候选分母，并额外强制代码证据检查，没有复刻
官方完整流程。一个未匹配候选可能是参考集遗漏的真问题，FP 不是严格事实判决。
依据见固定版本 [官方方法](https://github.com/review-bench/ReviewBench/blob/228f2a8d662c9c1c12d25757e23c52c9a6170d5a/docs/METHODOLOGY.md)。

## 公共运行指标

这些来自 RepoHarness 的运行日志，不是 ReviewBench 提供的标签。

|指标|计算依据|
|---|---|
|model_rounds|共享 Loop 记录的模型轮次，按任务累加|
|tool_calls|已处理并生成 ToolResult 的工具调用数|
|tool_success_count / tool_success_rate|ToolResult.ok 为真的数量 / 已处理工具调用总数；跨任务按总次数加权|
|usage|API 返回的输入/输出 Token，累加实际记录；缺失值不补零|
|environment_seconds|环境服务准备环境的耗时|
|agent_seconds|Agent 运行耗时扣除期间追加的环境准备耗时|
|total_seconds|本次任务从加载、执行到独立评分结束的墙钟时间|
|runtime_status / error_type|运行状态、基础设施与评分故障分类|

没有工具调用时成功率为 N/A。Agent usage 与独立 judge usage 分开，统计总支出时要包含
judge，不能只看 Agent usage；当前 Token 数并非账单金额。

## Fix / Review 对应文件

|职责|Fix|Review|
|---|---|---|
|运行配置|benchmark-fix.json|benchmark-review.json|
|公开数据适配|evaluation/fix_dataset.py|evaluation/review_dataset.py|
|独立评分|evaluation/fix.py|evaluation/review.py|
|报告渲染|evaluation/fix_reporting.py|evaluation/review_reporting.py|

`evaluation/datasets.py` 保留公共任务协议与适配器选择；`reporting.py` 保留公共统计、
任务分发和报告保存条件；`benchmark.py`、`app.py`、`config.py` 属于公共编排配置。
`review_matching.py` 是 Review 特有的语义匹配，没有虚构 Fix 对应文件。

默认入口读取 `benchmark-fix.json`，在 `.env` 的 `REPOHARNESS_BENCHMARK_CONFIG` 选择
`benchmark-review.json` 即可切换，仍直接运行同一个 `benchmark.py`。
新实验目录的配置快照也使用相应的 `benchmark-fix.json` / `benchmark-review.json`。
已有历史工件及其旧文件名保留，不修改既有实验。
