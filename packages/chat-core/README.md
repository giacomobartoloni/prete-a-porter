# chat-core

Internal reusable conversational runtime for Prête-à-Porter. Both prete-chat and chat-orchestrator install this package in-process. No independent server or image. Use `chat_core.application.run_chat` and `stream_chat`, with models from `chat_core.models`. Native LangGraph events and callbacks are intentional. Callers own identity, history, quota enforcement and presentation. Shared quota and logging helpers do not participate in the graph. The core invokes specialists through the official A2A SDK and existing agent-support policies.

## Development

```sh
uv sync --locked --extra dev
uv run --locked pytest tests/ -v
```

This is an experimental assistant, not a substitute for pastoral judgment.
