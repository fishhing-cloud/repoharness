# 环境自动准备与 Fix 评测验收（2026-10-26）

使用 `E:/anaconda3/envs/repo/python.exe`，没有调用真实模型或执行 Git 命令，真实 `.env` 未修改。

## 离线工程验证

- 环境发现、镜像优先、固定环境提交回退、缓存、失败记录、报告边界、独立评测、主程序接入，
  以及现有 Fix、输入、Docker 执行与配置相关测试：**119 passed**。
- Ruff 检查本次修改文件通过；mypy 检查 **68 个源文件通过**。
- 全量回归检查点：**387 passed、37 failed、4 skipped**。37 个失败集中在旧测试仍传
  `read_file.path`、当前生产工具已采用 `file_path` 的接口差异；没有将全量检查写成通过。
  本次保留用户的生产工具接口，没有为消除这些旧失败恢复旧参数。
- 两组旧离线 Fix 测试现在显式关闭自动环境准备，避免只测试输入/工件时访问 Docker。

## 真实 Docker 验收

使用已有本地 `repoharness-tests:py312` 作为基础镜像，在独立人工 Python 仓库完成：

1. 静态发现 setup.py，安装测试与项目依赖，构建环境镜像。
2. 在只读根、非 root、关闭网络、资源受限的容器检查测试收集和源码导入来源。
3. 未修复版本独立评测：F2P **0/1**，任务 unresolved。
4. 参考生产补丁独立评测：F2P **1/1**、P2P **1/1**，任务 resolved。
5. 相同环境再次准备命中缓存；直接指定已准备镜像的复用分支也通过。
6. 原仓库文件哈希保持不变；验收结束后没有遗留带 RepoHarness 任务标签的容器。

结果保存在 [验收 JSON](../artifacts/environment-acceptance.json)。
这是工程链路与参考补丁校准，不是大模型解题结果，也不是 SWE-bench 成绩。

真实运行发现并修复了两处模拟测试没有覆盖的兼容问题：

- 本机 Docker 没有 buildx，legacy builder 不接受 `--progress=plain`；构建改为兼容参数。
- 新版 setuptools 的 legacy editable 路径会再次请求隔离构建依赖；运行时安装明确使用
  PEP 517 和已有构建依赖，容器测试期间保持断网。

## 四个 SWE-bench 任务

四个任务的 `environment.json` 与 `settings-auto.env.example` 已写入项目外数据目录。
环境提示只包含 repo、image、base_commit、environment_setup_commit、version。
四个任务的 Python 清单静态发现均成功，参考答案和隐藏测试未放入 Agent 工作区。

重试官方 marshmallow-1359 镜像拉取时，Docker Engine 返回连接
`registry-1.docker.io:443` 超时，未成功下载镜像，不能判定镜像不存在。
因此 **四个真实任务的官方镜像校准仍未完成**，也没有报告任何模型修复成功率。
网络恢复后直接运行 `examples/check_fix_task.py`，先校准任务，再运行 Agent。

使用方法和支持边界见 [环境与评测说明](fix-environments.md)。
