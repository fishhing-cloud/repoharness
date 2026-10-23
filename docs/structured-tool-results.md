# 工具结果保留对象，边界处序列化

## 当前数据流

```text
tool.invoke → 字典 / 列表 / 文本
after_tool → ToolResult(output=对象或文本)
Conversation → Message(content=ToolResult 对象)
  → 模型适配器：工具结果编码为协议要求的 JSON 文本
  → Recorder：model_dump 得到普通对象，再由文件写入层编码为 JSON
```

例如目录列表直接返回 `{"entries": []}`，不先 json.dumps。
Conversation 保存 `result.model_copy(deep=True)`，不调用 model_dump_json。
所以落盘消息自然是 `content: {ok: true, output: {entries: []}, ...}` 的对象结构，
不用先编码多层字符串，再在日志中反向解析。

## 建议阅读顺序

1. contracts.py：ToolOutput、ToolResult、Message；ModelResponse 的自然语言 content 仍为文本。
2. context/conversation.py 的 append_results：保存工具对象的独立副本。
3. tools/list_files.py 和 tools/run_tests.py：正常与失败结果都不提前 JSON 编码。
4. permissions/policy.py 的 after_tool：统一生成 ToolResult，结构化错误直接保存。
5. models 下两个 message_adapter：仅在工具消息进入 SDK 时生成 JSON 文本；Anthropic is_error 直接读 result.ok。
6. sessions/recorder.py：工具结果自然导出为对象，只对原始工具参数做一次明确的日志解析。

原 sessions/serialization.py 已删除。没有把它的递归展开逻辑搬到别处。
读取源码、JSON 文件原文或容器 stdout 时，文本即使看起来像 JSON 也保持文本，避免日志篡改含义。
字符串中的真实引号、换行、Windows 路径仍按 JSON 标准转义。

## 工具参数为何仍保留字符串

ToolCall.arguments 保留模型原文，非法 JSON 才能经过 before_tool 变成工具失败反馈。
日志只解析参数最外层，使合法 arguments 显示为对象；不会把 findings="[]" 等内层错误自动改成数组。
非法参数保留 raw_arguments 与失败原因。模型调用的参数格式、已有增量编码缓存和供应商签名块沿用原行为。

## 配置与验收

run-config.json 的 execution 已有完整可信测试配置，不再重复输出 task-config.json。
人编写的 task-config.example.json 仍是输入文件，正常读取，不删除。
用户已合并的配置由 Review/Fix 演示共同复用，不恢复旧的独立配置示例。

工程回归：395 passed、4 skipped；57 个生产文件类型检查通过，本次相关 Ruff 检查通过。
跳过项为 3 个默认关闭的旧 Docker 集成测试及 1 个 Windows 符号链接权限用例。
使用离线脚本模型验证模型请求，不发送真实模型 API 请求。
历史运行工件不批量重写；新运行从源头保存对象。


真实演示补充：Review 完成，Fix 经四次真实容器执行完成“缺陷失败 → 错误补丁失败 → 修正通过 → 提交重测通过”，隔离参数和容器清理均核对。
首次尝试的 Docker 未就绪失败也予以保留，没有当作测试通过；确认 WSL Engine 可用后重跑成功。
新日志和验收证据位于 artifacts/structured-tool-results/，其中 initial-docker-unavailable/ 保留环境失败的结构化消息。
脚本模型 API 调用数为零，原案例仓库未修改；该结果不代表真实模型效果。
