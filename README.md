# RepoHarness

统一版本比较、环境构建诊断与未验证提交规则见 [说明](docs/diff-and-environment.md)。

支持通过 **GitHub 官方 MCP** 读取公开 Issue / PR：Issue 接入 Fix，PR 接入 Review。
设置 `.env` 的 `REPOHARNESS_GITHUB_URL` 后仍直接运行 **main.py**；Agent 调用
`prepare_repository` 准备浅仓库，通过统一的 `git_diff` 查看固定版本差异。
已有本地输入及 benchmark 的任务、评分保持不变。[配置与实现说明](docs/github-mcp.md)

工作区初始版本、编辑后版本和测试绑定统一使用 **Git tree ID**，文件编辑返回 blob ID。
Git 对象库位于任务工件内，不操作用户索引或提交。[版本机制](docs/git-versions.md)

实现有限请求重试、输出截断恢复、请求审计及 Review 工具反馈。
工作与评测共用四层上下文，历史整理默认在单次请求达到 48,000 估算 Token 时触发。
评测统一读取 `benchmark.json`，直接在文件中调整数据集、任务 ID 和上下文参数。

日常工作运行 **main.py**，独立数据集评测运行 **benchmark.py**；三个工作模式仍为
normal / review / fix。环境在需要执行测试时自动准备，评测结果保存于独立目录。
配置、源码阅读顺序和两类入口的边界见 [工作与评测说明](docs/work-and-benchmark.md)。

Review 的 8 个开发任务、固定公开数据来源、人工/模型辅助评分与环境选项已接入同一入口。
Fix 和 Review 共用 `benchmark.json`，通过 `mode` 和对应的 `task_ids` 选择；见
[Review 数据与评测说明](docs/review-benchmark.md)、[指标计算与模块对应](docs/review-metrics-and-layout.md)。Review 使用问题匹配指标，不使用 Fix 的 F2P/P2P。

评测在整轮完成且环境/评分正常后生成 summary.md，展示 F2P/P2P、任务成功率、模型轮数、
工具调用数、工具成功率与实际 usage；故障和中断保留 JSON。详见 [指标说明](docs/evaluation-metrics.md)。

模型现在通过 targets 自主选择公开测试，collect_only 可收集 pytest 测试名称；提交时重新测试
当前补丁，独立隐藏评分保持固定。详见 [自主测试与配置可见性](docs/autonomous-testing.md)。

Fix 环境自动准备与独立 F2P/P2P 评测的使用方法见 [环境与评测说明](docs/fix-environments.md)。
仍直接运行 `main.py`；环境在首次测试时准备，benchmark run 则在调用 Agent 前准备。

第一版是一个可以直接运行的交互式 Coding Agent：输入任务，模型自主选择工具，读取工具结果后继续行动，直到给出回答。执行路径沿用 learn-claude-code 的模型—工具—观察结果循环。

## 怎么用

1. 打开项目根目录的 **.env**，明确填写协议、API Key、模型与服务基址。
2. 在 IDE 中选择 **repo** Conda 环境作为 Python 解释器。
3. 直接运行 **main.py**，在程序里输入任务。

如果使用终端，启动只需要 **python main.py**，不再传 run、demo、--prompt 或 --workspace 参数。

可以输入：

- 看一下这个项目的目录结构。
- 找到 AgentRuntime 的定义，解释主循环。
- 继续解释刚才的工具调用结果是怎么回到模型的。

程序会显示调用了哪些工具和部分结果，然后打印 Agent 的回答。后续问题共享当前上下文。输入 **clear** 清空历史，输入 **exit** 退出；重新启动程序会开始新的会话。

工作目录、模型和服务地址都放在 .env。默认工作目录是项目自身，可以修改 REPOHARNESS_WORKSPACE 指向你的代码仓库。不将密钥写入 Python 代码；文件工具不读取 .env 或 Git 内部数据。

## 最值得先读的代码

按这个顺序阅读：

1. **main.py**：启动入口。
2. **src/repoharness/app.py**：装配模型、工具和上下文，接收用户输入。
3. **src/repoharness/runtime/loop.py**：模型调用工具，接收观察结果，再继续循环。
4. **src/repoharness/tools/**：文件列表、读取、搜索，以及统一工具分发。
5. **src/repoharness/context/conversation.py**：保存用户消息、模型消息和工具结果。
6. **src/repoharness/models/model_client.py** 与两个 message_adapter：调用官方 SDK，转换协议格式。

Runtime 不读取 .env、不打印交互界面、不直接操作文件，也不包含 PR Review 业务逻辑。

## 当前能力

- 工具：list_files、find_files、read_file、search_text；支持目录/搜索分页、行范围读取和长行续读。
- 上下文：同一程序内连续多轮对话，保存完整消息历史和工具结果。
- 模型：OpenAI-compatible 与 Anthropic 两种 SDK 格式；离线脚本模型仅用于测试与明确标注的演示。
- 基础保护：共享路径边界、具体参数反馈、文件失败分类、输出/扫描限额、轮数和工具调用上限。
- 任务副本：每次启动复制目标仓库，原目录不作为 Agent 的写入目标。
- 编辑与验证：Review/Fix 权限、唯一匹配 edit_file、可自主选择目标的 Docker run_tests。

默认 normal 模式用于只读查询与代码解释；review 用于固定版本审查；fix 可编辑获准生产文件。测试在 Docker 临时副本中运行，不回写原仓库。固定版本 PR Review、代码证据与结构化报告已接入；Fix 完成校验与 Patch 导出已接入；上下文压缩和持久化恢复仍在后续计划中。

测试、类型检查和打包是开发辅助，不是启动 Agent 的步骤，暂时无需先读。需要时看 [开发说明](docs/development.md)。核心循环的学习说明见 [第一天说明](docs/day01-loop.md)。工具使用和源码阅读顺序见 [第二天说明](docs/day02-tools.md)，当前里程碑见 [执行计划](docs/project-plan.md)。

## 模型协议

.env 中必须显式填写 REPOHARNESS_API_FORMAT=openai 或 anthropic。密钥使用 REPOHARNESS_API_KEY，模型和地址由你所用服务决定。仍然直接运行 main.py；详见 [模型协议与 Loop 的对应关系](docs/model-protocols.md)。

实际大模型调用集中在 src/repoharness/models/model_client.py 的具体类 ModelClient.complete() 中。app 直接创建这个类，格式转换辅助函数不发送请求。

第二天工程验收：四个只读工具、失败后的继续执行及真实仓库定位读取已验证；详见 [验收记录](docs/day02-validation.md)。

第三天真实验收已完成：原仓库哈希保持不变，错误版本在容器中失败，修改任务副本后 7 个测试通过。仍直接运行 main.py；新增配置和代码阅读顺序见 [第三天说明](docs/day03-isolation.md)，实际结果见 [第三天验收](docs/day03-validation.md)。

无需模型密钥的完整演示入口是 examples/day03_acceptance.py，可在 repo 解释器中直接运行。它使用真实 Docker，不会在服务缺失时退回宿主测试。公开 .env.example 仅保留占位符，真实 .env 不应作为测试容器输入。

## 第四天：固定版本代码审查

保留直接运行 main.py 的用法。在现有 .env 中设置 REPOHARNESS_TASK_MODE=review、REPOHARNESS_REVIEW_CONFIG=review-input.example.json，并按需要配置任务仓库和测试入口，
即可审查自带人工案例；模型配置保持原有设置。Review 输入为两个完整目录快照，
运行时以 Git tree 固定两侧快照并通过 Git diff 比较，不修改原目录或原仓库的 Git 状态。

新增 git_diff、read_review_file、submit_findings。模型提交结构化 finding，
程序校验路径、版本、变更行与证据，再生成 JSON / Markdown 报告。
共享 Loop 通过可选完成检查阻止未提交结果就提前结束，不包含 Review 业务逻辑。

[第四天说明与阅读顺序](docs/day04-review.md) ·
[验收记录](docs/day04-validation.md) ·
[实际审查报告](artifacts/day04-review/report.md)

无需模型密钥的演示入口是 examples/day04_demo.py：离线脚本模型驱动真实 Runtime 和工具，
使用真实 Docker 验证 base 通过、head 回归失败。案例标记为 synthetic，
只证明工程链路，不代表真实模型审查准确率。

## 三种任务模式与公共结果

仍然直接运行 main.py，通过 .env 中的 REPOHARNESS_TASK_MODE 选择能力：

| 模式 | 用途 | 工具与完成方式 |
|---|---|---|
| normal（默认） | 查询文件、搜索、解释仓库 | 四个只读工具，直接自然语言回答 |
| review | 固定 base/head 的代码审查 | 只读工具、diff、证据读取、finding 提交；需通过审查完成检查 |
| fix | 修改获准的生产文件 | 只读工具、精确编辑、隔离测试、补丁查看与提交；提交时重新测试最新补丁 |

normal 不读取审查输入或测试配置，也不构造 Docker 执行器。review 必须设置
REPOHARNESS_REVIEW_CONFIG。normal/fix 会忽略留在 .env 中的审查配置，不会隐式切换模式。
review/fix 在发现仓库测试框架或有可信测试配置时提供 run_tests。

所有模式在代码副本之外保存 run-config.json、events.jsonl、session.json、run.json、
result.md 和 turns/逐轮结果。后续回答及 clear 不删除已完成轮次，result.md 累计展示各轮回答。
Review 另有输入、证据、findings.json 和 report.md；Fix 另有 patch.diff、fix-result.json 和自己的 report.md。normal 不生成任务报告。
配置快照使用明确的字段清单，不保存模型 API Key。运行日志含对话和工具内容，请按本地项目资料保管。
过程快照用于排查问题，完整的 resume、自动重放与恢复仍在后续计划中。

源码阅读顺序和目录含义见 [模式与公共工件](docs/modes-and-artifacts.md)。

## 第五天：完整小型修复

依然直接运行 main.py。在 .env 中选择 fix、设置任务仓库、可信测试配置，以及 REPOHARNESS_FIX_CONFIG=fix-input.example.json 后，输入“开始修复”。
新增 git_diff 和 submit_fix；提交时重跑模型选择或仓库默认的测试范围，失败反馈返回模型继续修正。
启动时加载并校验 Issue 文件，保存 fix-input.json；后续聊天用于启动和补充约束。完成检查核对最新补丁版本，最后生成 patch.diff、fix-result.json 和修复报告；不自动写回原仓库。

[第五天使用与源码说明](docs/day05-fix.md) · [工程验收记录](docs/day05-validation.md)

examples/day05_demo.py 不需要 API Key，使用脚本模型及真实 Docker 演示错误补丁失败、正确补丁通过。
复用第四天人工案例，只证明工程链路，不报告真实模型的修复率。


## 工具结果的数据流

ToolResult 和 Conversation 直接保存工具对象，到模型适配器和文件写入边界才序列化。
结构化 output 自然成为日志中的对象；文件原文和测试 stdout 保持文本。
已删除 sessions/serialization.py 的递归展开逻辑，不再重复生成 task-config.json；
完整执行配置统一保存在 run-config.json.execution。
详见 [工具结果数据流](docs/structured-tool-results.md)。


## 四层上下文

任务约束、版本化任务状态、历史整理、工具原文归档与分页回读固定接入共享运行流程。
普通工具结果超过 6,000 字符、测试类结果超过 4,000 字符时发送有界预览。
历史整理默认在单次请求达到 48,000 估算 Token 时触发，保护最近 4 个完整工具批次、
尚未送达结果与最新未解决工具错误。原始会话和工具配对继续供校验与审计。

日常运行在 .env 设置 REPOHARNESS_CONTEXT_HISTORY_TRIGGER_TOKENS。
评测统一读取 benchmark.json。在 context.history_trigger_tokens 中直接设置
32000、48000、64000 或其他小于有效输入硬上限的值，然后运行 benchmark.py。
mode 设置为 fix 或 review，task_ids 填写对应任务 ID。
模型窗口按实际服务规格声明。每次运行自动创建独立结果目录。

阈值依据、回读方法和统计含义见 [上下文工程](docs/context-output-budget.md)。
