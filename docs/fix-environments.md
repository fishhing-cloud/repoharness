# Fix 环境准备与独立评测

日常工作仍在 `repo` Conda 解释器中直接运行 `main.py`；数据集评测直接运行 `benchmark.py`。数据目录保留在
`E:/python_code/repo_harness_data`，不搬入 Harness 源码目录。
真实 `.env` 没有自动改动，按数据任务里的 `settings-auto.env.example` 填入路径即可。

## 环境准备顺序

1. `environments/manager.py` 首先复用已验证、镜像 ID 一致的本地环境缓存。
2. 显式环境提示或数据集适配器给出 `image` 时，先检查本地镜像，再拉取。
3. 在该镜像上加可信 Runner 入口，保留已有依赖，不重新安装整个依赖环境。
4. 镜像拉取失败时，保存错误；若有 `environment_setup_commit`，下载固定提交作为依赖快照。
   **待修复源码仍然是 `base_commit` 的副本**，不会切换成环境提交。
5. 如果仓库提供 Dockerfile，尝试用经过过滤的副本构建；失败后继续清单发现方案。
6. 静态发现清单、生成安装计划、在构建容器安装、运行环境检查，最多三次有界修正。

环境在第一次需要执行测试时准备，普通文件阅读不会构建镜像。
环境提交使用公开 GitHub ZIP 下载，不执行 Git 命令。任务环境描述仅含 repo、image、
两个 commit 和 version；参考补丁、测试补丁、F2P/P2P 标注仍在 `evaluation/` 私有目录。

`image` 是已经准备好的环境，不等于当前 Agent 补丁。测试复制 `/input` 到容器临时目录，
创建使用现有依赖的 Python venv，优先加载当前源码，并检查已发现包的导入来源。
错误的环境绑定使用 `runtime_environment_failed` 分类，不能算成缺陷修复失败。

## 通用仓库发现

Python 支持 pyproject.toml、静态 setup.py、setup.cfg、常见 requirements、测试 extras、
dependency groups，以及 Poetry/uv 的安装路径。setup.py 不会在宿主执行。
也提供 Node、Go、Rust、Maven/Gradle、.NET、Ruby 和 PHP 的清单规则。
规则识别不等于这些生态均已通过真实端到端验收；以具体环境检查结果为准。

`environment.json` 可补充基础镜像、Python 版本、project_root、系统包和参数数组形式的
安装/测试命令。未识别清单、动态元数据、版本冲突、需要数据库的集成测试、复杂 monorepo、
私有依赖、编译扩展和历史依赖下架仍可能失败。失败保存原因和日志，不宣称任意仓库都能成功。
镜像准备可以联网安装公开依赖；实际 `run_tests` 仍关闭网络，保留资源与文件系统边界。
不转发宿主 API Key、Docker Socket、SSH 和真实 `.env`。

## 缓存和日志

缓存键包含文件内容哈希、环境提示、执行配置和可信入口代码。保存镜像实际 ID；
同一配置复用固定本地镜像。`latest` 不会在每次任务启动时查询远端更新；需要更新时使用新的缓存目录。
构建日志最多 2 MiB，错误尾部另作诊断；超时、构建失败、环境检查失败分别记录。
构建中进程崩溃留下的锁不会自动抢占，确认进程结束后使用新缓存目录即可。

每次运行的 `environment.json` 包含计划、尝试、日志位置、缓存命中与耗时；
最终 `run-config.json` 保存实际准备后的测试配置。失败不会静默回退到宿主运行。

## 独立评测入口

工作入口已经移除 REPOHARNESS_EVAL_TASK 和结束回调中的 Evaluator。
三个工作模式只产生报告/补丁，隐藏测试和正确性评分由 benchmark.py 外层处理。

benchmark-fix.json 的 operation 可选 calibrate、run、score。可用 calibrate 校准环境，
不需要模型 Key；run 复用 tasks.runner 执行工作任务，再评分；score 只读取已有工件。
评测输出不改写工作报告，也不反馈给 Agent。完整配置与边界见
[工作与评测说明](work-and-benchmark.md)。

## 本次验证边界

2026-10-26 重试拉取官方 marshmallow-1359 镜像时，Docker Engine 返回连接 Docker Hub
`registry-1.docker.io:443` 超时。不是镜像不存在的证据；不能将离线模拟测试记为官方镜像验收。
工程离线测试和本地镜像验收结果另以实际记录为准。
具体检查结果见 [验收记录](environment-validation.md)。

源码阅读顺序：`spec.py` → `discovery.py` → `manager.py` → `recipes.py` →
`container_setup.py` → `evaluation/fix.py`。共享 Runtime、模型协议和 Agent 工具接口不承担环境构建职责。

来源：[SWE-bench Harness](https://www.swebench.com/SWE-bench/api/harness/)、
[官方数据说明](https://huggingface.co/datasets/SWE-bench/SWE-bench_Lite/blob/main/README.md)。

同日后续验证：Docker Hub 代理修复后，marshmallow-1359 官方镜像已成功拉取，
独立评测入口已完成缺陷/参考补丁校准。之前的连接超时记录是历史状态。
