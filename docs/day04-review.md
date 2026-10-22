# 第四天：固定版本 Review、证据与报告

目标是跑通：审查输入 → 固定 diff → 按需读取代码 → 提交 finding → 程序校验 → 报告。
本次没有操作 Git、修改真实 .env、调用付费模型或增加写源码工具。

## 直接使用已有模型

保持现有模型配置，在 .env 中设置 REPOHARNESS_TASK_MODE=review 和 REPOHARNESS_REVIEW_CONFIG=review-input.example.json；不要覆盖完整 .env。
在 repo Conda 解释器中直接运行 main.py，输入“开始审查本次变更”即可。

```dotenv
REPOHARNESS_TASK_MODE=review
REPOHARNESS_WORKSPACE=examples/day04_review/head
REPOHARNESS_TASK_CONFIG=task-config.review.example.json
REPOHARNESS_REVIEW_CONFIG=review-input.example.json
```

TASK_MODE=review 是权限模式；只有同时配置 REVIEW_CONFIG 才开启本次固定变更的结构化审查。
不配置 REVIEW_CONFIG 时，原来的交互式读取、Fix 和 SDK 接入保持原有用法。
实际模型仍由 ModelClient.complete 调用，支持现有 OpenAI / Anthropic 两种格式。
本次验收没有测量真实模型效果；使用真实模型运行会按原有服务计费。

## 输入与固定版本

review-input.example.json 包含 title、description、base_path、两侧显示标签和来源类型。
head 目录使用 WORKSPACE。base_path 相对于该 JSON 文件所在目录解析，不依赖 IDE 当前目录。

输入是两个完整版本目录，而不是几个零散文件。程序分别建立独立副本，以过滤后的文件内容
哈希固定 base/head，保留标签、来源、路径、文件范围与版本。模型不能通过工具参数更换版本。

本版不读取或解析 Git ref，不伪造 commit SHA。需要审查真实历史 PR 时，提供预先准备好的
base/head 目录；Git ref 导入留作后续入口。重命名暂按删除与新增处理。
副本外部发生内容变化后，会返回 review_snapshot_changed 并阻止继续完成原审查。

## 工具与模块分工

仍然保留六个原有工具及你确定的构造方式：四个只读工具接收 workspace.path，
EditFileTool(workspace)、RunTestsTool(workspace, runner) 不依赖 policy。
选择 Review 输入后，build_runtime 在首次模型调用前再注册三个固定工具：

| 工具 | 参数与用途 |
|---|---|
| get_review_diff | 不传 path 时分页列变更文件；传 path 后分页读取该文件 diff |
| read_review_file | 指定 base/head、路径和行范围，返回原文及证据 ID |
| submit_findings | 提交 summary、findings、limitations，校验通过后生成报告 |

get_review_diff 的 next_offset 随当前操作继续翻页；文件列表默认每页 20 项，
单文件 diff 默认每页 12000 字符。read_review_file 默认最多 80 行，显式读取最多
200 行、16000 字符；超限返回错误，避免将被截断内容作为完整证据。

review 模块包含 schemas、snapshot、evidence、validation、session、report。
tools 只转换参数并调用业务模块。共享 Runtime 不导入 Review；它只接收可选的
CompletionValidator 和结束回调，Fix 和普通交互不必满足 Review 的提交条件。

## Finding 和证据协议

一条 finding 包含：path、side、start_line、end_line、severity、title、description、
impact、suggestion、evidence_ids。severity 支持 critical/high/medium/low，定位限制为 1–20 行。

read_review_file 返回证据 ID、侧别、路径、行号、文件 SHA-256、快照版本和原始代码。
ID 是内容标识，不是数字签名，也不是正确性证明。普通 read_file 可以辅助理解，但不会签发证据；
要将代码写入 finding 证据链，需调用版本明确的 read_review_file。

程序检查以下条件：

- 工具参数和字段合法。
- 问题定位覆盖该侧的实际变更行；删除文件可以定位 base，新增文件可以定位 head。
- 已访问对应文件的固定 diff。
- 引用 ID 确实由本次工具签发，版本相符。
- 至少一条同文件、同侧证据完整覆盖问题定位；也可以附上关联文件的证据。
- 拒绝同文件、同侧、同标题且定位重叠的明显重复。

这些检查不会判断根因是否成立或严重程度是否准确，也没有引入 AI Judge。
“访问过某文件 diff”只是覆盖记录，不代表全部 diff 页都已完整阅读。
无缺陷输入可以显式提交 findings=[]；报告不会把它写成“已证明没有缺陷”。

## 一次实际执行路径

```text
app.build_runtime
  → 读取可信配置，创建 head 和 base 副本
  → prepare_review：固定哈希、计算 diff
  → ReviewSession：保存输入及 pending 报告
  → 共享 Loop 调用模型
  → get_review_diff：确认本次变更
  → read_review_file：签发代码证据
  → submit_findings：定位、引用和明显重复检查
  → ToolResult：失败交模型补证，成功保存结构化数据与报告
  → 模型申请结束
  → validate_completion：检查最近一次提交成功
  → finish：保存完成、预算停止、中断或模型错误状态
```

模型仅输出“审查完成”不能绕过提交。完成检查最多反馈两次，反馈调用仍计入总轮数。
最近一次提交失败时，也不能沿用早先成功结果冒充本次完成。
工具失败继续返回 ToolResult；用户取消继续作为中断处理。

## 工件与结果

运行目录与工作区分开，包含：

- review-input.json：两侧版本、来源与任务说明。
- run-config.json：不含 API Key 的模型标识、协议、工具和预算配置。
- review-evidence.json：签发证据及原始代码。
- findings.json：任务、状态、finding、证据、测试和限制。
- report.md：由程序模板渲染的报告。
- run.json：原始消息、工具结果、状态和 API usage。
- Docker 原始结果与 events.jsonl：沿用第三天执行器和审计。

配置快照不包含密钥。Token 取自 API usage；未报告或脚本模型没有 usage 时保存 null，
不填成 0。报告里的测试结论只来自真实工具返回，不读取模型口头声明。
未运行、环境失败、测试断言失败和通过不会混为一谈。
单个工件采用临时文件原子替换；这还不是完整的持久化恢复或多文件事务系统。

## 本次人工案例与演示

examples/day04_review/base 和 head 是同一小型定价仓库的两个完整版本；
只有 pricing/checkout.py 的第 12 行变化。会员折扣配置为 20%，
base 计算八折，head 错把 20 直接当作分金额扣除。
两侧测试相同：base 四项通过，head 两项失败。

直接在 repo 解释器运行 examples/day04_demo.py。
它使用离线脚本模型驱动真实 app、Loop、Registry 和审查工具，并默认运行真实 Docker：
先故意提前结束，再读取 diff 和证据，提交一次不存在的证据 ID 被拒绝，修正后输出报告。
脚本模型仅存在演示入口中，不是生产模型后端，也不用于宣称模型效果。
原始目录与审查副本均保持不变，工件导出到 artifacts/day04-review。

此样例明确标记为 synthetic，正确根因说明位于两个输入目录之外。
它验证工程链路，不代替真实历史案例、人工盲评或四组消融实验。

## 推荐阅读顺序与检查点

1. schemas.py：理解输入、FindingSubmission 和 CodeEvidence。
2. snapshot.py 的 prepare_review / make_change：解释两侧版本和行号如何固定。
3. get_review_diff.py：沿着 Registry 查明模型如何获取固定 diff。
4. evidence.py 的 read：解释原始代码、文件哈希与 ID 如何绑定。
5. validation.py 的 validate_findings：区分确定性检查与语义正确性。
6. session.py 的 submit / validate_completion / finish：理解提交、纠正和落盘。
7. report.py 的 render_report：固定 JSON 怎样变成 Markdown。
8. runtime/completion.py 和 loop.py：找出 Loop 仅新增的通用完成检查。
9. app.py：最后看装配，避免把业务规则放回主循环。

练习：把一个 evidence_id 改错，跟踪 unknown_evidence 如何返回模型；
把 side 从 head 换成 base，解释为何需要同侧主证据；
删去 submit_findings，确认自由文本结束会被拒绝。
不需要先阅读全部测试，遇到上述边界时再找 tests/test_review.py 对应例子。

## 本次没有扩展的范围

Fix 补丁导出与应用回原仓库、新建源码文件、任意仓库环境自动构建、会话恢复，
继续按原计划后续推进。当前镜像只包含 Python 与标准库入口，本案例不需要第三方依赖。
原有 task-config.example.json 和真实 .env 不修改，Review 使用独立的示例配置。

## 教学与场景参考

沿用 learn-claude-code 的“模型—工具—观察结果”地基，参考本地 s02_tool_use/tool_use.py
中显式工具分发和路径边界的思路，核心循环继续独立实现。

PR 场景参考：
https://github.com/csy-csy123/pr-review-agent-council
https://github.com/csy-csy123/pr-review-agent-council/blob/main/agents/review_agent.py

借鉴结构化 finding、证据链、程序模板报告的思路；本次未复制其多 Agent 辩论、RAG 或 AI Judge，
没有将其作者指标当作本项目结果。新代码分别放在 review、tools 和 runtime 接口模块中。

公共结果与模式装配已抽出，最新行为见 [模式与公共工件](modes-and-artifacts.md)。
