# 第五天：Fix、测试反馈与补丁输出

第五天在现有工具和 Loop 上补齐修复任务。前四天的模型接口、正常查询、Review 证据检查和日志展示沿用现状；不改成复杂 CLI，也不操作 Git。

## 直接使用

在你自己的 `.env` 中设置以下四项，模型密钥和协议维持原配置：

```dotenv
REPOHARNESS_TASK_MODE=fix
REPOHARNESS_WORKSPACE=examples/day04_review/head
REPOHARNESS_TASK_CONFIG=task-config.example.json
REPOHARNESS_FIX_CONFIG=fix-input.example.json
```

先查看或修改 `fix-input.example.json` 中的 Issue 信息，再在 `repo` Conda 解释器下直接运行 `main.py`，输入：

> 开始修复

Issue 信息在启动时已经加载，不需要在聊天中重复粘贴正文。后续可以补充约束，例如“尽量保持原有接口”。一个程序会话固定一个 Issue，切换问题请修改配置后重启；`clear` 只清聊天历史，不更换 Issue。

这使用第四天同一个人工缺陷，便于比较 Review 和 Fix 的执行路径，不算新的独立 Benchmark 样本。测试用现有 `repoharness-tests:py312` 镜像和固定 unittest 入口；无需 pytest。镜像准备方式沿用第三天文档。程序不会自动拉镜像，也不会把失败测试退回宿主执行。没有可信测试配置时仍可读取和编辑，但提交会报告 `missing_test_configuration`，不能标记为修复完成。

## 实际执行路径

```text
main.py → app.build_runtime → tasks.configure_task
  → 读取并校验 Issue JSON，FixSession 保存 fix-input.json 并冻结初始副本
  → 同一个 AgentRuntime.run
  → read/search → run_tests → edit_file → get_fix_diff
  → submit_fix → 重新执行全部可见测试
      失败：ToolResult 包含真实输出 → 模型继续改代码
      通过：记录补丁版本和有效提交
  → 模型申请结束 → validate_completion 检查最新提交与副本版本
  → 保存 patch.diff、fix-result.json、report.md 及公共会话工件
```

`run_tests` 用于模型主动诊断，`submit_fix` 用于程序验收，所以提交会重新测试，即使刚才已通过。两次测试绑定相同补丁版本，但容器运行记录不同。提交后再次编辑，旧验证失效；更晚的失败提交也不能沿用之前的成功。

测试入口全部来自人写的配置，模型不能在提交参数里挑选“容易过”的一部分入口，也不能传入 shell 命令、补丁正文或伪造的测试状态。当前配置中的所有入口都视为完成必需入口；请把必要的回归测试也声明在配置中。

## 建议阅读顺序

1. `fix/schemas.py` 的 FixInput 与 `fix/input.py`：描述字段和本地读取校验；再读 `tasks/setup.py`，看输入如何交给任务与模型。
2. `tools/submit_fix.py`：提交只做参数校验与委派，返回统一 ToolResult 的逻辑仍在 Registry Hook。
3. `fix/session.py`：`submit` 是本日主线，理解为何重测、何时失效、失败如何返回。
4. `fix/patch.py`：初始文件字节在宿主内存冻结，比较当前副本生成 unified diff。
5. `fix/report.py`：程序事实与模型说明分开，测试通过不等同于语义正确。
6. `examples/day05_demo.py`：脚本模型驱动真实工具和 Docker，可以逐步调试，不发 API 请求。

新模块中的中文注释解释各函数、类和关键边界；不用先读测试才能运行。

## 文件与边界

- `fix-input.json`：启动时校验后的 Issue 字段快照，后续聊天不会覆盖。
- `patch.diff`：初始仓库到当前副本的 unified patch，保留 CRLF 和无末尾换行标记；不会自动应用到源仓库。
- `fix-result.json`：改动路径、内容哈希、测试记录、验收版本、未解决事项、真实停止状态。
- `report.md`：可读修复报告，区分 Agent 主动测试和提交时重测。
- `run.json`、`session.json`、`events.jsonl`、`result.md` 等公共工件继续由 SessionRecorder 管理，工具内容保持可读对象格式。

所有工件位于副本外；Agent 仍不能编辑测试、任务配置或任意宿主文件。最终检查复用权限规则，防止副本被外部改动后冒充合法生产补丁。当前编辑工具只修改已有 UTF-8 文件，不新增或删除文件。中断、轮数/工具上限、模型失败时也导出已完成的补丁，并保留未验证状态。

原仓库最终应用入口、会话自动恢复、隐藏测试和独立 Evaluator 属于后续范围。本日只证明工程闭环；脚本模型的预设正确补丁不能用于声称模型修复成功率。


## Issue 文件与执行配置的区别

`fix-input.example.json` 包括 task_id、title、description、reproduction、expected_behavior、source_kind 和 source_url。
前三项必填；其余允许省略。复现步骤必须是字符串数组。默认来源类型为 user_provided，人工案例显式标记 synthetic。

真实 GitHub 案例可以填写原始 Issue 正文、用户报告的复现步骤和来源 URL。
source_url 只作为来源记录，不会自动联网抓取或执行。不要把正确补丁、隐藏测试或事后根因答案填入任务。
输入有 64 KiB 上限，支持 UTF-8 BOM；未知字段和非法类型会拒绝，不会把数组字符串悄悄当作数组。

`task-config.example.json` 仍只声明可信测试入口、镜像和编辑范围。
`.env` 只负责选择模式、目标仓库以及这两个文件的路径。
Fix 模式现在必须填写 REPOHARNESS_FIX_CONFIG；normal/review 忽略此设置。

任务输入以 JSON 数据加入初始上下文，不能改变已有工具、权限或测试配置。
报告和 fix-result.json 记录完整的固定输入，启动时便保存 fix-input.json，尚未发出模型请求也有可核对的任务快照。
