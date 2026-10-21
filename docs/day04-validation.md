# 第四天验收记录

日期：2026-10-19。解释器：E:/anaconda3/envs/repo/python.exe。
没有操作 Git、调用真实模型或修改实际 .env。

## 工程回归

- 完整离线 pytest：286 passed，4 skipped。
- 跳过项：3 个第三天真实 Docker 限额用例默认需要显式开启；1 个 Windows 符号链接创建权限。
- 第四天真实 Docker 案例已另外执行，不在上述跳过项中。
- mypy：44 个生产源码文件通过。
- Ruff：第四天新增与修改的源码、演示和测试通过；没有修改用户其他调试文件。

覆盖固定版本、分页、读证据、跨侧错误、新增/删除文件、非法路径/行号、
伪造引用、重复 finding、空结果、快照变化、最近失败提交、完成修正上限、
总轮数、中断保存、工件保存错误与完整工厂运行链路。

## 实际案例

来源为 synthetic 人工构造，模型为 offline_scripted，API 调用 0 次。
两侧是完整目录，测试完全相同。Base 容器四项通过；Head 容器两项失败，
退出码 1，错误为 tests_failed。不是 Docker 环境失败。

实际报告定位：
head / pricing/checkout.py:12，直接扣除折扣百分比常量，导致 10000 分订单
收取 9980 分，而按 20% 折扣应收 8000 分。

证据包含 head 定价实现、关联折扣配置和 base 原实现，均有路径、行号、
快照版本、文件哈希和代码原文。错误证据 ID 先被拒绝，再修正提交成功。
提前自由文本结束被完成校验阻止。最终 6 个脚本模型轮次、8 次工具调用。
两侧源目录与审查副本哈希均保持不变。

输入和输出 Token 未报告，因此为 null；不能将其写为真实模型零 Token。
没有运行正确率 Benchmark、人工盲评、AI Judge 或消融实验。

## 工件

artifacts/day04-review/report.md
artifacts/day04-review/findings.json
artifacts/day04-review/acceptance.json
artifacts/day04-review/review-input.json
artifacts/day04-review/review-runtime-config.json
artifacts/day04-review/review-evidence.json
artifacts/day04-review/run.json

原始 Docker 输出、镜像 ID、隔离配置、报告路径与固定工作区版本保存在 acceptance.json
的 base_tests/head_tests 中，完整运行目录见 run_dir。

## 复现

在 repo 解释器中直接运行 examples/day04_demo.py，不需要 API Key；
默认要求已有 Docker Engine 与 repoharness-tests:py312 镜像，不回退宿主执行。

若只调试协议和控制流，可以从 Python 调用 run_demo(run_docker=False)，
输出会明确记录 docker_executed=false，不当作真实隔离验收。
使用实际大模型的配置方法见 day04-review.md，程序入口仍是 main.py。
