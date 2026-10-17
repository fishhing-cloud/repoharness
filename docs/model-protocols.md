# 单个 ModelClient.complete 实现两种格式

现在 models/model_client.py 中的 ModelClient 是可实例化的具体类，不再是 Protocol。
app.build_runtime() 只构造一个 ModelClient，并把 .env 中明确声明的 api_format 传给它。

调用路径就是：

    loop.py: self.model.complete(messages, tools)
        -> base.py: ModelClient.complete()
        -> if api_format == "openai": 构造 Chat Completions 请求
        -> else: 构造 Anthropic Messages 请求
        -> client.chat.completions.create() / client.messages.create(): SDK 请求
        -> 返回统一的 ModelResponse

## 从哪里读代码

先看 models/model_client.py 的 __init__ 和 complete。两种格式的 SDK 调用、请求参数和 ModelResponse 返回分支都在 complete 中。

openai_message_adapter.py 与 anthropic_message_adapter.py 只剩纯数据格式转换函数，不再定义独立模型类或 complete 方法。
HTTP、认证与响应解析交给官方 openai / anthropic SDK；工具仍由 Loop 执行。

## .env 必须声明格式

项目实际 .env 顶部有醒目的 REPOHARNESS_API_FORMAT=openai 声明。
也可以明确填写 anthropic。缺失、留空或填错都会报配置错误，程序不会猜测。

密钥、模型和接口地址分别使用 REPOHARNESS_API_KEY、REPOHARNESS_MODEL 和 REPOHARNESS_BASE_URL。
切换协议时，需填写对应服务支持的模型名、地址和密钥，随后仍直接运行 main.py。

## Loop 接收的结果

| 原始停止原因 | ModelResponse.finish_reason | 行为 |
|---|---|---|
| OpenAI stop / Anthropic end_turn | stop | 无工具调用且有完整文本时结束 |
| OpenAI tool_calls / Anthropic tool_use | tool_calls | 执行工具，再调用 complete |
| OpenAI length / Anthropic max_tokens | length | 未完成，不执行截断的工具调用 |
| 其他未完成原因 | 保留原原因 | Loop 返回 model_incomplete |

content 为文本，tool_calls 中的 arguments 始终是 JSON 字符串。
usage 来自 API 实际返回值；缺失时为 None。
Anthropic 的 system、tool_use、tool_result 与 OpenAI 的工具消息格式差异由纯转换函数处理。

provider_metadata 保留 Anthropic 内容块，Conversation 在后续请求中深拷贝并回传，避免丢失块顺序或已返回的签名。
这不改变 Loop 的判断逻辑，也不会主动开启扩展思考或服务端工具。

## 官方协议依据

- [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)
- [Anthropic 工具调用](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls)
- [Anthropic 停止原因](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons)

验证使用模拟 HTTP 覆盖真实 Loop 的工具往返，不产生付费模型调用。
