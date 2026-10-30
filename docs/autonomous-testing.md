# 模型自主选择公开测试（2026-10-28）

仍直接运行 main.py。Fix 工具不再要求模型从预设 entry 中选择，改为自主发现并提交测试目标。
原有 Runtime、模型接口、工作副本、测试文件只读边界和独立 Evaluator 保持分工。

## 配置是否进入模型

| 内容 | 是否主动输入模型 | 如何起作用 |
|---|---|---|
| editable_patterns | 不作为字段注入 Prompt 或工具 schema | 权限 Hook 允许/拒绝编辑；失败反馈进入下一轮消息 |
| tests 内部框架命令 | 不整份注入；工具也不再枚举 entry 名称 | 程序决定可用框架和执行方式，模型选择测试范围 |
| 工具 schema 与通用说明 | 是 | 告知 targets、collect_only 的用法和支持范围 |
| 实际命令、选择范围和测试输出 | 调用后作为 ToolResult 输入 | 模型据此判断路径、失败原因和后续动作 |

配置不是秘密；如果人把它放进模型可读仓库，模型仍能通过文件工具主动读取。
当前下载任务的 task-config.example.json 位于 repo 目录外，不是 Agent 工作区的一部分。

## 工具用法

先用文件工具了解公开目录和项目配置。需要测试名时可只收集，不执行：

```json
{"targets": ["tests"], "collect_only": true}
```

模型根据实际代码和收集结果自主选择目录、Python 文件或 pytest node ID，例如：

```json
{"targets": ["tests/test_example.py::test_boundary"]}
```

省略 targets 或传 [] 时使用仓库默认发现设置。pytest 调用不会沿用旧配置中人工指定的文件、
`-k` 等过滤条件；配置中的框架前缀保持可信，模型不能提交 Shell、环境变量或 Docker 参数。
目标仅接受现有公开路径，拒绝越界、私有目录、选项和通配符，最多 16 个目标。

当前目录/文件/node ID 筛选与 collect_only 支持 pytest；其他框架继续支持默认入口。
执行器将相对仓库的目标转换成 /work/repo/ 下的容器路径，兼容 project_root 指定子项目。

## 提交修复

submit_fix 增加同样的 targets 字段：

```json
{
  "summary": "修复边界条件",
  "changes": ["修正生产代码中的条件判断"],
  "targets": ["tests/test_example.py::test_boundary"],
  "unresolved_issues": []
}
```

提交时重新执行当前补丁上的选择范围，不复用之前的成功结果。省略 targets 或传 [] 会运行
仓库默认测试，不会自动沿用上一轮的局部选择。模型应主动补充适当的回归范围。

collect_only 成功只说明收集完成，不能替代测试执行；pytest 没有找到用例也不算通过。
报告记录实际 argv、selection、工作区版本、提交选择和验证范围。通过局部测试不会写成全部
回归通过，也不能证明隐藏测试或缺陷语义正确。

## 数据集与评分

四个已下载 Fix 任务的公开 task-config.example.json 已删除 tests 字段，保留 image、
editable_patterns 和 test_timeout_seconds。REPOHARNESS_AUTO_ENV=1 时按仓库公开清单发现框架。
tests 字段仍兼容人工指定框架命令、非 pytest 默认入口与内部评测，不再是模型的入口枚举。

独立 Evaluator 继续只接收最终补丁，在独立副本注入私有测试并运行固定 F2P/P2P 集合。
模型选择少量测试不会缩小最终评分范围，评分也不会反馈给 Agent。普通公开测试可能无法暴露
目标缺陷；公开测试通过与缺陷修复成功需要分别报告。

本次变更调整了 Agent 能看到的定位线索和工具能力。与旧版本比较效果时，必须分别记录配置
版本、模型、预算和任务，不能把新旧运行混成一组结果。

## 源码阅读顺序

1. tools/run_tests.py：把模型的 targets/collect_only 交给执行器。
2. execution/selection.py：目标校验与受控 pytest 命令构造。
3. permissions/policy.py：工具执行前的权限边界。
4. environments/session.py、execution/docker_runner.py：环境复用、隔离执行与结果落盘。
5. fix/schemas.py、fix/session.py：提交时的选择与最新补丁重测。
6. evaluation/fix.py：独立、固定的隐藏评分规则，未因本次工具选择机制而修改。

本轮工程验收使用脚本模型与真实 Docker，没有调用付费模型，不代表真实模型解题成绩。
精简证据保存在 artifacts/autonomous-testing-acceptance.json；完整测试输出留在证据指向的运行目录。

验收结果：全量工程测试 469 passed、5 skipped；最终路径转换又通过 24 项专项检查。
77 个源文件类型检查通过，本轮修改文件 Ruff 通过。跳过项是两个 Windows 符号链接权限检查
与三个需显式启用的既有 Docker 测试；本轮真实 Docker 验收另行完成，未将跳过项记作通过。

普通人工仓库的真实容器流程与独立评分通过（F2P 1/1、P2P 1/1）。移除预选测试文件后，
marshmallow-1359 再次完成校准：未修复 F2P 0/1，参考修复 F2P 1/1、P2P 76/76。
参考修复校准不能计作 Agent 解题成功。
