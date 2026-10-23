# 模式装配与公共工件

直接运行 main.py。真实 .env 未被此次修改覆盖，只需自行选择已有配置中的任务模式：

```dotenv
REPOHARNESS_TASK_MODE=normal
```

normal 仅查询、搜索和解释文件；review 使用固定审查输入；fix 读取固定 Issue，执行编辑、测试和补丁提交。
切换模式后重启程序，工具集合在一次启动期间固定。模型不能通过对话改变权限。
normal/fix 忽略 REPOHARNESS_REVIEW_CONFIG；normal 还会忽略 REPOHARNESS_TASK_CONFIG。
review/fix 必须分别指定 REPOHARNESS_REVIEW_CONFIG / REPOHARNESS_FIX_CONFIG，缺失时提示配置错误。

## 代码执行路径

1. settings.py 读取模式，默认 normal；app.build_runtime 在复制之前再次检查模式。
2. tasks/setup.py 按模式装配提示词和工具，普通模式不创建 Docker 执行器。
3. permissions/policy.py 在实际调用入口继续检查权限，normal 强制只读。
4. Runtime 仍使用同一套模型—工具—观察结果循环，只通过可选 on_checkpoint 通知执行阶段。
5. sessions/recorder.py 保存公共过程、消息和结果；ReviewSession / FixSession 分别保存任务业务工件。

具体类和函数均附中文用途说明，建议先读 tasks/setup.py，再读 app.build_runtime、
SessionRecorder.checkpoint/finish，最后查看 Loop 中的 checkpoint 和逐工具观察回调。
原有 submit_findings 的 Schema、参数校验和模型适配器在本次保持原逻辑。

## 目录含义

```text
运行根目录/<本次运行 ID>/
  workspace/          模型操作的代码副本
  manifest.json       源目录、初始副本和文件哈希
  run-config.json     明确挑选的运行配置，无模型 API Key
  events.jsonl        过程、工具观察和结束事件
  session.json        最新消息与阶段：running / completed / interrupted 等
  run.json            最新运行结果的日志导出，含模式、完整历史、usage 和停止原因
  result.md           累计各轮最终回答与状态
  turns/0001.json     第一轮完整结果，后续轮次独立编号
  turns/0002.json
```

代码副本与这些工件是分开的，文件工具不能访问上层运行目录。
Review 额外写 review-input.json、review-evidence.json（读取证据后）、findings.json、report.md
以及固定 base 副本。review/fix 的可信执行配置保存在 run-config.json 的 execution 字段，不再重复输出 task-config.json。
原来的 review-runtime-config.json 已由公共 run-config.json 取代；旧工件不删除。

## 保存边界与限制

- 每次用户输入、模型请求开始、接受模型回复、配对工具结果后，更新 session.json。
- 权限 Hook 保留检查和结果转换，不再写 tool_finished；每个工具返回后立即记录一次 tool_observation。
- 每轮结束，包括模型错误、预算耗尽和可捕获中断，都保存 run.json、逐轮 JSON 和 result.md。
- 同一会话追加新问题不会覆盖旧轮次文件；clear 只清内存上下文，不删除结果历史。
- 每个文件通过临时文件与原子替换写入；这不代表多个工件构成整体事务。
- 工件写入失败返回 artifact_error，交互程序停止，避免继续执行无法记录的操作。
- 日志含对话与工具输出，配置使用白名单防止自动写出 API Key；日志本身不适合直接公开。
- 尚未实现跨进程 resume、执行中操作核对和重放。过程记录不能被描述为完整恢复能力。
- Fix 要求有效 submit_fix 和最新补丁测试通过，保存 patch.diff；自然语言结束不能代替完成验证。

## 本次验证（2026-10-22）

在 repo Conda 环境中完成离线回归：303 passed，4 skipped。跳过项为 3 个真实 Docker 集成测试和 1 个 Windows 符号链接权限测试。
本次修改涉及的 Ruff 检查通过，12 个相关生产文件的类型检查通过。
覆盖模式工具隔离、审查完成检查、普通与 Fix 公共工件、多轮与 clear、失败工具、中断和工件保存失败。
未调用真实模型 API；未重跑真实 Docker；未修改真实 .env；未执行 Git 操作。


## 日志格式调整：仅实施讨论中的 1–4 项

- events.jsonl 的工具完成记录统一为 tool_observation，不等待同批其他工具完成。
- 编辑只记录 tool_observation，其 result.output 包含文件修改前后哈希与工作区版本；不再单独记录 file_edited。
- turn 是一次用户输入触发的处理；round 是一次模型请求及其后续工具批次。最终回答也占一个 round。
- round_started 在模型请求之前记录，因此超时或模型失败也能定位到正确轮次；新 turn 从 round 0 的准备阶段重新开始。
- run.json 和 turns/*.json 新增 schema_version=3、run_id、task_mode、turn，原有 rounds 仍为本轮总数。
- session.json 同时记录当前 round，使用相同的日志消息导出格式。
- 合法 tool_calls.arguments 以 JSON 对象保存；非法或非对象参数保留 raw_arguments 和 arguments_error。
- 只转换日志导出，不改变内存中的 ToolCall.arguments 字符串协议，也不递归解析 findings 等嵌套字符串。
- 字符串中的真实引号、换行和路径仍须按 JSON 语法转义，不能全局删除反斜线。
- schema_version=3 是日志格式，不能再直接按内部 RunResult 校验；未来恢复需做相应反向转换，当前尚未提供恢复入口。
- 第 5 项暂不实施：turns/*.json 和 run.json 仍包含该轮结束时完整的 Conversation 历史。
- 第 6 项暂不实施：未增加回放器、费用/耗时指标、可视化告警或评测改进流程。

### 第 1–4 项验收（2026-10-22）

- repo Conda 环境离线回归：324 passed，4 skipped。跳过 3 个真实 Docker 集成测试和 1 个 Windows 符号链接权限测试。
- 本次涉及的 Ruff 检查通过；5 个修改的生产文件及 app 调用处的类型检查通过。
- 验证了逐工具即时落盘、单一观察事件、四类工具失败、日志写入失败后的停止与配对结果、参数对象化与原协议不变、模型失败轮次、模式与运行关联字段。
- 专门保留完整历史的回归断言：第二轮工件仍包含第一轮消息，第 5 项没有实施；第 6 项没有扩展。
- 沙箱默认临时目录存在访问限制，回归改用独立可写临时目录与可访问的启动目录；没有为此修改产品代码。
- 新格式只对之后启动的新运行生效，旧工件不回写。未调用真实模型 API，未修改真实 .env，未执行 Git 操作。


### 简化事件字段组装

删除工作区的 set_event_context 和 _event_context，不再在两个对象中同步轮次。
SessionRecorder._record 直接将 self.mode、self.turn、self.round 等写入事件字典。
工作区的 record 只负责追加 JSONL；编辑工具返回变更证据，不自行写入事件。
observe_tool 只记录通用工具观察，不包含针对 edit_file 的专用分支。
修改前后哈希与工作区版本保留在 tool_observation.result.output 中，事件带有 task_mode/turn/round。
本次调整只影响新运行；历史工件中的 file_edited 不批量改写。


### 工具消息与结果对象（日志格式 3）

工具直接返回字典、列表或文本，ToolResult 保存原始类型；Conversation 保存 ToolResult 对象。
两种模型适配器在 SDK 协议边界才编码工具结果，日志通过 model_dump 自然得到对象。
原 sessions/serialization.py 已删除，不再递归猜测 output/content 字符串的含义。
工具参数仍保留原始字符串，由 Recorder 在日志导出时只解析外层，非法原文继续记录。
用户/模型文本、源码原文、容器 stdout 和供应商签名元数据不被递归改写。
session.json、run.json、turns/*.json 继续标记 schema_version=3，对话历史范围不变。
历史工件不批量改写；详细说明见 structured-tool-results.md。

## 第五天补充：Fix 专用工件

Fix 现在通过 get_fix_diff 查看初始到当前的补丁，通过 submit_fix 重新测试配置中的全部入口。
必须有最新的有效提交才能结束；没有测试配置不能通过 Fix 完成检查。
Fix 还需设置 REPOHARNESS_FIX_CONFIG 指向独立 Issue JSON，启动时保存 fix-input.json。聊天中输入“开始修复”即可；重启前不更换固定 Issue。
新增 patch.diff、fix-result.json 和修复 report.md，它们与 Review 的 findings/证据无关。
公共消息、事件、turn/round 与可读 JSON 格式继续沿用原实现；没有增加上下文同步方法。
完整说明见 day05-fix.md。
