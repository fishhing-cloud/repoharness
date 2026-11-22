# GitHub MCP 与 Git 工作副本

## 启动方式

使用 `repo` Conda 环境，仍在 IDE 中直接运行项目根目录的 `main.py`。
在真实 `.env` 中配置链接及 GitHub Token，模型设置保持原样：

```ini
# Issue 链接启动 Fix；将链接换成 /pull/123 则启动 Review。
REPOHARNESS_GITHUB_URL=https://github.com/owner/repository/issues/123
REPOHARNESS_GITHUB_TOKEN=你的令牌
REPOHARNESS_AUTO_ENV=1
```

令牌仅发送到官方 `https://api.githubcopilot.com/mcp/`，不进入模型、Git 参数、
容器或运行配置。不要提交真实 `.env`。依赖包括官方 `mcp` Python SDK；
当前 `repo` 环境已安装，并更新 `pyproject.toml` 与 `requirements.lock.txt`。
Git 需要在宿主 PATH 中，Docker 仍仅用于代码测试。

有 GitHub URL 时，链接类型决定 Fix / Review，不读取旧的 FIX_CONFIG / REVIEW_CONFIG。
`REPOHARNESS_WORKSPACE` 不作为在线任务的操作对象；新工作区创建在 RUNS_DIR 下。
如旧 `.env` 的 TASK_CONFIG / ENVIRONMENT_CONFIG 指向某个数据集专用镜像，
应注释这些旧设置，或改成当前仓库适用的可信配置。
没有镜像配置时，保留现有环境自动探测与构建机制；不保证任意仓库的依赖都能一次构建成功。

可选设置：

```ini
# 仅 Fix 使用；省略时冻结仓库默认分支当时的 SHA。
# REPOHARNESS_GITHUB_REF=main
REPOHARNESS_GITHUB_HISTORY_DEPTH=256
REPOHARNESS_GITHUB_TIMEOUT_SECONDS=120
# REPOHARNESS_RUNS_DIR=E:/python_code/repo_harness_data/work-runs
```

启动后输入“开始修复这个 Issue”或“审查这个 PR”。本版本每次进程绑定一个链接；
换任务需修改 URL 并重启。`clear` 只清对话，不重新选版本或丢弃已有修改。
移除 GITHUB_URL 即回到原来的本地任务入口，单独设置 Token 不会连接 MCP。

## 工具链路

```text
github_issue / github_pr     读取任务原文、评论，PR 还可读取文件/提交列表
        ↓
prepare_repository          固定提交 → 浅获取 → 独立工作副本与比较快照
        ↓
list_files / read_file / search_text / git_diff
        ↓
Review: read_review_file → submit_findings → 原有证据校验与报告
Fix: edit_file → run_tests → git_diff → submit_fix → 原有最新版本验证与补丁
```

这些工具的定义在启动时一次注册，准备后不动态增加 schema。Runtime 与 ModelClient
继续使用同一套主循环、两种模型协议及原有预算。

- MCP：通过官方 Streamable HTTP 和 SDK 管理连接；远端服务只读，应用再次限制方法。
  仓库、编号、端点与凭据由程序绑定，Agent 不能传入任意目标或写入方法。
  先确认仓库公开，再读取任务；`get` 缓存首次元数据，避免运行中 PR 变化切换基准。
- 准备工具：模型发起调用，本地受控 Git 子进程执行；不开放任意 Shell。
  准备前禁止文件、diff、编辑、测试和提交。重复准备复用当前任务，保留已有修改。
- 环境准备：`prepare_repository` 只准备代码和环境服务对象，不安装依赖。
  首次 `run_tests` 或提交测试校验时，原有环境模块才按需构建/复用镜像。
- 远程响应统一经过 ToolRegistry → ToolResult → Trace → 上下文预览/归档/回读。
  工具错误返回结构化反馈，不将 MCP 或 Git 异常伪装成成功。

## Git 版本和边界

**Fix**：默认分支或指定 ref 先解析成 SHA，获取起点和必要对象，不拉全部分支。
即使获取失败后重试也沿用已冻结 SHA，不重新跟随默认分支。

**Review**：固定 PR 的 base tip 与 head SHA，head 按 PR 实际 fork 仓库获取。
在设定深度内逐步加深，找到 merge-base 作为 PR 比较起点；不把目标分支独有的新提交
误当成 PR 改动。不自动 unshallow，超出上限返回 `history_depth_exceeded`。
fork 不可用时仅尝试基仓库保留的同一 head SHA，不能切换到其他版本。

Git 元数据只属于这个任务。Git 工具可以维护 `.git`，普通文件工具继续隐藏并拒绝读取、
搜索和编辑 `.git`。没有开放模型执行任意 Git 命令的接口，不运行 add / commit / push。
Git 子进程禁用用户全局配置、凭据助手、钩子和外部 diff；不递归初始化子模块。
Git 网络操作沿用进程或 Windows 系统代理，不改写全局 Git/代理设置。

`starting_commit` / `base_commit` / `head_commit` 表示固定的历史版本。
`workspace_version` / Fix `base_version` 使用当前代码的 **Git tree ID**；文件版本用 blob ID。
未提交编辑会生成新树，仅修改 `.git` 不会改变代码树。测试、完成校验和上下文失效
均绑定这个 tree ID，不用 HEAD 冒充编辑后的状态。详见 [Git 代码版本说明](git-versions.md)。

原始 head 和 Review base 使用任务目录内的独立 Git worktree；共享该任务已获取的对象，
不是用户原仓库的 worktree。普通工具仅操作任务工作区，执行测试仍使用 Docker 隔离。

## 统一 diff 与证据

在线工作流只注册 `git_diff`：

- Review 不带 path 时列出变更文件，带 path 时读取该文件 diff；首次调用才用 Git 计算。
  任务装配、MCP 元数据读取和准备仓库不会预先生成差异正文。
- Fix 读取当前代码相对固定起点的未提交补丁，编辑后重新计算。
- 参数只能选择仓库内路径和分页，不能改 SHA、比较范围或执行命令。
- `read_review_file` 继续针对固定两侧签发 evidence ID；合法引用不等于问题正确。

Git 缓存整个 diff 不算模型读过。上下文模块在模型请求成功返回后，
将实际发送视图中的正文范围登记到 Review；省略预览与归档指针不会登记为已读。
通过 `read_tool_result(section="diff")` 实际送达的分页同样登记。
记录的某一页也不代表整份 diff 已完整读完。

## 工件与故障定位

复用原来的 run-config、JSONL Trace、逐轮快照、result.md、审查报告或修复补丁，
另有 `repository.json` 记录冻结 SHA、获取深度、工作区版本和任务来源。
MCP 请求与 Git 操作进入同一条 Trace；日志不保存请求鉴权头。

常见错误包括鉴权缺失/连接失败、私库被拒绝、ref 不存在、浅历史深度不足、
Git 获取超时或失败、工作区尚未准备。失败后模型可按反馈重试；不能因此宣称完成。
测试环境故障仍由原有环境和 Docker 模块报告，不退回宿主执行仓库代码。

## 模块阅读顺序

1. `integrations/github/`：官方 MCP 连接、固定目标、响应解包及公开仓库门禁。
2. `repositories/git.py`、`prepare.py`：受控 Git 命令、有限历史与工作副本。
3. `tools/github.py`、`prepare_repository.py`、`git_diff.py`：模型可见的三个入口。
4. `tasks/github.py`、`github_state.py`：装配共享 Loop、延迟绑定任务和送达登记。
5. `repositories/review.py`、`fix/patch.py`：原证据/提交机制的 Git 差异后端。

日常的本地快照和 GitHub 任务统一注册 git_diff，不再保留旧 diff 工具名。
工具委托任务会话计算差异：本地目录输入仍使用快照后端，GitHub 输入使用 Git 后端。
数据集、评分协议和历史结果保持原样；正式评测配置后续另行整理。

官方资料：[GitHub MCP Server](https://github.com/github/github-mcp-server)、
[MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)。
