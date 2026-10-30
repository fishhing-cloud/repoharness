# 八个 Review 开发任务与独立评测

本轮将 Review 接入现有 `benchmark.py` 的 `calibrate / run / score`，不改主循环。
数据仍在项目外的 `E:\python_code\repo_harness_data`，不进入项目 Git 索引。
这八项是用于调试和观察效果的开发子集，不是已冻结的保留评测集。

## 来源与选题

选用 [ReviewBench](https://github.com/review-bench/ReviewBench) 的 Python 仓库 PR，固定数据版本
`228f2a8d662c9c1c12d25757e23c52c9a6170d5a`。
源 [manifest](https://github.com/review-bench/ReviewBench/blob/228f2a8d662c9c1c12d25757e23c52c9a6170d5a/corpus/manifest.json)
提供 base/head、PR 原文及变更统计；`golden/*.json` 提供文件、行号、问题文字、TP/FP、严重级别、
类别、scope、难度及判定理由。标签由分类器产生并经过人工复核，仍可能存在争议。
镜像从 `review-bench/<owner>_<repo>` 的固定提交下载 ZIP，无 Git 历史、未来提交和修复答案。

|本地任务 ID|难度|变更文件/行数|观察重点|
|---|---|---:|---|
|allan-mobley-jr__gimmes-468|低|4 / 159|状态与边界条件|
|shaypal5__pr-agent-context-51|低|4 / 112|文档命令、版本指引与实际实现|
|ZhuoZhuoCrayon__throttled-py-135|中|7 / 252|同步/异步 Hook 与异常归因|
|gtronset__tablo-legacy-m3u-30|中|10 / 402|缓存、线程、后台刷新|
|shaypal5__pr-agent-context-75|中|13 / 650|日志解析和跨模块信息传递|
|YasserShkeir__django-smart-ratelimit-25|高|10 / 219|数据库状态、迁移与兼容性|
|Mirkiux__featkit-17|高|2 / 814|生成代码与静态检查的能力边界|
|kutanti__litmusai-67|高|8 / 1293|多维评分与端到端结果一致性|

这里的低/中/高是按变更体量和关联分析需求做的**本地选题分层**，不是模型实测成功率。
原始 finding 的 `difficulty` 保留在私有标注中，不替换成本地标签。
同一仓库的两个 PR 后续划分训练/保留集时应放在同组，并检查是否共享同一缺陷。

旧的三个 Martian/Sentry 案例保留，未计入当前八项。它们超过原有工作副本限制；本轮没有
截断 Sentry 仓库后冒充完整任务，也没有扩大运行时的全局复制限额。

## 数据布局

```text
repo_harness_data/
  review-task-index.json            # 本轮八项清单
  tasks/review/<task-id>/
    base/                          # 完整固定提交快照，含原有测试
    head/                          # Agent 的输入仓库
    review.json                    # 与原有 ReviewInput 协议相同，base_path=base
    task.json                      # 来源、固定 SHA、难度等外侧元数据
    task-config.example.json       # 资源上限，不预选具体测试
    environment.json               # 从公开清单整理的环境提示
    environment-discovery.json     # 静态发现依据
    settings.env.example           # 日常 main.py 的路径示例，无凭据
    base-snapshot.json / head-snapshot.json
  evaluation/review/<task-id>/
    golden-comments.json           # 原始 TP 与 FP 均保留
    reference-groups.json          # 少量相同根因的显式合并及原因
    original-pr.json / provenance.json
  sources/reviewbench-20261030/     # 固定版本来源、许可证、选择元数据
  archives/                        # 完整 ZIP 和下载哈希
```

只有 `head/` 进入 Agent 工作副本。base 由现有固定版本读取工具单独读取；外侧任务目录、
`evaluation/` 和 `sources/` 均不在文件工具根目录。评分时才读取答案；结果不回传模型。
下载档案保留上游许可证，复制时沿用现有秘密文件、链接和缓存过滤规则。

## 如何直接运行

保留原来的 Fix `benchmark-fix.json`。在 `.env` 中只需选择：

```ini
REPOHARNESS_BENCHMARK_CONFIG=benchmark-review.json
```

然后在 IDE 中使用 `repo` 解释器直接运行 **benchmark.py**。
本轮没有自动修改实际 `.env` 或当前 Fix 配置。

示例默认 `operation=calibrate`，不调用 Agent 或评分模型。改为 `run` 后执行普通 Review
任务并独立评分；模型连接复用 `.env` 的显式 OpenAI/Anthropic 配置。

```json
"review": {
  "matching": "llm",
  "environment": "prepare",
  "judge_model": null,
  "max_judge_attempts": 2
}
```

- `matching=llm`：显式允许独立评分模型调用。`judge_model=null` 复用同一模型标识，创建独立
  ModelClient，不共享 Agent 消息；可填另一个兼容同一连接的模型标识。结果标明 `llm_proxy`，
  保存完整判定理由、模型和实际 usage，建议对争议项人工复核。
- `matching=manual`：使用 `benchmark-review-manual.example.json`；有 finding 时先保存
  `judgment-request.json` 与模板，状态为 `awaiting_adjudication`，暂不生成汇总 Markdown。
  人工填写根因匹配后，把文件命名为 `<工作运行目录名>.json` 放入 `decisions_dir`，再 `score`。
- 没有 finding 时，无需调用语义模型就能统计漏掉的参考根因；未完成提交与空提交分别记录。

`score` 与 Fix 一样填写 `predictions`，每项给出 `repeats` 份已有工作运行目录。
它不会重新调用 Agent。Review 的 `matching=llm` 仍会调用**评分模型**；人工模式不需要密钥。

## 环境与 Fix 复用的部分

ReviewBench 没有提供 SWE-bench 那样的仓库测试镜像、环境提交或 F2P/P2P 隐藏测试。
不能把运行评审 Agent 的镜像当成目标仓库环境，也不能编造官方测试判据。

因此环境继续由 **TaskEnvironment → EnvironmentManager → DockerTestRunner** 处理：
读取公开 pyproject/requirements、安装声明依赖、构建缓存镜像，再在禁网、只读、资源受限的
测试容器内运行。环境提示未指定测试文件；测试范围仍由 Agent 自主选择。

- `environment=lazy`：静态 Review 无需构建镜像；第一次 `run_tests` 时走与 Fix 相同的服务。
- `environment=prepare`：评测示例默认选择，在调用 Agent 前准备镜像；公共 run/calibrate
  均支持。构建或收集失败属于环境故障，独立记录，不伪装成审查失败。
- 按需测试时出现 Docker/运行环境故障，同样阻止生成汇总 Markdown；普通断言失败可以作为
  审查依据，不会因此被改记为基础设施故障。
- 包含测试依赖的公开 dev extras 会在构建时安装；首次实际运行发现的构建依赖补充写在外侧
  `environment.json`，不修改目标仓库，不从答案推导测试入口。

测试通过与否不是审查语义正确性的标签。环境验证报告单独记录实际镜像和测试收集结果；
完整测试可能依赖在线服务或外部条件，不能用“收集成功”冒充“全仓库测试通过”。

## 评分口径与数据适配

原始 ReviewBench 接受未改行甚至其他文件的问题，而当前 RepoHarness 要求 finding 定位
在变更行。因此采用明确的本地子集口径：只纳入**位于有 head 变更行的文件、且源标签标为
PR 引入**的 TP；保留其原始根因位置，不把标注文本改写成新问题。参考项另列一个变更行
锚点以说明当前提交范围，`anchor_basis` 区分直接变更行与变更文件上下文。
候选仍必须经过原有变更行和真实证据检查；相同行号或相近措辞本身不能获得 TP。

同一根因的明确重复标注用私有 `reference-groups.json` 合并，每个原始序号最多用一次。
排除项、原始 TP/FP 数、合并原因和有效根因分母完整保存于 `reference-audit.json`。
没有通过范围检查的参考不会悄悄消失，也不会被冒充成“无缺陷 PR”。

评分先重新建立固定快照，并核对下载哈希、初始工作 manifest、PR 描述、base/head 与每条证据
原文/行号/文件哈希，再由人工或独立模型做相同根因的一对一匹配。人工决定绑定内容哈希；
更换报告或标签后，旧决定不能复用。模型输出缺项、重复匹配、引用错误等均由代码拒绝。

主要指标：

- Precision = 唯一匹配根因数 / 候选数。
- Recall = 唯一匹配根因数 / 参考根因数。
- F1 = 2TP / (2TP + FP + FN)。FP 在这里表示固定参考口径下的未匹配候选，包含重复。
- 重复比例、无效引用比例、匹配问题的严重级别准确率。
  合并根因存在多个原始严重级别时，与其中任一标签一致即计为一致。
- 无缺陷任务误报率：当前八项均有参考问题，因此为 N/A；不虚构无缺陷样本。
- 公共指标沿用 Fix：`model_rounds`、`tool_calls`、加权 `tool_success_rate`、实际 `usage`、
  环境准备/Agent/总耗时、运行状态与失败分类。

`resolved_rate`、F2P/P2P 是 Fix 判据，在 Review 中为 N/A。未匹配候选可能是参考集遗漏，
不充分证明问题不成立。原始标签也有主观性；这些结果是**本地固定参考集匹配结果**，
不是 ReviewBench 官方指标/排行榜成绩，也不是经过测试证明的问题正确率。

## 保存与阅读顺序

公共工件仍在工作 `run_dir`，独立评分放在 `benchmark-runs/<campaign>/<task>/repeat-xx/evaluation`。
`summary.json` 始终保留，只有整轮完成且环境/评分无故障、没有待人工判定时才生成 `summary.md`。
Agent usage 与 judge usage 分开，失败的模型评分保留请求与响应，不会伪造零 Token。

源码阅读顺序：

1. `evaluation/config.py`：选择数据集及 Review 判定方式。
2. `evaluation/review_dataset.py`：公开任务到公共工作接口的转换、校准与来源核验。
3. `evaluation/review.py`：原始标签适配、证据复核与指标。
4. `evaluation/review_matching.py`：人工/模型判定协议、内容哈希、一对一约束。
5. `evaluation/review_reporting.py`：Review 专用展示；`benchmark.py` 仍负责编排。

本轮离线测试只验证工程流程；真实模型效果需要另行运行，不使用脚本模型结果包装效果提升。

本轮验收：八个真实仓库均通过 Docker 环境准备和公开测试收集，未改动原仓库。
测试收集成功不等于全部测试通过。环境记录在数据目录的
`review-environment-validation-20261030/summary.json`，实际模型效果本轮未测。

指标公式、原始标签规模、来源及 Fix/Review 文件对应见 [指标与模块说明](review-metrics-and-layout.md)。
