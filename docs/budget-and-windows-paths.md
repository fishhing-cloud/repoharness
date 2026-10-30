# 运行预算与 Windows 文件访问

默认预算：64 个模型轮次、128 次工具调用、单次模型调用最多 8192 输出 Token。
工作入口使用 .env 的 REPOHARNESS_MAX_ROUNDS、REPOHARNESS_MAX_TOOL_CALLS 和 REPOHARNESS_MAX_OUTPUT_TOKENS；独立评测在 benchmark-fix.json 中使用 max_rounds、max_tool_calls、max_output_tokens，并保存配置快照。
输出上限仍受实际模型服务支持范围约束；输出截断仍停止，不执行不完整工具调用。本次未新增自动续跑机制。

filesystem.py 在磁盘 I/O 边界转换 Windows 扩展路径；工作区权限判断、报告路径、相对路径及 Docker 挂载继续使用普通路径。
统一覆盖复制扫描、Fix 初始基准和补丁读取、文件读取、搜索、列表与原子编辑；不通过修改系统注册表绕过问题。
新增回归覆盖超过260字符的真实文件操作闭环；另在四类曾失败的仓库副本中验证了基准与长文件读取。

当前八项开发任务清单位于外部数据目录的 rebalanced-fix-selection-20261029.md。难度为人工判断，新增三项没有执行模型评测或 Docker 校准，不承诺成功率提升。
