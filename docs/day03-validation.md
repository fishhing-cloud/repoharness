# 第三天工程验收记录

日期：2026-10-17。宿主解释器：E:/anaconda3/envs/repo/python.exe。容器引擎：现有 WSL Ubuntu 中的 Docker Engine 29.1.3。

## 真实容器验收

直接运行 examples/day03_acceptance.py，结果已保存到 artifacts/day03-acceptance.json：

- Review 模式编辑请求被拒绝。
- 缺陷版 divide 使用乘法，容器中 2 个计算测试失败，退出码 1；其余隔离检查正常执行。
- Fix 只在任务副本中把乘法改成除法。
- 修复后容器内 7 个 unittest 全部通过，退出码 0。
- 原样例仓库的任务文件哈希未变。
- 容器临时结果文件不存在于原目录和宿主任务副本。
- 两次测试绑定不同 workspace_version，并记录实际 image_id 和 container_id。
- 实际检查了 network=none、只读输入、只读根文件系统、非 root、无 API Key 和 Docker Socket。

样例使用标准库 unittest，不需要把 pytest 安装到容器。整个验收没有请求模型 API、没有执行 Git。

## 真实故障集成测试

显式开启 REPOHARNESS_RUN_DOCKER_TESTS 后，tests/test_day03_integration.py 的 3 个真实容器用例均通过：

1. 超时：等待超过任务限额后，容器被终止，结果为 test_timeout。
2. 内存：在 128 MiB 限额容器申请 256 MiB，触发 OOM，结果为 test_oom。
3. 输出：大量打印只保留有界输出前缀，output_truncated=true。

三次运行结束后，通过 Docker 查询确认容器均不存在。证据摘要独立保存在 artifacts/day03-limits.json；它们不是模拟输出。

## 离线工程回归

- 全量离线测试：222 通过，4 跳过。
- 4 个跳过中，3 个是默认不自动启动的真实 Docker 集成用例，已另行显式运行并全部通过。
- 另 1 个跳过是当前 Windows 权限不能创建符号链接；不把该项视为通过。
- 本次新增/修改模块的 Ruff 检查通过，核心 33 个源文件的 mypy 检查通过。
- 用户手动调试入口保留；全仓 Ruff 还会提示其未使用导入和长行，本次没有替用户删除或改写这些调试代码。

## 仍未完成的后续内容

本次只完成第三天基础与必要的最小编辑工具。PR 固定版本输入、结构化 finding、Patch 导出、Issue 完成验证、上下文压缩、完整会话恢复和正式 Benchmark 仍按计划后续实现。

容器是已配置的进程隔离，不是独立内核虚拟机；现阶段依赖可信镜像、可信任务配置以及仅公开可见测试。隐藏测试与答案仍应由独立 Evaluator 管理。
