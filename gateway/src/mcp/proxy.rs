// SPDX-License-Identifier: Apache-2.0

//! MCP proxy built on `rmcp`: serves the agent as an MCP server and forwards
//! to the real server as an MCP client. Every `tools/call` goes through the
//! guard (recording and policy); other requests are forwarded unchanged.

use std::sync::Arc;
use std::time::{Duration, Instant};

use rmcp::model::{
    CallToolRequestParams, CallToolResponse, CallToolResult, CompleteRequestParams, CompleteResult,
    ContentBlock, GetPromptRequestParams, GetPromptResponse, InitializeRequestParams,
    InitializeResult, ListPromptsResult, ListResourceTemplatesResult, ListResourcesResult,
    ListToolsResult, PaginatedRequestParams, ReadResourceRequestParams, ReadResourceResponse,
    ServerCapabilities, ServerConfig,
};
use rmcp::service::{RequestContext, RunningService, ServiceError};
use rmcp::{ErrorData as McpError, RoleClient, RoleServer, ServerHandler, ServiceExt};
use serde_json::Value;
use tokio::sync::Mutex;

use super::guard::{CallStatus, CallTicket, Finished, McpGuard};
use super::remote::RemoteGuard;
use crate::secret::Secret;
use crate::token::AgentIdentity;

/// How to reach the real MCP server.
#[derive(Debug, Clone)]
pub enum UpstreamSpec {
    /// Streamable HTTP endpoint.
    Http {
        /// URL.
        url: String,
        /// Bearer token for the upstream server.
        bearer: Option<Secret>,
    },
    /// A local process speaking MCP over stdio.
    Command {
        /// Program.
        program: String,
        /// Arguments.
        args: Vec<String>,
    },
}

type Client = RunningService<RoleClient, ()>;

/// A lazily (re)connected MCP client to the real server.
pub struct Upstream {
    spec: UpstreamSpec,
    conn: Mutex<Option<Arc<Client>>>,
    info: std::sync::Mutex<Option<ServerConfig>>,
}

impl std::fmt::Debug for Upstream {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Upstream")
            .field("spec", &self.spec)
            .finish()
    }
}

impl Upstream {
    /// An upstream that connects on first use.
    pub fn new(spec: UpstreamSpec) -> Arc<Self> {
        Arc::new(Self {
            spec,
            conn: Mutex::new(None),
            info: std::sync::Mutex::new(None),
        })
    }

    /// Returns a live client, connecting if needed.
    pub async fn client(&self) -> Result<Arc<Client>, McpError> {
        let mut g = self.conn.lock().await;
        if let Some(c) = g.as_ref() {
            if !c.is_closed() {
                return Ok(c.clone());
            }
        }
        let c = Arc::new(self.connect().await?);
        if let Some(info) = c.peer_info() {
            let mut cfg = ServerConfig::new(info.capabilities.clone());
            cfg.protocol_version = info.protocol_version.clone();
            if let Some(s) = &info.server_info {
                cfg.server_info = s.clone();
            }
            cfg.instructions = info.instructions.clone();
            *self.info.lock().unwrap_or_else(|e| e.into_inner()) = Some(cfg);
        }
        *g = Some(c.clone());
        Ok(c)
    }

    async fn connect(&self) -> Result<Client, McpError> {
        let unreachable = |e: &dyn std::fmt::Display| {
            tracing::warn!(error = %e, "cannot connect to upstream MCP server");
            McpError::internal_error("upstream MCP server unavailable", None)
        };
        match &self.spec {
            UpstreamSpec::Http { url, bearer } => {
                use rmcp::transport::streamable_http_client::StreamableHttpClientTransportConfig;
                use rmcp::transport::StreamableHttpClientTransport;
                let client = reqwest::Client::builder()
                    .connect_timeout(Duration::from_secs(10))
                    .redirect(reqwest::redirect::Policy::none())
                    .build()
                    .map_err(|e| unreachable(&e))?;
                let mut cfg = StreamableHttpClientTransportConfig::with_uri(url.clone());
                if let Some(b) = bearer {
                    cfg = cfg.auth_header(b.expose().to_owned());
                }
                let transport = StreamableHttpClientTransport::with_client(client, cfg);
                ().serve(transport).await.map_err(|e| unreachable(&e))
            }
            UpstreamSpec::Command { program, args } => {
                use rmcp::transport::TokioChildProcess;
                let mut cmd = tokio::process::Command::new(program);
                cmd.args(args);
                let transport = TokioChildProcess::new(cmd).map_err(|e| unreachable(&e))?;
                ().serve(transport).await.map_err(|e| unreachable(&e))
            }
        }
    }

    fn cached_info(&self) -> Option<ServerConfig> {
        self.info.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    async fn reset_if_closed(&self) {
        let mut g = self.conn.lock().await;
        if g.as_ref().is_some_and(|c| c.is_closed()) {
            *g = None;
        }
    }
}

/// Where tool calls are checked and recorded.
#[derive(Clone, Debug)]
pub enum Guard {
    /// In this process (gateway daemon).
    Local(Arc<McpGuard>),
    /// Through the gateway daemon's API (stdio wrapper).
    Remote(Arc<RemoteGuard>),
}

/// The proxy handler for one MCP server.
#[derive(Clone, Debug)]
pub struct McpProxy {
    server: String,
    upstream: Arc<Upstream>,
    guard: Guard,
    agent: Option<AgentIdentity>,
}

impl McpProxy {
    /// `agent` is fixed for the stdio wrapper; over HTTP it comes from each
    /// request's token.
    pub fn new(
        server: String,
        upstream: Arc<Upstream>,
        guard: Guard,
        agent: Option<AgentIdentity>,
    ) -> Self {
        Self {
            server,
            upstream,
            guard,
            agent,
        }
    }

    fn agent(&self, ctx: &RequestContext<RoleServer>) -> Result<AgentIdentity, McpError> {
        if let Some(a) = &self.agent {
            return Ok(a.clone());
        }
        if matches!(self.guard, Guard::Remote(_)) {
            // The daemon attributes the call to the token's agent.
            return Ok(AgentIdentity {
                id: "remote".into(),
                name: String::new(),
                token_id: String::new(),
            });
        }
        ctx.extensions
            .get::<http::request::Parts>()
            .and_then(|p| p.extensions.get::<AgentIdentity>())
            .cloned()
            .ok_or_else(|| McpError::invalid_request("unauthenticated", None))
    }

    async fn upstream_err(&self, e: ServiceError) -> McpError {
        match e {
            ServiceError::McpError(e) => e,
            other => {
                tracing::warn!(server = %self.server, error = %other, "upstream MCP request failed");
                self.upstream.reset_if_closed().await;
                McpError::internal_error("upstream MCP server error", None)
            }
        }
    }

    async fn before(
        &self,
        agent: &AgentIdentity,
        tool: &str,
        args: &Value,
    ) -> Result<CallTicket, McpError> {
        let res = match &self.guard {
            Guard::Local(g) => g
                .before_call(agent, &self.server, tool, args)
                .await
                .map_err(|e| {
                    tracing::error!(error = %e, "cannot record MCP call; refusing it");
                }),
            Guard::Remote(r) => r.before_call(&self.server, tool, args).await.map_err(|e| {
                tracing::error!(error = %e, "gateway unreachable; refusing MCP call");
            }),
        };
        res.map_err(|()| McpError::internal_error("recording unavailable: call refused", None))
    }

    async fn after(
        &self,
        agent: &AgentIdentity,
        tool: &str,
        ticket: &CallTicket,
        result: &Value,
        status: CallStatus,
        started: Instant,
    ) {
        let res = match &self.guard {
            Guard::Local(g) => g
                .after_call(
                    agent,
                    &self.server,
                    tool,
                    ticket,
                    Finished {
                        result,
                        status,
                        started: Some(started),
                    },
                )
                .map_err(|e| e.to_string()),
            Guard::Remote(r) => r
                .after_call(&self.server, tool, ticket, result, status)
                .await
                .map_err(|e| e.to_string()),
        };
        if let Err(e) = res {
            tracing::error!(error = %e, "cannot record MCP result");
        }
    }
}

impl ServerHandler for McpProxy {
    fn get_info(&self) -> ServerConfig {
        self.upstream.cached_info().unwrap_or_else(|| {
            ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
        })
    }

    async fn initialize(
        &self,
        request: InitializeRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<InitializeResult, McpError> {
        self.upstream.client().await?;
        context.peer.set_peer_info(request.clone());
        self.negotiate_initialize(&request)
    }

    async fn list_tools(
        &self,
        request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, McpError> {
        let c = self.upstream.client().await?;
        match c.peer().list_tools(request).await {
            Ok(r) => Ok(r),
            Err(e) => Err(self.upstream_err(e).await),
        }
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, McpError> {
        let agent = self.agent(&context)?;
        let tool = request.name.to_string();
        let args = request
            .arguments
            .clone()
            .map(Value::Object)
            .unwrap_or(Value::Null);
        let ticket = self.before(&agent, &tool, &args).await?;
        if !ticket.allowed {
            return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                "Undenia gateway: call to `{}` refused ({})",
                super::guard::clean_tool(&tool),
                ticket.reason
            ))])
            .into());
        }
        let started = Instant::now();
        let c = self.upstream.client().await?;
        match c.peer().call_tool_once(request).await {
            Ok(resp) => {
                let (value, status) = match &resp {
                    CallToolResponse::Complete(r) => (
                        serde_json::to_value(r).unwrap_or(Value::Null),
                        if r.is_error == Some(true) {
                            CallStatus::ToolError
                        } else {
                            CallStatus::Ok
                        },
                    ),
                    CallToolResponse::InputRequired(r) => (
                        serde_json::to_value(r).unwrap_or(Value::Null),
                        CallStatus::InputRequired,
                    ),
                    CallToolResponse::Task(r) => (
                        serde_json::to_value(r).unwrap_or(Value::Null),
                        CallStatus::Ok,
                    ),
                    _ => (Value::Null, CallStatus::Ok),
                };
                self.after(&agent, &tool, &ticket, &value, status, started)
                    .await;
                Ok(resp)
            }
            Err(e) => {
                let err = self.upstream_err(e).await;
                let value = serde_json::to_value(&err).unwrap_or(Value::Null);
                self.after(
                    &agent,
                    &tool,
                    &ticket,
                    &value,
                    CallStatus::UpstreamError,
                    started,
                )
                .await;
                Err(err)
            }
        }
    }

    async fn list_resources(
        &self,
        request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListResourcesResult, McpError> {
        let c = self.upstream.client().await?;
        match c.peer().list_resources(request).await {
            Ok(r) => Ok(r),
            Err(e) => Err(self.upstream_err(e).await),
        }
    }

    async fn list_resource_templates(
        &self,
        request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListResourceTemplatesResult, McpError> {
        let c = self.upstream.client().await?;
        match c.peer().list_resource_templates(request).await {
            Ok(r) => Ok(r),
            Err(e) => Err(self.upstream_err(e).await),
        }
    }

    async fn read_resource(
        &self,
        request: ReadResourceRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<ReadResourceResponse, McpError> {
        let c = self.upstream.client().await?;
        match c.peer().read_resource_once(request).await {
            Ok(r) => Ok(r),
            Err(e) => Err(self.upstream_err(e).await),
        }
    }

    async fn list_prompts(
        &self,
        request: Option<PaginatedRequestParams>,
        _context: RequestContext<RoleServer>,
    ) -> Result<ListPromptsResult, McpError> {
        let c = self.upstream.client().await?;
        match c.peer().list_prompts(request).await {
            Ok(r) => Ok(r),
            Err(e) => Err(self.upstream_err(e).await),
        }
    }

    async fn get_prompt(
        &self,
        request: GetPromptRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<GetPromptResponse, McpError> {
        let c = self.upstream.client().await?;
        match c.peer().get_prompt_once(request).await {
            Ok(r) => Ok(r),
            Err(e) => Err(self.upstream_err(e).await),
        }
    }

    async fn complete(
        &self,
        request: CompleteRequestParams,
        _context: RequestContext<RoleServer>,
    ) -> Result<CompleteResult, McpError> {
        let c = self.upstream.client().await?;
        match c.peer().complete(request).await {
            Ok(r) => Ok(r),
            Err(e) => Err(self.upstream_err(e).await),
        }
    }
}
