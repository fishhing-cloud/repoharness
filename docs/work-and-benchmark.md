# 日常工作、环境准备与独立评测

现在保留三个工作模式：normal、review、fix。评测是外层执行流程，分别从 main.py 和
benchmark.py 进入，两个文件都可在 IDE 使用 repo Conda 解释器直接运行。

## 两个入口

| 入口 | 配置与职责 |
|---|---|
| main.py | .env 中选择工作模式和仓库，交互执行任务，保存工作报告与补丁 |
| benchmark.py | benchmark-fix.json 选择数据集与任务，非交互执行、独立评分和汇总 |

只有模型连接设置共用 .env。评测不会要求 .env 的工作目录、工作模式或 Fix/Review 输入有效。
Review 已支持单独的八任务配置与根因匹配评分，见 [Review 数据与评测](review-benchmark.md)。
Fix 保持原配置；Review 的 score 可以显式选择独立模型辅助判定，不会重新执行 Agent。
旧 REPOHARNESS_EVAL_TASK 不再由日常工作入口使用；真实 .env 没有自动修改。

run_tests 与 submit_fix 现在允许模型自主选择公开测试目标，不再枚举固定 entry。
用法、配置可见性和评分边界见 [自主测试说明](autonomous-testing.md)。

```mermaid
flowchart TD
    W[main.py 日常工作] --> R[tasks.runner 公共任务执行]
    B[benchmark.py 独立评测] --> D[数据集适配器]
    D --> R
    R --> E[公共环境服务 按需准备]
    E --> A[共享 Runtime / Tools / Context]
    A --> O[工作报告 / Patch / Trace]
    O -->|评测调用| V[独立 Evaluator]
    D -->|仅评分器可见的答案和隐藏测试| V
    V --> S[独立评测结果与汇总]
```

## 环境何时准备

启动任务时只静态发现环境文件与固定测试入口，不联网或调用 Docker。

- normal 目前只提供文件读取/搜索工具，普通查询不会构建镜像。公共会话同样持有环境服务，
  将来开放受控执行能力时可以复用；创建环境本身不会扩大 normal 权限。
- review 静态读取 diff 和代码时不构建；第一次 run_tests 时自动准备。
- fix 第一次 run_tests 或 submit_fix 重新测试时自动准备，后续复用同一环境。
- 评测 run 需要固定测试环境，因此在调用 Agent 前显式请求同一个环境服务准备，
  分开记录 environment_seconds 和 agent_seconds。

手工声明了完整镜像和测试入口时继续支持复用。REPOHARNESS_AUTO_ENV=0 可禁用自动准备。
关闭自动准备且没有测试入口时，Fix 不能标记为验证完成。

生产代码改动通过当前容器副本进入测试，不必每次重建依赖镜像。依赖声明、锁文件或 Dockerfile
变化后，下次执行会重新准备；环境缓存也绑定当前内容哈希。

## 普通仓库怎么准备

没有环境提示时，从仓库的 pyproject.toml、requirements 文件、setup.py/setup.cfg、锁文件、
测试配置和 Dockerfile 发现环境。requirements 可以位于根目录或常见 requirements/ 子目录。
只有工具设置的 pyproject.toml 不会被当成可安装包。

可用 .env 中 REPOHARNESS_ENVIRONMENT_CONFIG 指定补充环境 JSON，或使用目标仓库内的
.repoharness/environment.json。补充信息可以是 Python 版本、基础镜像、系统依赖和固定测试入口，
不要求具备 image、环境提交或任何数据集字段。缓存必须位于原仓库之外。

具体镜像构建、隔离约束和支持边界见 [环境说明](fix-environments.md)。
自动发现是有界尝试；动态依赖、多服务集成或特殊构建仍可能需要补充配置。

## 评测的三种操作

Fix 配置为 `benchmark-fix.json`，Review 配置为 `benchmark-review.json`；任务列表和操作由各自配置的 `task_ids` / `operation` 决定：

| operation | 做什么 | 模型调用 |
|---|---|---|
| calibrate | 缺陷版本与参考补丁校准，验证环境和评分器 | 无 |
| run | 把数据集转成普通任务，执行公共工作流程，然后独立评分 | 有 |
| score | 对已有工作工件独立评分 | Fix 无；Review 的 matching=llm 调用独立评分模型 |

run 使用 .env 的模型连接。它会把公开任务源码发给所配置的模型；本轮工程验证没有调用真实模型。
score 在 predictions 中为每个任务提供 repeats 份运行目录，例如：

```json
{
  "dataset": "swebench_lite",
  "dataset_dir": "../repo_harness_data",
  "task_ids": ["marshmallow-code__marshmallow-1359"],
  "operation": "score",
  "repeats": 1,
  "output_dir": "../repo_harness_data/benchmark-runs",
  "predictions": {
    "marshmallow-code__marshmallow-1359": ["E:/your-work-runs/run-id"]
  }
}
```

score 复用记录中的实际镜像配置，校验源仓库快照与固定 Issue，防止串任务评分。
如果原镜像已被删除，将记录环境错误，不会静默切换评分环境。
评测配置可由 REPOHARNESS_BENCHMARK_CONFIG 指定；相对路径以配置文件所在目录为基准。

目前落地的适配器是本地 SWE-bench Lite Fix 数据包。接口允许新增其他数据集和 Review 适配器；
尚未实现的 Review 正确性评分不会被伪装成通用自动评分。

## 工件边界

- 工作运行目录：manifest、run-config、session、events、工作报告和 patch；不保存隐藏评分结果。
- 评测输出目录：冻结配置、打散后的任务顺序、每项评分和 summary.json/summary.md。
- summary.json 始终保留；summary.md 仅在整轮完成且环境/评分正常时生成。
- 工具成功率与其他指标的口径、输出位置见 [评测指标说明](evaluation-metrics.md)。
- 可见测试反馈与 submit_fix 完成检查始终在工作流程中。
- F2P/P2P、隐藏测试与参考补丁只属于外层 Evaluator，评分后不再调用当前 Agent。
- Trace 和实际 API usage 在公共记录层采集，两类入口复用，不需要额外开启评测。

参考修复校准不计入 Agent 成功率。失败、环境错误和中断保留结果；中断时保存部分汇总并停止队列。
真实 API usage 缺失时保持未知；校准没有模型调用，Token 明确为零。

## 源码阅读顺序

1. app.py：精简后的交互界面和工作入口。
2. tasks/runner.py：公共任务装配、TaskSession 和 RunArtifact。
3. environments/session.py：静态发现、按需构建、复用与依赖失效。
4. tasks/setup.py：模式、工具权限和任务完成检查。
5. evaluation/config.py、datasets.py：独立配置与数据集转换。
6. evaluation/benchmark.py、reporting.py：非交互编排、独立评分与结果汇总。

Runtime 主循环与两个模型协议实现没有因为这次拆分而改变。

本轮检查与真实 Docker 案例见 [验收记录](work-benchmark-validation.md)。
