# Gateway

An LLM and MCP proxy that sits between the agent and model providers. It records prompts, responses and tool calls, signs them and forwards them to ingestion.

## Layout

- Rust, Tokio, Axum, rustls
- OpenAI-, Anthropic- and Mistral-compatible endpoints
- MCP proxy built on `rmcp`

## Notes

Real provider API keys never reach the agent: the agent only holds a short-lived gateway token.

Status: not started. See the [roadmap](../ROADMAP.md).
