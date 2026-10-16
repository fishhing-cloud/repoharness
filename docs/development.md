# 开发辅助说明

日常使用直接运行 main.py。这一页只在修改代码、需要验证行为或重新安装环境时阅读。

现有 repo Conda 环境已安装项目依赖。新机器先根据 environment.yml 创建同名环境，再安装项目。

开发检查分别使用 pytest、Ruff 和 mypy。它们用于验证实现，不会在用户启动 Agent 时运行：

- python -m pytest
- python -m ruff check .
- python -m mypy

测试中的 ScriptedModel 不调用真实模型，用于重复验证主循环。模型适配器使用模拟 HTTP 请求检查协议；真实模型效果需要另做任务评测。

requirements.lock.txt 保存已安装的精确依赖。工具源码放在 tools，模型协议放在 models，上下文放在 context，核心循环放在 runtime。不要把 PR Review 规则和用户交互代码加入主循环。

## Windows IDE 的环境隔离

2026-10-15 修复：IDE 直接使用 repo/python.exe 时，可能仍启用用户级 site-packages，导致用户目录中的旧 pydantic-core 覆盖 Conda 环境的正确版本。

当前 repo 环境已安装环境内的 00_repo_env_isolation.pth 与 _repo_env_isolation.py，启动时移除用户级包搜索路径。直接运行 main.py 无需增加参数。

若未来重新创建环境，应在 IDE 的运行配置中设置 PYTHONNOUSERSITE=1；environment.yml 的变量仅在 Conda 激活时可靠生效。
