# 0042 — Docker MCP Gateway: setup through undenia-gateway

- Status: Draft
- Authors: The Undenia Authors
- Discussion: #91 (connector roadmap RFC #19)

## Summary

Docker MCP Gateway starts MCP servers in containers and offers them to a client as one MCP server. `undenia-gateway` goes in front of it, over HTTP or stdio, and observes, chains and signs every tool call. The connector is a **configuration**, tested with Docker's official image. No code, no package, no image to publish.

## Motivation

The issue planned a service called by the gateway's *interceptors*, before and after each tool call. They cannot give good evidence:

- the `after` interceptor receives the result only: no tool name, no arguments, no identifier. With two calls at the same time, nothing says which result belongs to which call;
- the `before` interceptor receives the tool name and the arguments, but no server name;
- an interceptor that fails makes the tool call fail, so an outage of the service would stop the tools;
- what they send would be declared, not observed.

Going through `undenia-gateway` has none of these limits, and can also refuse a call.

## Design

### Settled questions (#91)

| Question | Answer |
| --- | --- |
| Releases | 0.44.3; oldest supported 0.40.4 |
| Interceptor payload | `before`: `{"Session":{},"Params":{"name","arguments"},"Extra"}`; `after`: the result, or `null` after an error |
| Can an interceptor block? | Yes: what `before` prints replaces the call. The MCP policy of `undenia-gateway` does this without code |
| HTTP | a server of `mcp.servers`, with `MCP_GATEWAY_AUTH_TOKEN` as `bearer` |
| stdio | `undenia-gateway mcp-stdio -- docker mcp gateway run` |
| Server names | `docker` for all. With the `tool-name-prefix` feature, the tool is `<server>__<tool>` |
| Dynamic tools | `mcp-exec` runs another tool, whose name is then only in the hashed arguments. The guide turns the feature off |

### Trust model

Over HTTP, observed evidence: the call goes through `undenia-gateway`. Over stdio, `undenia-gateway mcp-stdio` runs on the client's machine and reports each call to the gateway before it lets it go. In both cases the token gives the agent.

### Failure behaviour

A refused token or a gateway that is down stops the call. A call to a stopped Docker MCP Gateway is recorded with the status `upstream_error`.

## Security considerations

- Hashes only. A property test sends generated arguments, which come back in the results, and looks for them in the export.
- Over HTTP, clients never hold the token of Docker MCP Gateway.

## Alternatives

- **Interceptors**: see Motivation.
- **Its OpenTelemetry spans**: they name the server and the tool, but hold no hash of the arguments or of the result.

## Open questions

- None.
