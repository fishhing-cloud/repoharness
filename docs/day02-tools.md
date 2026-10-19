# 第二天：仓库工具与失败反馈

目标：模型能通过工具定位并读取仓库代码；工具失败时收到具体原因，修正调用后继续执行。

## 直接怎么用

仍然使用 repo Conda 环境，在 IDE 中运行根目录 main.py。模型、仓库目录和协议继续通过 .env 配置，没有新增命令行参数。

可在程序中依次输入：

- 列出 tools 目录，找到负责工具分发的文件。
- 找到 ToolRegistry.execute，带行号读取它的实现，并解释怎样处理工具失败。
- 先尝试读取一个不存在的文件，再根据工具反馈找到正确源码，说明修正过程。

实际选择和调用顺序由模型决定。控制台显示工具名、成功/失败和输出预览；完整结果在当前 Conversation 内存中。

## 四个固定工具

| 工具 | 第二天实现 | 输出与继续方式 |
|---|---|---|
| list_files | 列出单层目录、排序、分页、过滤配置和缓存 | entries、limit_reached、next_offset |
| find_files | 新增：按名称或路径模式递归定位文件 | files、扫描状态、next_offset |
| search_text | 字面搜索、后缀过滤、大小写选择、匹配分页 | 路径、原始行号、命中片段、跳过文件和扫描状态 |
| read_file | 按起止行读取、可选行号、字符预算、长行续读 | 代码文本；截断时给出下一段行列位置 |

四个工具在 app.build_runtime() 中一次性注册，ModelClient 继续复用首次编码的固定工具定义。实际文件读取始终重新执行，不缓存旧文件内容。

## 读代码的推荐顺序

1. tools/registry.py 的 execute：before_tool → invoke → after_tool → ToolResult（第三天已将检查集中到 permissions/policy.py）。
2. tools/read_file.py 的 ReadFileArgs、invoke：参数约束、范围读取和续读。
3. tools/find_files.py 与 search_text.py：文件定位、有限扫描和翻页。
4. tools/workspace.py：共享路径检查和遍历边界。
5. 最后回到 runtime/loop.py，找到 observations 与 conversation.append_results()。

新增或修改的生产工具类、函数和接口均有中文用途说明。base.py 的 ToolError 是工具主动报告预期失败的异常；分发器调用 after_tool 将它变成 ToolResult，不让异常直接打断主循环。

## 一次失败怎样回到模型

```text
模型：read_file(path="wrong.py")
  → ToolRegistry.execute()
  → ToolResult(ok=False, error_type="file_not_found", output="先定位文件后重试")
  → Conversation 保存对应 tool_call_id 的工具结果
  → 下一次模型调用看到失败原因
  → 模型可以 find_files / 修正路径 / 再次 read_file
```

参数校验失败时，output 是含 issues 的 JSON 文本，列出 field、type、message，不回显参数原始值。ToolResult 的结构保持原样：ok、output、error_type。

| 错误类型 | 典型原因 | 建议 |
|---|---|---|
| unknown_tool | 工具名称拼错 | 从反馈中的工具列表重新选择 |
| invalid_arguments | JSON、字段、类型、范围或模式错误 | 按 issues / 提示修正参数 |
| file_not_found | 文件名或路径错误 | 先 list_files / find_files |
| is_directory / not_directory | 文件与目录工具用错 | 换用相应工具 |
| invalid_range | 起始行列超出实际文件 | 减小行列或重新搜索定位 |
| permission_denied | 越界、秘密配置、符号链接目标越界、权限不足 | 改用仓库内可读普通文件 |
| not_text_file | 非 UTF-8 或含 NUL 的文件 | 选择源码文本 |
| file_too_large | 显式目标文件超过读取上限 | 选择更小的源码文件 |
| io_error / execution_error | 文件系统或未预期工具异常 | 反馈失败；调整调用或换工具 |

KeyboardInterrupt 仍由 Runtime 作为用户中断处理，不被包装为普通工具错误。

## 参数示例

```json
{"path":"src/repoharness/tools/registry.py","start_line":25,"end_line":65,"line_numbers":true}
```

read_file 的行号和列号从 1 开始，end_line 包含结束行。默认不加行号，兼容已有纯文本读取。start_column 只作用于起始行，用来续读被截断的长行。

遇到下列提示时，把对应行列放入下一次读取参数：

```text
[truncated; next_start_line=35; next_start_column=17]
```

换行符按文件实际内容保留，LF 和 CRLF 都有无损续读回归。读取字符预算默认 16000、最多 32000，另加简短截断提示；普通文件大小上限为 2 MiB。

```json
{"query":"def execute","path":"src","pattern":"*.py","max_matches":20,"case_sensitive":true}
```

search_text 的 query 始终按字面字符串处理，即使含正则特殊字符也不会被当作正则表达式。pattern 是相对文件名模式，支持 *.py、**/test_*.py；不支持绝对路径或父目录跳转。

list_files、find_files、search_text 都使用 offset 和返回的 next_offset 翻页。游标只针对同一份目录内容；运行期间仓库变化后，应重新定位，不能把它当作持久化快照游标。

## 限额与结果完整性

- 列目录最多检查 10000 个直接条目。
- 递归遍历最多检查 10000 个条目，并在遍历过程中检查约 5 秒时间预算；这是协作式扫描限制，不是进程级超时。
- 搜索默认最多检查 300 个候选文件，可配置到 1000；每个文件最多读取 512000 字节。
- 扫描到大文件、二进制或非 UTF-8 文件时，目录搜索会在 skipped_files 中统计；显式搜索该文件时返回具体错误。
- 达到匹配条数上限且确有额外结果时，next_offset 可用于下一页；达到扫描上限时，返回 limit_reason，并要求缩小 path/pattern。
- limit_reached=true 或 skipped_files 非空表示覆盖范围不完整，不能根据空 matches 断言仓库没有问题。

默认跳过 .git、虚拟环境、依赖目录、构建目录及测试/类型检查缓存；四个工具都阻止读取真实 .env 和 .env.*，保留 .env.example 的读取能力。路径检查同时考虑请求路径和符号链接解析目标。

## 与教学代码的关系

沿用本地 learn-claude-code 的 s02 中“新增工具不修改主循环”和“工具结果回传”的思路，独立组织为工具接口、注册表和具体工具。第二天新增的是行列续读、分页、明确错误分类和受限扫描，没有复制教学示例里的宿主 Shell、写文件和全局替换实现。

本次没有改动 Runtime、Conversation、ModelClient、模型协议适配器或真实 .env。app.py 只补充固定工具注册、使用提示与中文说明。编辑、测试命令和容器隔离仍属于后续阶段。
