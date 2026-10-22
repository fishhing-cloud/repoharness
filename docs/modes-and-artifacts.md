# 模式装配与公共工件

直接运行 main.py。真实 .env 未被此次修改覆盖，只需自行选择已有配置中的任务模式：

```dotenv
REPOHARNESS_TASK_MODE=normal
```

normal 仅查询、搜索和解释文件；review 使用固定审查输入；fix 保留生产文件编辑基础。
切换模式后重启程序，工具集合在一次启动期间固定。模型不能通过对话改变权限。
normal/fix 忽略 REPOHARNESS_REVIEW_CONFIG；normal 还会忽略 REPOHARNESS_TASK_CONFIG。
review 没有审查输入时直接提示配置错误，不降级成普通查询。

## 代码执行路径

1. settings.py 读取模式，默认 normal；app.build_runtime 在复制之前再次检查模式。
2. tasks/setup.py 按模式装配提示词和工具，普通模式不创建 Docker 执行器。
3. permissions/policy.py 在实际调用入口继续检查权限，normal 强制只读。
4. Runtime 仍使用同一套模型—工具—观察结果循环，只通过可选 on_checkpoint 通知执行阶段。
5. sessions/recorder.py 保存三种模式的过程、消息和结果；ReviewSession 只处理审查业务工件。

具体类和函数均附中文用途说明，建议先读 tasks/setup.py，再读 app.build_runtime、
SessionRecorder.checkpoint/finish，最后查看 Loop 中的三个 checkpoint 位置。
原有 submit_findings 的 Schema、参数校验和模型适配器在本次保持原逻辑。

## 目录含义

```text
运行根目录/<本次运行 ID>/
  workspace/          模型操作的代码副本
  manifest.json       源目录、初始副本和文件哈希
  run-config.json     明确挑选的运行配置，无模型 API Key
  events.jsonl        过程、工具观察和结束事件
  session.json        最新消息与阶段：running / completed / interrupted 等
  run.json            最近一轮完整 RunResult，含消息、实际 API usage 和停止原因
  result.md           累计各轮最终回答与状态
  turns/0001.json     第一轮完整结果，后续轮次独立编号
  turns/0002.json
```

代码副本与这些工件是分开的，文件工具不能访问上层运行目录。
Review 额外写 review-input.json、review-evidence.json（读取证据后）、findings.json、report.md
以及固定 base 副本。review/fix 另存可信 task-config.json。
原来的 review-runtime-config.json 已由公共 run-config.json 取代；旧工件不删除。

## 保存边界与限制

- 每次用户输入、接受模型回复、配对工具结果后，更新 session.json。
- 原有权限审计保留，公共 tool_observation 额外关联调用 ID、原参数与实际 ToolResult。
- 每轮结束，包括模型错误、预算耗尽和可捕获中断，都保存 run.json、逐轮 JSON 和 result.md。
- 同一会话追加新问题不会覆盖旧轮次文件；clear 只清内存上下文，不删除结果历史。
- 每个文件通过临时文件与原子替换写入；这不代表多个工件构成整体事务。
- 工件写入失败返回 artifact_error，交互程序停止，避免继续执行无法记录的操作。
- 日志含对话与工具输出，配置使用白名单防止自动写出 API Key；日志本身不适合直接公开。
- 尚未实现跨进程 resume、执行中操作核对和重放。过程记录不能被描述为完整恢复能力。
- Fix 仍未增加完整任务完成验证或 Patch 导出，不把自然语言结束等同于修复正确。

## 本次验证（2026-10-22）

在 repo Conda 环境中完成离线回归：303 passed，4 skipped。跳过项为 3 个真实 Docker 集成测试和 1 个 Windows 符号链接权限测试。
本次修改涉及的 Ruff 检查通过，12 个相关生产文件的类型检查通过。
覆盖模式工具隔离、审查完成检查、普通与 Fix 公共工件、多轮与 clear、失败工具、中断和工件保存失败。
未调用真实模型 API；未重跑真实 Docker；未修改真实 .env；未执行 Git 操作。
