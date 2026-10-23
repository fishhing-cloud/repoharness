# 第三天：工作副本、权限与 Docker 测试

目标：RepoHarness 操作目标仓库的独立副本；原仓库保留完整，测试只在隔离容器中执行。本次不调用 Git，也不修改主循环和模型协议代码。

## 现在怎样运行

仍然在 repo Conda 环境中直接运行根目录 main.py。原来的模型配置不变；启动后会显示原仓库、任务副本和结果目录。

默认 TASK_MODE=review，允许读取和配置好的测试，禁止编辑。要演示 Fix，在真实 .env 中自行设置：

```dotenv
REPOHARNESS_WORKSPACE=examples/day03_repo
REPOHARNESS_TASK_MODE=fix
REPOHARNESS_TASK_CONFIG=task-config.example.json
```

上面三项配合使用：示例配置只允许编辑 calculator.py，并声明 unit 这个标准库 unittest 入口。程序中可输入“修复 divide 的乘除错误，并运行 unit 验证”。模型仍然只选择工具及其参数，不能自行指定 Docker 命令或宿主 Shell。

本次没有修改实际 .env。公开 .env.example 已换成占位配置，不应再填入真实凭据。

## 三层分工

```text
原仓库
  → workspaces.create_workspace：过滤复制、内容哈希
  → task/workspace：模型能看到和编辑的副本
  → permissions.before_tool：Review/Fix、路径、文件范围、测试入口
  → tools：读取 / 精确编辑 / 请求测试
  → Docker：只读挂载副本，复制到容器临时目录运行
  → task/容器结果.json：退出码、输出、版本和隔离证据
```

### 工作副本

- 默认放在系统临时目录 repoharness-runs/<任务ID>/workspace；每次启动应用创建新任务。
- 运行目录必须在原仓库之外，避免创建副本反过来污染原目录。
- 文件使用真实复制，不使用硬链接、Git worktree、Git 命令或原目录覆盖。
- 排除 .git、真实 .env、虚拟环境、缓存，以及 .ssh/.aws/.codex 等目录；跳过符号链接和 junction。
- 复制前后检查任务文件哈希；文件或目录过多、大小超限、源目录不可读时拒绝把不完整副本作为成功结果。
- 默认上限：5000 个可复制文件、100 MiB 内容、20000 个扫描条目。
- manifest.json、events.jsonl 和可信测试配置保存在 workspace 旁边，文件工具不可越界读取或修改。

原仓库完整性的代码检查覆盖进入任务的文件集合；验收样例的这些文件均保持相同哈希。被过滤的秘密配置不会被删除或改写，另有原配置保留测试。

clear 只清空消息，不撤销副本里的修改。重新启动应用才是一个新任务；副本和结果默认保留，供你查看，不自动删除用户目录。

### 权限与 Hook 位置

权限不是让模型自行遵守的 Prompt。ToolRegistry.execute 只编排下面三步，原来的 _execute 已删除：

```text
before_tool(call, tools) → tool.invoke(arguments) → after_tool(call, output / error)
```

- before_tool：检查工具是否注册、JSON 长度和对象格式；任务策略继续检查 Review/Fix、路径和测试入口。
- invoke：执行具体操作；工具保留自身的 Pydantic 字段校验，以及唯一匹配、文件版本等操作条件。
- after_tool：把正常输出或普通异常统一转换为 ToolResult，任务策略再记录审计。前置检查拒绝时也会进入这里，不会执行 invoke。

policy.py 中的 ToolPolicy 提供通用 Hook；PermissionPolicy 继承它，增加任务权限与审计。注册表没有绑定任务策略时仍使用 ToolPolicy，因此基础输入检查与错误处理一直开启。

Loop 的工具执行入口只得到 ToolResult。ToolError 是工具内部抛出的异常，不是返回值；它和 Pydantic、文件系统异常一起由 after_tool 转成失败结果。KeyboardInterrupt 仍交给 Runtime 按用户取消处理。

权限规则只定义在 check_permission，仅由 before_tool 调用。EditFileTool(workspace) 和 RunTestsTool(workspace, runner) 不接收 policy，也不重复检查任务权限；编辑保留路径检查、唯一匹配、文件变化检查与原子替换，测试执行器保留固定入口和隔离约束。四个只读工具接收 workspace.path，编辑与测试工具接收 workspace 对象。测试工具要求 workspace 与 runner 属于同一任务，入口列表来自 runner 的可信配置。

Agent 调用必须经过绑定 PermissionPolicy 的 Registry。直接 invoke 是可信开发调试使用的内部接口，不提供 Review/Fix 模式或生产文件范围的授权保证；不要用它作为 Agent 的执行入口。

| 操作 | Review | Fix |
|---|---|---|
| 列出、查找、搜索、读取任务文件 | 允许 | 允许 |
| 编辑获准的生产代码 | 拒绝 | 允许 |
| 编辑 tests、test_*.py、conftest 或任务配置 | 拒绝 | 拒绝 |
| 访问副本之外的文件、真实 .env、Git 内部数据 | 拒绝 | 拒绝 |
| 运行已配置的 Docker 测试入口 | 允许 | 允许 |
| 模型提交任意命令、镜像、挂载或环境变量 | 拒绝 | 拒绝 |

可信 task-config 可进一步缩小 editable_patterns 或追加 protected_patterns。非常规命名的测试脚本应由配置明确保护；隐藏测试应保留在独立 Evaluator 侧，不复制到 Agent 的任务仓库。

### 精确编辑

edit_file 只接受 path、old_text、new_text。旧文本须唯一匹配，零匹配、多匹配及重叠匹配均失败。写入前核对文件未变化，使用同目录临时文件原子替换，保留 UTF-8 BOM 和实际换行。

成功结果记录 before_sha256、after_sha256 和 workspace_version，不回显完整替换内容。完整 Patch 生成、Issue 完成验证与回归评测仍属于后续阶段。

## Docker 如何执行

可信配置由你编写，示例：

```json
{
  "image": "repoharness-tests:py312",
  "editable_patterns": ["calculator.py"],
  "tests": {
    "unit": {
      "argv": ["python", "-m", "unittest", "discover", "-s", "tests", "-v"],
      "timeout_seconds": 30
    }
  }
}
```

模型只提交 run_tests(entry="unit")。配置在启动时由宿主加载并保存，不从模型参数或副本中重新读取命令。没有配置入口时，run_tests 明确返回 unknown_test_entry。

测试执行时：

1. 确认 Docker 与本地镜像可用，解析并记录实际镜像 ID。
2. 在运行目录创建 tested-001.json（后续递增），写入 argv、入口和工作区版本；把任务副本只读挂到 /input，把这份工件只读挂到 /control/spec.json。
3. 可信容器入口把 /input 复制到 tmpfs 的 /work/repo。
4. 在 /work/repo 中以参数数组执行命令，不通过 Shell。
5. 宿主读取退出码与实际容器状态，移除容器后，在同一份 tested-NNN.json 中补齐输出、退出码和隔离信息。

同一任务内 run_tests 与 submit_fix 的完成重测共享编号，失败和取消也保留记录。已有编号不覆盖，重新创建执行器时从最大编号继续。容器名称仍使用唯一标识，避免不同任务冲突；不再生成独立的 -spec.json。容器内部仍读取 /control/spec.json 的 argv，现有入口和镜像无需修改。

容器默认：网络关闭、根文件系统只读、非 root 用户 65534、去掉 capabilities、禁止提权、CPU=1、内存=512 MiB、进程=128、临时目录有大小限制。不挂载原仓库、Docker Socket、密钥或其他宿主目录。

测试可以在自己的容器临时副本里写产物；这些内容既不会回写原仓库，也不会回写 Agent 的任务副本。需要执行数据工件回收时再设计明确的导出接口。

输出只保留有限前缀，避免大量打印占满宿主内存。超时先终止容器，再结束附着进程；取消、状态读取失败和普通结束都清理本次容器。测试期间若副本版本变化，退出 0 也会被标记 stale_test_result。

Docker 未安装、服务未启动或镜像缺失都会返回环境失败，绝不在宿主机补跑。退出 0 仅表示该配置命令成功，不足以证明缺陷已正确修复。

## 当前机器与复现

这次已在已有 WSL Ubuntu 中安装并启动 Docker Engine，构建了 repoharness-tests:py312。没有安装 Docker Desktop，没有改 Windows 可选功能。Windows Python 通过 wsl.exe --exec docker 操作它，模型和 API Key 仍在宿主进程。

首次镜像下载遇到 WSL 与本地代理的连通问题，已用临时转发解决；转发进程、端口和 Docker 运行时代理配置已移除。测试容器始终关闭网络。

新机器只需一次性准备 Docker 和可信镜像。可在 Docker CLI 可用的环境执行一次：

```text
docker build -t repoharness-tests:py312 docker
```

这属于环境准备，不是每次启动 Agent 的步骤。新任务需要第三方依赖时，在可信镜像构建阶段预装；运行测试时不会联网安装。

## 推荐源码阅读顺序

1. workspaces/copy_workspace.py：原仓库与任务副本的分离、manifest 和版本。
2. permissions/policy.py：先读 ToolPolicy 的 before_tool / after_tool，再读 PermissionPolicy 的权限与审计。
3. tools/registry.py：只编排前置 Hook、invoke 和后置 Hook，正常失败统一返回 ToolResult。
4. tools/edit_file.py：唯一匹配和原子写入。
5. tools/run_tests.py：只接受入口名，失败转为 ToolResult。
6. execution/docker_runner.py：容器约束、输出、超时、状态和清理。
7. docker/container_entry.py：只读输入变成容器内临时副本。
8. 最后看 app.build_runtime：把以上模块一次性装配，Runtime 不需要理解 Docker。

新增类、函数和关键边界处理都有中文说明。你在第二天文件中增加的手动调试入口保留。

## 验收材料

直接在 repo 解释器中运行 examples/day03_acceptance.py 即可重做完整真实容器验收，不需要模型密钥。它操作 examples/day03_repo 的副本，原样例仍保留乘号缺陷。

- artifacts/day03-acceptance.json：Review 拒写、修复前失败、修复后通过、版本与原仓库完整性。
- artifacts/day03-limits.json：真实超时、OOM、输出限额和容器清理证据。
- docs/day03-validation.md：本次环境和检查结果。

Docker 约束参考官方 [容器运行文档](https://docs.docker.com/engine/containers/run/)；权限/Hook 设计是本项目实现，没有照搬外部 Hook 脚本系统。
