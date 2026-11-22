# 版本比较、环境准备和未验证提交

仍然直接运行 main.py，不新增启动命令，不改真实 .env 或 Git 提交。

## 一个 diff 工具，两种比较方式

模型使用 git_diff；本地 FixSession / ReviewSession 的接口统一为：

```python
get_diff(from_version=None, to_version=None, *, path=None,
         offset=0, max_chars=3000, limit=20)
```

两个版本都省略：Fix 比较起始代码树与当前代码；Review 查看固定 PR 范围。
两个版本都填写：比较本任务登记过的两棵完整 Git tree，可读取过去两次编辑之间的差异。
只填写一个、未知树、blob 或任意 revision 表达式均不接受。

结果包含 from_version、to_version、comparison_kind、offset 和 next_offset。
comparison_kind=task 表示正式任务范围；versions 表示辅助历史比较。
辅助比较支持正文分页和结果归档，不改变当前代码或测试结论，不计入正式 PR 阅读覆盖。
Review 两侧的独立对象库在需要时导入已登记的树对象，不开放任意外部仓库路径。
登记在 git-versions.json 的 registered_versions 中，只有完整性检查通过的根树会被登记。

## 本次 SuperMew 构建诊断

依据已保留的两份 build-01.log 和该任务 pyproject.toml：

- 第一轮 pip install . 最后记录了 Successfully installed，未发现这一步的安装异常。
- sentence-transformers 等声明引入了 PyTorch、CUDA/NVIDIA、Triton 等大型依赖。
  第二轮日志仍处于下载；环境记录为 interrupted，没有完成镜像交付。
- 原计划先 pip install . 解析当前依赖，然后才 uv export 和 pip install -r，
  会提前下载非锁定依赖，并可能在锁文件安装时再次调整版本。
- 日志线程使用 read(8192) 且未主动 flush，小输出可能迟迟不可见。
- 构建步骤完成后才写 attempts，构建期间 environment.json 的 attempts 可能为空。

修正：uv.lock 存在时，优先导出并安装锁定依赖，再 --no-deps 安装项目；
所需测试组在导出时选择，避免重复安装。生成镜像禁用 pip/uv 下载缓存，
保留已安装依赖；使用 read1 并立即 flush，使日志持续可见。
构建开始前就写入运行阶段、日志和超时，取消或超时保留明确状态。
legacy builder 增加 --force-rm 请求清理中间容器；宿主崩溃等情况仍可能需要专项清理。

保留仓库声明的依赖，不自动将 GPU 包替换为 CPU 包。检测到大型机器学习依赖时，
计划给出警告；如需 CPU 专用环境，使用显式 install_commands 或已准备的镜像配置。
本轮仅离线验证计划和进度机制，没有重新安装、拉取或构建大环境。

## 环境阻塞时允许提交

submit_fix 对明确的环境准备失败允许提交，但结果必须是：

```json
{
  "accepted": true,
  "verification_status": "environment_blocked",
  "tests_passed": false,
  "verified_entries": [],
  "environment_blockers": []
}
```

示意中的 environment_blockers 在实际结果里包含执行器的故障记录。
verified_entries 只包含实际通过的入口；部分通过仍不能记为全部通过。
报告标为 submitted_unverified，current_patch_verified=false，verified_version=null。
完成检查接受当前版本的未验证交付，独立评分仍使用真实隐藏测试，不据 accepted 判定修复成功。

只有无测试退出码的明确环境错误允许放宽。真实测试失败、OOM、测试超时、仅收集、
缺少测试配置、无修改、修改测试、路径越界、原仓库变化及版本不一致，继续拒绝。
提交后再次修改代码，必须重新提交。

官方锁文件导出语义参考：https://docs.astral.sh/uv/reference/cli/#uv-export
