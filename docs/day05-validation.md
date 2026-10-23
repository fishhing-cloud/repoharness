# 第五天工程验收（2026-10-22）

## 实际结果

本次使用 repo Conda 环境、离线脚本模型、已有 WSL Ubuntu Docker Engine 29.1.3 与现有可信镜像。
模型 API 调用数为 0。原仓库为 examples/day04_review/head，复用第四天人工会员折扣回归，不算独立新样本。

| 阶段 | 实际执行 | 结果 |
|---|---|---|
| 模型提前结束 | 没有 submit_fix | 完成检查拒绝，反馈后继续 |
| 初始缺陷 | Docker unit | 四项中两项失败，退出码 1 |
| 错误补丁 | submit_fix 重新测试 | 两项失败，退出码 1；反馈返回模型 |
| 正确修复 | edit_file 后 Docker unit | 四项通过，退出码 0 |
| 最终提交 | submit_fix 再次运行 unit | 四项通过，退出码 0；与上次同版本、不同容器 |
| 补丁导出 | 初始副本到最终副本 | 仅 pricing/checkout.py 改动 |
| 原目录与测试 | 文件内容哈希比较 | 保持不变 |

容器关闭网络、根文件系统只读、无新增权限和宿主 API Key，原仓库不挂载。
完整执行记录（含镜像 ID、容器 ID、资源约束、版本、测试输出）保存在 artifacts/day05-fix/。

## 补丁独立重放

使用 GNU patch --binary -p1 对原目录只进行 dry-run，正式应用在新建临时副本中。
重放后的完整 manifest 版本与提交验证版本一致。另实际应用五组边界样例：无末尾换行、CRLF、移除末尾换行、添加末尾换行、UTF-8 内容；文件名含空格。
这些检查没有应用到用户原仓库，不依赖 Git。

## 工程回归

- pytest：365 passed，4 skipped，25.90 秒。
- 跳过三项默认关闭的旧 Docker 超时/OOM/大输出集成检查；本日 Fix 演示另实际运行四个容器。
- 另一项因 Windows 创建符号链接权限不足跳过。
- mypy：本次涉及的 11 个生产文件通过。
- Ruff：本次新增 Fix、工具、演示、工程测试及改动的装配/权限/工件模块通过。

新增检查覆盖最新补丁重测、回归入口失败、失败提交反馈、修改后失效、无测试、受保护文件、外部新增/删除、原目录变化、错误测试版本、测试期间改动、Docker 环境失败、超时、中断和预算停止时的补丁保存。旧 normal/review、消息配对、日志可读格式也通过回归。

测试只验证工程机制，不衡量真实模型修复效果。未做隐藏测试、独立 Evaluator、真实历史任务或消融实验；可见测试通过不能证明语义完全正确。

## 查看结果

- artifacts/day05-fix/acceptance.json：真实验收与补丁重放证据。
- artifacts/day05-fix/patch.diff：导出的补丁。
- artifacts/day05-fix/fix-result.json：修复说明、版本、改动文件和测试记录。
- artifacts/day05-fix/report.md：中文修复报告。
- examples/day05_demo.py：在已有 Docker 镜像条件下直接运行，不使用真实模型或 .env 密钥。

本次新增 Harness 自身的工程测试，并同步了旧测试对“Fix 可以不提交就完成”的假设。Agent 实际操作的案例 tests/test_checkout.py 没有修改。
