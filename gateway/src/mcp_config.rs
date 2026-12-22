// SPDX-License-Identifier: Apache-2.0

//! Configuration snippets that route an MCP client through the gateway
//! (`undenia-gateway mcp-config`).
//!
//! Two ways through the gateway:
//!
//! - **stdio**: the client starts `undenia-gateway mcp-stdio --server <name>
//!   -- <real server command>` instead of the server; the wrapper asks the
//!   gateway daemon to check and record every tool call;
//! - **Streamable HTTP**: the client connects to `<gateway>/mcp/<name>` (a
//!   server declared in the gateway's `mcp.servers`) and sends its gateway
//!   token as `Authorization: Bearer`.
//!
//! Each client keeps its own configuration format. The formats below were
//! checked against each client's documentation and, where published, its
//! JSON schema; `design/0003-mcp-client-setups.md` records the sources and
//! versions. Snippets never contain a token: they reference an environment
//! variable with the client's own interpolation syntax, a token file, or, for
//! clients without interpolation, a placeholder to replace.

use std::fmt::Write as _;

/// Default name of the environment variable holding the gateway token (the
/// one `mcp-stdio` reads).
pub const DEFAULT_TOKEN_ENV: &str = "UNDENIA_GATEWAY_TOKEN";
/// Placeholder written where a client cannot read an environment variable.
pub const TOKEN_PLACEHOLDER: &str = "<gateway token>";
/// Identifier of the VS Code input that prompts for the token.
pub const VSCODE_INPUT_ID: &str = "undenia-gateway-token";

/// Supported MCP clients.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Client {
    /// Claude Code (`.mcp.json`).
    ClaudeCode,
    /// Claude Desktop (`claude_desktop_config.json`).
    ClaudeDesktop,
    /// OpenAI Codex CLI (`config.toml`).
    Codex,
    /// Gemini CLI (`settings.json`).
    Gemini,
    /// Cursor (`mcp.json`).
    Cursor,
    /// VS Code, Copilot agent mode, editor format (`.vscode/mcp.json`).
    Vscode,
    /// GitHub Copilot portable format (`.mcp.json`, `~/.copilot/mcp-config.json`),
    /// read by VS Code's Copilot harness and the Copilot CLI.
    Copilot,
    /// Cline (`cline_mcp_settings.json`).
    Cline,
    /// Continue (`.continue/mcpServers/*.yaml`).
    Continue,
    /// Goose (`~/.config/goose/config.yaml`).
    Goose,
    /// OpenCode (`opencode.json`).
    Opencode,
    /// Zed (`settings.json`, `context_servers`).
    Zed,
    /// Windsurf (`mcp_config.json`).
    Windsurf,
}

impl Client {
    /// Every client, in documentation order.
    pub const ALL: [Client; 13] = [
        Client::ClaudeCode,
        Client::ClaudeDesktop,
        Client::Codex,
        Client::Gemini,
        Client::Cursor,
        Client::Vscode,
        Client::Copilot,
        Client::Cline,
        Client::Continue,
        Client::Goose,
        Client::Opencode,
        Client::Zed,
        Client::Windsurf,
    ];

    /// Command-line identifier.
    pub fn id(self) -> &'static str {
        match self {
            Client::ClaudeCode => "claude-code",
            Client::ClaudeDesktop => "claude-desktop",
            Client::Codex => "codex",
            Client::Gemini => "gemini",
            Client::Cursor => "cursor",
            Client::Vscode => "vscode",
            Client::Copilot => "copilot",
            Client::Cline => "cline",
            Client::Continue => "continue",
            Client::Goose => "goose",
            Client::Opencode => "opencode",
            Client::Zed => "zed",
            Client::Windsurf => "windsurf",
        }
    }

    /// Parses a command-line identifier (a few aliases accepted).
    pub fn from_id(s: &str) -> Option<Self> {
        let s = s.to_ascii_lowercase();
        let alias = match s.as_str() {
            "claude" => "claude-code",
            "codex-cli" => "codex",
            "gemini-cli" => "gemini",
            "vs-code" | "code" => "vscode",
            "copilot-cli" => "copilot",
            "open-code" => "opencode",
            other => other,
        };
        Self::ALL.into_iter().find(|c| c.id() == alias)
    }

    /// Product name.
    pub fn name(self) -> &'static str {
        match self {
            Client::ClaudeCode => "Claude Code",
            Client::ClaudeDesktop => "Claude Desktop",
            Client::Codex => "Codex CLI",
            Client::Gemini => "Gemini CLI",
            Client::Cursor => "Cursor",
            Client::Vscode => "VS Code (Copilot agent mode)",
            Client::Copilot => "GitHub Copilot (portable mcpServers format)",
            Client::Cline => "Cline",
            Client::Continue => "Continue",
            Client::Goose => "Goose",
            Client::Opencode => "OpenCode",
            Client::Zed => "Zed",
            Client::Windsurf => "Windsurf",
        }
    }

    /// Where the snippet goes.
    pub fn location(self) -> &'static str {
        match self {
            Client::ClaudeCode => {
                ".mcp.json at the project root (project scope); for user or local scope, \
                 pass each server object to `claude mcp add-json <name> '<json>' --scope user`"
            }
            Client::ClaudeDesktop => {
                "claude_desktop_config.json (macOS: ~/Library/Application Support/Claude/, \
                 Windows: %APPDATA%\\Claude\\), merged under \"mcpServers\""
            }
            Client::Codex => "~/.codex/config.toml (or .codex/config.toml in a trusted project)",
            Client::Gemini => {
                "~/.gemini/settings.json (user) or .gemini/settings.json (project), merged with \
                 the existing settings"
            }
            Client::Cursor => "~/.cursor/mcp.json (global) or .cursor/mcp.json (project)",
            Client::Vscode => {
                ".vscode/mcp.json (workspace) or the user profile's mcp.json \
                 (command \"MCP: Open User Configuration\")"
            }
            Client::Copilot => ".mcp.json at the workspace root, or ~/.copilot/mcp-config.json",
            Client::Cline => {
                "cline_mcp_settings.json (Cline panel → MCP Servers → Configure → Configure MCP \
                 Servers; Cline CLI: ~/.cline/data/settings/cline_mcp_settings.json)"
            }
            Client::Continue => ".continue/mcpServers/undenia-gateway.yaml in the workspace",
            Client::Goose => "~/.config/goose/config.yaml, merged under \"extensions\"",
            Client::Opencode => {
                "opencode.json at the project root, or ~/.config/opencode/opencode.json"
            }
            Client::Zed => {
                "Zed settings.json (command \"zed: open settings file\"), merged under \
                 \"context_servers\""
            }
            Client::Windsurf => {
                "~/.codeium/windsurf/mcp_config.json (Windsurf editor) or \
                 ~/.config/devin/mcp_config.json (Cascade's \"Open MCP config file\")"
            }
        }
    }

    /// Official documentation of the client's MCP configuration.
    pub fn docs_url(self) -> &'static str {
        match self {
            Client::ClaudeCode => "https://code.claude.com/docs/en/mcp",
            Client::ClaudeDesktop => {
                "https://modelcontextprotocol.io/docs/develop/connect-local-servers"
            }
            Client::Codex => "https://developers.openai.com/codex/mcp",
            Client::Gemini => "https://geminicli.com/docs/tools/mcp-server/",
            Client::Cursor => "https://cursor.com/docs/context/mcp",
            Client::Vscode | Client::Copilot => {
                "https://code.visualstudio.com/docs/copilot/reference/mcp-configuration"
            }
            Client::Cline => "https://docs.cline.bot/mcp/configuring-mcp-servers",
            Client::Continue => "https://docs.continue.dev/customize/deep-dives/mcp",
            Client::Goose => "https://block.github.io/goose/docs/getting-started/using-extensions",
            Client::Opencode => "https://opencode.ai/docs/mcp-servers/",
            Client::Zed => "https://zed.dev/docs/ai/mcp",
            Client::Windsurf => "https://docs.windsurf.com/windsurf/cascade/mcp",
        }
    }

    /// Format of the snippet for this client.
    pub fn format(self) -> Format {
        match self {
            Client::Codex => Format::Toml,
            Client::Continue | Client::Goose => Format::Yaml,
            _ => Format::Json,
        }
    }

    /// How the client reads an environment variable in its configuration.
    fn env_ref(self) -> EnvRef {
        match self {
            Client::ClaudeCode | Client::Copilot => EnvRef::Brace,
            Client::Gemini | Client::Goose => EnvRef::Dollar,
            Client::Cursor | Client::Windsurf => EnvRef::EnvColon,
            Client::Opencode => EnvRef::OpenCode,
            Client::Continue => EnvRef::ContinueSecret,
            Client::Vscode => EnvRef::VscodeInput,
            Client::Codex => EnvRef::NamedOnly,
            Client::ClaudeDesktop | Client::Cline | Client::Zed => EnvRef::Placeholder,
        }
    }

    /// Whether the client runs a headers helper at each connection, so that a
    /// token file works for Streamable HTTP servers.
    pub fn has_headers_helper(self) -> bool {
        matches!(self, Client::ClaudeCode | Client::Codex)
    }
}

/// Snippet format.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Format {
    /// JSON.
    Json,
    /// TOML.
    Toml,
    /// YAML.
    Yaml,
    /// Plain-text instructions (settings made in a user interface).
    Text,
}

impl Format {
    /// File extension.
    pub fn extension(self) -> &'static str {
        match self {
            Format::Json => "json",
            Format::Toml => "toml",
            Format::Yaml => "yaml",
            Format::Text => "txt",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum EnvRef {
    /// `$NAME`.
    Dollar,
    /// `${NAME}`.
    Brace,
    /// `${env:NAME}`.
    EnvColon,
    /// `{env:NAME}`.
    OpenCode,
    /// `${{ secrets.NAME }}`.
    ContinueSecret,
    /// `${input:undenia-gateway-token}` (prompted once, kept in VS Code's
    /// secret storage).
    VscodeInput,
    /// Only a variable name in a dedicated field (Codex `env_vars`,
    /// `bearer_token_env_var`).
    NamedOnly,
    /// No interpolation: a placeholder to replace.
    Placeholder,
}

impl EnvRef {
    fn value(self, var: &str) -> String {
        match self {
            EnvRef::Dollar => format!("${var}"),
            EnvRef::Brace => format!("${{{var}}}"),
            EnvRef::EnvColon => format!("${{env:{var}}}"),
            EnvRef::OpenCode => format!("{{env:{var}}}"),
            EnvRef::ContinueSecret => format!("${{{{ secrets.{var} }}}}"),
            EnvRef::VscodeInput => format!("${{input:{VSCODE_INPUT_ID}}}"),
            EnvRef::NamedOnly | EnvRef::Placeholder => TOKEN_PLACEHOLDER.to_owned(),
        }
    }
}

/// How the client reaches one MCP server.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Transport {
    /// A local stdio server, wrapped by `undenia-gateway mcp-stdio`: the real
    /// server's command and arguments.
    Stdio(Vec<String>),
    /// A server declared in the gateway's `mcp.servers`, at `<gateway>/mcp/<name>`.
    Http,
}

/// One server in a snippet.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ServerSpec {
    /// Server name (events, policies, URL path).
    pub name: String,
    /// How the client reaches it.
    pub transport: Transport,
}

/// Settings shared by all servers of a snippet.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Options {
    /// Gateway base URL, for example `http://127.0.0.1:8787`.
    pub gateway: String,
    /// Environment variable holding the gateway token.
    pub token_env: String,
    /// Token file, read again at each use (rotation without restart).
    pub token_file: Option<String>,
    /// Command that runs `undenia-gateway` on the client's machine.
    pub bin: String,
}

impl Default for Options {
    fn default() -> Self {
        Self {
            gateway: "http://127.0.0.1:8787".into(),
            token_env: DEFAULT_TOKEN_ENV.into(),
            token_file: None,
            bin: "undenia-gateway".into(),
        }
    }
}

/// A rendered snippet.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Snippet {
    /// Format of `body`.
    pub format: Format,
    /// The configuration to add (ends with a newline).
    pub body: String,
    /// Where it goes.
    pub location: String,
    /// Remarks for the user (printed apart from the snippet).
    pub notes: Vec<String>,
}

/// Why a snippet cannot be produced.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum SnippetError {
    /// Unusable input.
    #[error("{0}")]
    Invalid(String),
    /// The client cannot reach this kind of server through the gateway.
    #[error("{0}")]
    Unsupported(String),
}

/// Renders the configuration of `servers` for `client`.
pub fn render(
    client: Client,
    opts: &Options,
    servers: &[ServerSpec],
) -> Result<Snippet, SnippetError> {
    validate(client, opts, servers)?;
    let mut notes = Vec::new();
    let has_http = servers.iter().any(|s| s.transport == Transport::Http);
    let has_stdio = servers.iter().any(|s| s.transport != Transport::Http);

    if client == Client::ClaudeDesktop && has_http {
        if has_stdio {
            return Err(SnippetError::Unsupported(
                "Claude Desktop: render stdio and Streamable HTTP servers separately".into(),
            ));
        }
        return Ok(Snippet {
            format: Format::Text,
            body: claude_desktop_connector(opts, servers),
            location: "Claude Desktop: Settings → Connectors → Add custom connector".into(),
            notes: vec![
                "Claude Desktop reads only local (stdio) servers from claude_desktop_config.json; \
                 remote servers are custom connectors that Anthropic's cloud reaches over HTTPS \
                 on port 443, so the gateway must be published over HTTPS."
                    .into(),
            ],
        });
    }

    let env_ref = client.env_ref();
    let needs_token_value = opts.token_file.is_none() || has_http;
    if needs_token_value && env_ref == EnvRef::Placeholder {
        notes.push(format!(
            "{} does not expand environment variables in its configuration: replace \
             \"{TOKEN_PLACEHOLDER}\" with the token, keep the file private (chmod 600), or use \
             `--token-file` with stdio servers.",
            client.name()
        ));
    }
    if client == Client::Gemini {
        notes.push(format!(
            "Gemini CLI hides environment variables whose name contains TOKEN, KEY or SECRET \
             from MCP servers and header expansion; the snippet allows {} in \
             security.environmentVariableRedaction.allowed.",
            opts.token_env
        ));
        if servers.iter().any(|s| s.name.contains('_')) {
            notes.push("Gemini CLI advises against '_' in MCP server names.".into());
        }
    }
    if has_http && opts.token_file.is_some() {
        notes.push(format!(
            "{} runs `{} mcp-headers` at each connection: the token file is read again, \
             so a rotated token is used without restarting the client.",
            client.name(),
            opts.bin
        ));
    } else if has_http {
        notes.push(format!(
            "{} reads the token when it connects: after a token rotation, restart the client \
             (or reconnect the server).",
            client.name()
        ));
    }
    if has_http && opts.gateway.starts_with("http://") {
        notes.push(
            "Plain http is only for a gateway on this machine (loopback); use https otherwise."
                .into(),
        );
    }

    let ctx = Ctx {
        client,
        opts,
        env_ref,
    };
    let body = match client {
        Client::Codex => codex_toml(&ctx, servers),
        Client::Continue => yaml(&continue_doc(&ctx, servers)),
        Client::Goose => yaml(&goose_doc(&ctx, servers)),
        _ => json(&json_doc(&ctx, servers)),
    };
    Ok(Snippet {
        format: client.format(),
        body,
        location: client.location().to_owned(),
        notes,
    })
}

fn validate(client: Client, opts: &Options, servers: &[ServerSpec]) -> Result<(), SnippetError> {
    if servers.is_empty() {
        return Err(SnippetError::Invalid("no server".into()));
    }
    let mut seen = std::collections::HashSet::new();
    for s in servers {
        if !crate::config::is_valid_name(&s.name) {
            return Err(SnippetError::Invalid(format!(
                "invalid server name {:?}: 1-64 characters of a-z, 0-9, '_', '-', '.'",
                s.name
            )));
        }
        if client == Client::ClaudeCode && s.name.contains('.') {
            return Err(SnippetError::Invalid(
                "Claude Code server names may only contain letters, digits, '-' and '_'".into(),
            ));
        }
        if !seen.insert(s.name.as_str()) {
            return Err(SnippetError::Invalid(format!(
                "server {:?} given twice",
                s.name
            )));
        }
        if let Transport::Stdio(cmd) = &s.transport {
            if cmd.is_empty() || cmd[0].is_empty() {
                return Err(SnippetError::Invalid(format!(
                    "server {:?}: missing command",
                    s.name
                )));
            }
        }
        if s.transport == Transport::Http
            && opts.token_file.is_some()
            && !client.has_headers_helper()
        {
            return Err(SnippetError::Unsupported(format!(
                "{} has no headers helper: --token-file works with its stdio servers only; for \
                 Streamable HTTP servers, give the client the token through {}",
                client.name(),
                opts.token_env
            )));
        }
    }
    crate::config::validate_url(&opts.gateway, "--gateway")
        .map_err(|e| SnippetError::Invalid(e.to_string()))?;
    if !crate::secret::SecretRef::env(opts.token_env.clone())
        .validate("--token-env")
        .is_ok()
    {
        return Err(SnippetError::Invalid(
            "--token-env must be an environment variable name".into(),
        ));
    }
    if opts.bin.is_empty() {
        return Err(SnippetError::Invalid("--bin must not be empty".into()));
    }
    if let Some(f) = &opts.token_file {
        if f.is_empty() || f.contains(['"', '\'', '\n', '\r']) {
            return Err(SnippetError::Invalid(
                "--token-file must be a plain path".into(),
            ));
        }
    }
    Ok(())
}

struct Ctx<'a> {
    client: Client,
    opts: &'a Options,
    env_ref: EnvRef,
}

impl Ctx<'_> {
    fn url(&self, name: &str) -> String {
        format!("{}/mcp/{name}", self.opts.gateway.trim_end_matches('/'))
    }

    /// Arguments of `undenia-gateway` for a wrapped stdio server.
    fn wrapper_args(&self, name: &str, cmd: &[String]) -> Vec<String> {
        let mut a: Vec<String> = vec![
            "mcp-stdio".into(),
            "--server".into(),
            name.into(),
            "--gateway".into(),
            self.opts.gateway.trim_end_matches('/').into(),
        ];
        if let Some(f) = &self.opts.token_file {
            a.push("--token-file".into());
            a.push(f.clone());
        } else if self.opts.token_env != DEFAULT_TOKEN_ENV {
            a.push("--token-env".into());
            a.push(self.opts.token_env.clone());
        }
        a.push("--".into());
        a.extend(cmd.iter().cloned());
        a
    }

    /// Environment of a wrapped stdio server, when the token comes from an
    /// environment variable.
    fn token_env_map(&self) -> Option<Node> {
        if self.opts.token_file.is_some() {
            return None;
        }
        Some(Node::obj([(
            self.opts.token_env.as_str(),
            Node::str(self.env_ref.value(&self.opts.token_env)),
        )]))
    }

    fn bearer(&self) -> String {
        format!("Bearer {}", self.env_ref.value(&self.opts.token_env))
    }

    fn headers_helper(&self) -> Option<String> {
        self.opts.token_file.as_ref().map(|f| {
            format!(
                "{} mcp-headers --token-file {}",
                self.opts.bin,
                shell_quote(f)
            )
        })
    }
}

/// Quotes a path for a POSIX shell command line when needed.
fn shell_quote(s: &str) -> String {
    if !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"/._-~+:,=@".contains(&b))
    {
        s.to_owned()
    } else {
        format!("'{}'", s.replace('\'', r"'\''"))
    }
}

fn claude_desktop_connector(opts: &Options, servers: &[ServerSpec]) -> String {
    let mut out = String::new();
    for s in servers {
        let _ = writeln!(
            out,
            "Custom connector \"{name}\"\n\
             1. Settings → Connectors → Add custom connector.\n\
             2. Name: {name}\n\
             3. Remote MCP server URL: {url}\n\
             4. Authentication: API key, sent as \"Authorization: Bearer\"; key: the gateway token.\n",
            name = s.name,
            url = format_args!("{}/mcp/{}", opts.gateway.trim_end_matches('/'), s.name),
        );
    }
    out
}

/// Arguments of `undenia-gateway mcp-config`.
#[derive(Clone, Debug, Default)]
pub struct CliArgs {
    /// Client identifier.
    pub client: String,
    /// Server name.
    pub server: String,
    /// Gateway configuration: gives the gateway address and checks that a
    /// Streamable HTTP server is declared.
    pub config: Option<std::path::PathBuf>,
    /// Gateway URL (overrides the configuration's `listen`).
    pub gateway: Option<String>,
    /// Environment variable holding the token.
    pub token_env: String,
    /// Token file.
    pub token_file: Option<String>,
    /// Command that runs `undenia-gateway` on the client machine.
    pub bin: String,
    /// Real server command (stdio); empty for a Streamable HTTP server.
    pub command: Vec<String>,
}

/// Runs `undenia-gateway mcp-config`: returns the snippet to print.
pub fn run_cli(args: &CliArgs) -> Result<Snippet, String> {
    let client = Client::from_id(&args.client).ok_or_else(|| {
        let ids: Vec<&str> = Client::ALL.iter().map(|c| c.id()).collect();
        format!(
            "unknown client {:?}; one of: {}",
            args.client,
            ids.join(", ")
        )
    })?;
    let transport = if args.command.is_empty() {
        Transport::Http
    } else {
        Transport::Stdio(args.command.clone())
    };
    let mut notes = Vec::new();
    let mut gateway = args.gateway.clone();
    if let Some(path) = &args.config {
        let cfg = crate::config::Config::load(path).map_err(|e| e.to_string())?;
        if gateway.is_none() {
            let addr = cfg.listen;
            let host = if addr.ip().is_unspecified() {
                notes.push(format!(
                    "The gateway listens on {addr}; the snippet uses 127.0.0.1: pass --gateway \
                     with the address clients reach."
                ));
                "127.0.0.1".to_owned()
            } else if addr.is_ipv6() {
                format!("[{}]", addr.ip())
            } else {
                addr.ip().to_string()
            };
            gateway = Some(format!("http://{host}:{}", addr.port()));
        }
        if transport == Transport::Http {
            if !cfg.mcp.servers.iter().any(|s| s.name == args.server) {
                let names: Vec<&str> = cfg.mcp.servers.iter().map(|s| s.name.as_str()).collect();
                return Err(format!(
                    "no MCP server {:?} in mcp.servers of {} (declared: {}); for a local stdio \
                     server, give its command after --",
                    args.server,
                    path.display(),
                    if names.is_empty() {
                        "none".to_owned()
                    } else {
                        names.join(", ")
                    }
                ));
            }
            let allowed = if cfg.mcp.allowed_hosts.is_empty() {
                vec!["localhost".to_owned(), "127.0.0.1".to_owned()]
            } else {
                cfg.mcp.allowed_hosts.clone()
            };
            if let Some(gw) = &gateway {
                if let Some(host) = gw
                    .parse::<http::Uri>()
                    .ok()
                    .and_then(|u| u.host().map(str::to_owned))
                {
                    if !allowed.iter().any(|h| h.eq_ignore_ascii_case(&host)) {
                        notes.push(format!(
                            "{host} is not in mcp.allowed_hosts: the gateway will refuse MCP \
                             requests for this host until it is added."
                        ));
                    }
                }
            }
        }
    }
    let opts = Options {
        gateway: gateway.unwrap_or_else(|| Options::default().gateway),
        token_env: args.token_env.clone(),
        token_file: args.token_file.clone(),
        bin: args.bin.clone(),
    };
    let mut snippet = render(
        client,
        &opts,
        &[ServerSpec {
            name: args.server.clone(),
            transport,
        }],
    )
    .map_err(|e| e.to_string())?;
    snippet.notes.extend(notes);
    snippet
        .notes
        .push(format!("Format reference: {}", client.docs_url()));
    Ok(snippet)
}

// ---------------------------------------------------------------------------
// Per-client documents.

fn json_doc(ctx: &Ctx<'_>, servers: &[ServerSpec]) -> Node {
    let entries: Vec<(String, Node)> = servers
        .iter()
        .map(|s| (s.name.clone(), json_server(ctx, s)))
        .collect();
    let servers_node = Node::Obj(entries);
    let vscode_input = ctx.client == Client::Vscode
        && (ctx.opts.token_file.is_none()
            || servers.iter().any(|s| s.transport == Transport::Http));
    match ctx.client {
        Client::Vscode => {
            let mut root = Vec::new();
            if vscode_input {
                root.push((
                    "inputs".to_owned(),
                    Node::Arr(vec![Node::obj([
                        ("type", Node::str("promptString")),
                        ("id", Node::str(VSCODE_INPUT_ID)),
                        ("description", Node::str("Undenia gateway token")),
                        ("password", Node::Bool(true)),
                    ])]),
                ));
            }
            root.push(("servers".to_owned(), servers_node));
            Node::Obj(root)
        }
        Client::Opencode => Node::Obj(vec![
            (
                "$schema".into(),
                Node::str("https://opencode.ai/config.json"),
            ),
            ("mcp".into(), servers_node),
        ]),
        Client::Zed => Node::Obj(vec![("context_servers".into(), servers_node)]),
        Client::Gemini => {
            let mut root = vec![("mcpServers".to_owned(), servers_node)];
            if ctx.opts.token_file.is_none()
                || servers.iter().any(|s| s.transport == Transport::Http)
            {
                root.push((
                    "security".into(),
                    Node::obj([(
                        "environmentVariableRedaction",
                        Node::obj([(
                            "allowed",
                            Node::Arr(vec![Node::str(ctx.opts.token_env.clone())]),
                        )]),
                    )]),
                ));
            }
            Node::Obj(root)
        }
        _ => Node::Obj(vec![("mcpServers".into(), servers_node)]),
    }
}

fn json_server(ctx: &Ctx<'_>, s: &ServerSpec) -> Node {
    let mut o: Vec<(String, Node)> = Vec::new();
    let mut put = |k: &str, v: Node| o.push((k.to_owned(), v));
    match &s.transport {
        Transport::Stdio(cmd) => {
            let args = ctx.wrapper_args(&s.name, cmd);
            match ctx.client {
                Client::Opencode => {
                    put("type", Node::str("local"));
                    let mut full = vec![ctx.opts.bin.clone()];
                    full.extend(args);
                    put("command", Node::strs(full));
                    if let Some(env) = ctx.token_env_map() {
                        put("environment", env);
                    }
                    put("enabled", Node::Bool(true));
                }
                _ => {
                    if matches!(
                        ctx.client,
                        Client::ClaudeCode | Client::Cursor | Client::Vscode
                    ) {
                        put("type", Node::str("stdio"));
                    }
                    put("command", Node::str(ctx.opts.bin.clone()));
                    put("args", Node::strs(args));
                    if let Some(env) = ctx.token_env_map() {
                        put("env", env);
                    }
                    if ctx.client == Client::Cline {
                        put("disabled", Node::Bool(false));
                    }
                }
            }
        }
        Transport::Http => {
            let url = ctx.url(&s.name);
            let headers = Node::obj([("Authorization", Node::str(ctx.bearer()))]);
            match ctx.client {
                Client::ClaudeCode => {
                    put("type", Node::str("http"));
                    put("url", Node::str(url));
                    match ctx.headers_helper() {
                        Some(h) => put("headersHelper", Node::str(h)),
                        None => put("headers", headers),
                    }
                }
                Client::Gemini => {
                    put("httpUrl", Node::str(url));
                    put("headers", headers);
                }
                Client::Vscode | Client::Copilot => {
                    put("type", Node::str("http"));
                    put("url", Node::str(url));
                    put("headers", headers);
                }
                Client::Cline => {
                    put("type", Node::str("streamableHttp"));
                    put("url", Node::str(url));
                    put("headers", headers);
                    put("disabled", Node::Bool(false));
                }
                Client::Opencode => {
                    put("type", Node::str("remote"));
                    put("url", Node::str(url));
                    put("headers", headers);
                    put("oauth", Node::Bool(false));
                    put("enabled", Node::Bool(true));
                }
                Client::Windsurf => {
                    put("serverUrl", Node::str(url));
                    put("headers", headers);
                }
                // Cursor, Zed.
                _ => {
                    put("url", Node::str(url));
                    put("headers", headers);
                }
            }
        }
    }
    Node::Obj(o)
}

fn continue_doc(ctx: &Ctx<'_>, servers: &[ServerSpec]) -> Node {
    let list = servers
        .iter()
        .map(|s| {
            let mut o: Vec<(String, Node)> = vec![("name".into(), Node::str(s.name.clone()))];
            match &s.transport {
                Transport::Stdio(cmd) => {
                    o.push(("type".into(), Node::str("stdio")));
                    o.push(("command".into(), Node::str(ctx.opts.bin.clone())));
                    o.push(("args".into(), Node::strs(ctx.wrapper_args(&s.name, cmd))));
                    if let Some(env) = ctx.token_env_map() {
                        o.push(("env".into(), env));
                    }
                }
                Transport::Http => {
                    o.push(("type".into(), Node::str("streamable-http")));
                    o.push(("url".into(), Node::str(ctx.url(&s.name))));
                    o.push((
                        "requestOptions".into(),
                        Node::obj([(
                            "headers",
                            Node::obj([("Authorization", Node::str(ctx.bearer()))]),
                        )]),
                    ));
                }
            }
            Node::Obj(o)
        })
        .collect();
    Node::Obj(vec![
        ("name".into(), Node::str("Undenia gateway")),
        ("version".into(), Node::str("0.0.1")),
        ("schema".into(), Node::str("v1")),
        ("mcpServers".into(), Node::Arr(list)),
    ])
}

fn goose_doc(ctx: &Ctx<'_>, servers: &[ServerSpec]) -> Node {
    let token_keys = || Node::strs(vec![ctx.opts.token_env.clone()]);
    let entries = servers
        .iter()
        .map(|s| {
            let mut o: Vec<(String, Node)> = vec![
                ("enabled".into(), Node::Bool(true)),
                ("name".into(), Node::str(s.name.clone())),
                (
                    "description".into(),
                    Node::str(format!("{} through undenia-gateway", s.name)),
                ),
            ];
            match &s.transport {
                Transport::Stdio(cmd) => {
                    o.push(("type".into(), Node::str("stdio")));
                    o.push(("cmd".into(), Node::str(ctx.opts.bin.clone())));
                    o.push(("args".into(), Node::strs(ctx.wrapper_args(&s.name, cmd))));
                    if ctx.opts.token_file.is_none() {
                        o.push(("env_keys".into(), token_keys()));
                    }
                }
                Transport::Http => {
                    o.push(("type".into(), Node::str("streamable_http")));
                    o.push(("uri".into(), Node::str(ctx.url(&s.name))));
                    o.push(("env_keys".into(), token_keys()));
                    o.push((
                        "headers".into(),
                        Node::obj([("Authorization", Node::str(ctx.bearer()))]),
                    ));
                }
            }
            o.push(("timeout".into(), Node::Int(300)));
            (s.name.clone(), Node::Obj(o))
        })
        .collect();
    Node::Obj(vec![("extensions".into(), Node::Obj(entries))])
}

fn codex_toml(ctx: &Ctx<'_>, servers: &[ServerSpec]) -> String {
    let mut out = String::new();
    for (i, s) in servers.iter().enumerate() {
        if i > 0 {
            out.push('\n');
        }
        let _ = writeln!(out, "[mcp_servers.{}]", toml_key(&s.name));
        match &s.transport {
            Transport::Stdio(cmd) => {
                let _ = writeln!(out, "command = {}", toml_str(&ctx.opts.bin));
                let args: Vec<String> = ctx
                    .wrapper_args(&s.name, cmd)
                    .iter()
                    .map(|a| toml_str(a))
                    .collect();
                let inline = format!("[{}]", args.join(", "));
                if inline.len() <= INLINE_WIDTH {
                    let _ = writeln!(out, "args = {inline}");
                } else {
                    let _ = writeln!(out, "args = [\n  {},\n]", args.join(",\n  "));
                }
                if ctx.opts.token_file.is_none() {
                    // Codex passes only a few variables to stdio servers.
                    let _ = writeln!(out, "env_vars = [{}]", toml_str(&ctx.opts.token_env));
                }
            }
            Transport::Http => {
                let _ = writeln!(out, "url = {}", toml_str(&ctx.url(&s.name)));
                match ctx.headers_helper() {
                    Some(h) => {
                        let _ = writeln!(out, "http_headers_helper = {}", toml_str(&h));
                    }
                    None => {
                        let _ = writeln!(
                            out,
                            "bearer_token_env_var = {}",
                            toml_str(&ctx.opts.token_env)
                        );
                    }
                }
            }
        }
    }
    out
}

fn toml_key(k: &str) -> String {
    if !k.is_empty()
        && k.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        k.to_owned()
    } else {
        toml_str(k)
    }
}

/// A TOML basic string (JSON escapes are valid TOML escapes).
fn toml_str(s: &str) -> String {
    json_str(s)
}

// ---------------------------------------------------------------------------
// A minimal ordered document model and its JSON and YAML writers (the
// workspace's `serde_json` sorts object keys; client files read better in a
// fixed, natural order).

#[derive(Clone, Debug, PartialEq)]
enum Node {
    Str(String),
    Bool(bool),
    Int(i64),
    Arr(Vec<Node>),
    Obj(Vec<(String, Node)>),
}

impl Node {
    fn str(s: impl Into<String>) -> Self {
        Node::Str(s.into())
    }

    fn strs(v: Vec<String>) -> Self {
        Node::Arr(v.into_iter().map(Node::Str).collect())
    }

    fn obj<const N: usize>(entries: [(&str, Node); N]) -> Self {
        Node::Obj(
            entries
                .into_iter()
                .map(|(k, v)| (k.to_owned(), v))
                .collect(),
        )
    }

    fn is_scalar(&self) -> bool {
        matches!(self, Node::Str(_) | Node::Bool(_) | Node::Int(_))
    }
}

fn json_str(s: &str) -> String {
    serde_json::Value::String(s.to_owned()).to_string()
}

fn scalar(n: &Node) -> String {
    match n {
        Node::Str(s) => json_str(s),
        Node::Bool(b) => b.to_string(),
        Node::Int(i) => i.to_string(),
        Node::Arr(_) | Node::Obj(_) => String::new(),
    }
}

/// Longest inline list; longer ones get one item per line.
const INLINE_WIDTH: usize = 72;

fn inline_list(items: &[Node]) -> String {
    let parts: Vec<String> = items.iter().map(scalar).collect();
    format!("[{}]", parts.join(", "))
}

fn inline_fits(items: &[Node]) -> bool {
    items.is_empty() || inline_list(items).len() <= INLINE_WIDTH
}

fn json(n: &Node) -> String {
    let mut out = String::new();
    write_json(&mut out, n, 0);
    out.push('\n');
    out
}

fn write_json(out: &mut String, n: &Node, depth: usize) {
    let pad = "  ".repeat(depth + 1);
    let end = "  ".repeat(depth);
    match n {
        Node::Arr(items) if items.is_empty() => out.push_str("[]"),
        Node::Arr(items) if items.iter().all(Node::is_scalar) && inline_fits(items) => {
            out.push_str(&inline_list(items));
        }
        Node::Arr(items) => {
            out.push_str("[\n");
            for (i, it) in items.iter().enumerate() {
                out.push_str(&pad);
                write_json(out, it, depth + 1);
                out.push_str(if i + 1 < items.len() { ",\n" } else { "\n" });
            }
            out.push_str(&end);
            out.push(']');
        }
        Node::Obj(entries) if entries.is_empty() => out.push_str("{}"),
        Node::Obj(entries) => {
            out.push_str("{\n");
            for (i, (k, v)) in entries.iter().enumerate() {
                out.push_str(&pad);
                out.push_str(&json_str(k));
                out.push_str(": ");
                write_json(out, v, depth + 1);
                out.push_str(if i + 1 < entries.len() { ",\n" } else { "\n" });
            }
            out.push_str(&end);
            out.push('}');
        }
        other => out.push_str(&scalar(other)),
    }
}

fn yaml_key(k: &str) -> String {
    if !k.is_empty()
        && k.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        && !k.as_bytes()[0].is_ascii_digit()
        && !matches!(
            k.to_ascii_lowercase().as_str(),
            "true" | "false" | "yes" | "no" | "on" | "off" | "null" | "y" | "n"
        )
    {
        k.to_owned()
    } else {
        json_str(k)
    }
}

/// YAML block style; every string is double-quoted (JSON escapes are valid
/// in YAML double-quoted scalars), so no value is ever reinterpreted.
fn yaml(n: &Node) -> String {
    let mut out = String::new();
    if let Node::Obj(entries) = n {
        write_yaml_map(&mut out, entries, 0);
    }
    out
}

fn write_yaml_map(out: &mut String, entries: &[(String, Node)], indent: usize) {
    let pad = " ".repeat(indent);
    for (k, v) in entries {
        out.push_str(&pad);
        out.push_str(&yaml_key(k));
        out.push(':');
        write_yaml_value(out, v, indent);
    }
}

fn write_yaml_value(out: &mut String, v: &Node, indent: usize) {
    match v {
        Node::Obj(e) if e.is_empty() => out.push_str(" {}\n"),
        Node::Obj(e) => {
            out.push('\n');
            write_yaml_map(out, e, indent + 2);
        }
        Node::Arr(items) if items.iter().all(Node::is_scalar) && inline_fits(items) => {
            out.push(' ');
            out.push_str(&inline_list(items));
            out.push('\n');
        }
        Node::Arr(items) => {
            out.push('\n');
            let pad = " ".repeat(indent + 2);
            for it in items {
                match it {
                    Node::Obj(e) if !e.is_empty() => {
                        // First entry on the dash line, the others aligned.
                        let mut first = String::new();
                        write_yaml_map(&mut first, e, indent + 4);
                        let trimmed = first.trim_start_matches(' ');
                        out.push_str(&pad);
                        out.push_str("- ");
                        out.push_str(trimmed);
                    }
                    other => {
                        out.push_str(&pad);
                        out.push_str("- ");
                        out.push_str(&scalar(other));
                        out.push('\n');
                    }
                }
            }
        }
        scalar_node => {
            out.push(' ');
            out.push_str(&scalar(scalar_node));
            out.push('\n');
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stdio(name: &str) -> ServerSpec {
        ServerSpec {
            name: name.into(),
            transport: Transport::Stdio(vec!["npx".into(), "-y".into(), "srv".into()]),
        }
    }

    fn http(name: &str) -> ServerSpec {
        ServerSpec {
            name: name.into(),
            transport: Transport::Http,
        }
    }

    #[test]
    fn ids_round_trip_and_aliases() {
        for c in Client::ALL {
            assert_eq!(Client::from_id(c.id()), Some(c));
            assert!(!c.name().is_empty());
            assert!(c.docs_url().starts_with("https://"));
            assert!(!c.location().is_empty());
        }
        assert_eq!(Client::from_id("Claude"), Some(Client::ClaudeCode));
        assert_eq!(Client::from_id("gemini-cli"), Some(Client::Gemini));
        assert_eq!(Client::from_id("code"), Some(Client::Vscode));
        assert_eq!(Client::from_id("codex-cli"), Some(Client::Codex));
        assert_eq!(Client::from_id("copilot-cli"), Some(Client::Copilot));
        assert_eq!(Client::from_id("open-code"), Some(Client::Opencode));
        assert_eq!(Client::from_id("vs-code"), Some(Client::Vscode));
        assert_eq!(Client::from_id("emacs"), None);
    }

    #[test]
    fn rejects_bad_input() {
        let o = Options::default();
        assert!(render(Client::Cursor, &o, &[]).is_err());
        assert!(render(Client::Cursor, &o, &[stdio("Bad Name")]).is_err());
        assert!(render(Client::ClaudeCode, &o, &[stdio("a.b")]).is_err());
        assert!(render(Client::Cursor, &o, &[stdio("a"), http("a")]).is_err());
        let empty = ServerSpec {
            name: "x".into(),
            transport: Transport::Stdio(vec![]),
        };
        assert!(render(Client::Cursor, &o, &[empty]).is_err());
        let bad_gw = Options {
            gateway: "http://gateway.example.com".into(),
            ..Options::default()
        };
        assert!(render(Client::Cursor, &bad_gw, &[http("a")]).is_err());
        let bad_env = Options {
            token_env: "1-bad".into(),
            ..Options::default()
        };
        assert!(render(Client::Cursor, &bad_env, &[http("a")]).is_err());
        let no_bin = Options {
            bin: String::new(),
            ..Options::default()
        };
        assert!(render(Client::Cursor, &no_bin, &[stdio("a")]).is_err());
        let bad_file = Options {
            token_file: Some("a\"b".into()),
            ..Options::default()
        };
        assert!(render(Client::Cursor, &bad_file, &[stdio("a")]).is_err());
        let file = Options {
            token_file: Some("/run/token".into()),
            ..Options::default()
        };
        assert!(matches!(
            render(Client::Cursor, &file, &[http("a")]),
            Err(SnippetError::Unsupported(_))
        ));
        assert!(render(Client::ClaudeCode, &file, &[http("a")]).is_ok());
        assert!(matches!(
            render(Client::ClaudeDesktop, &o, &[stdio("a"), http("b")]),
            Err(SnippetError::Unsupported(_))
        ));
    }

    #[test]
    fn never_contains_a_token_value() {
        // Only references or placeholders: no `ugw1.` value can appear.
        for c in Client::ALL {
            for servers in [vec![stdio("fs")], vec![http("gh")]] {
                let s = render(c, &Options::default(), &servers).unwrap();
                assert!(!s.body.contains("ugw1."), "{c:?}");
            }
        }
    }

    #[test]
    fn custom_token_env_and_shell_quoting() {
        let o = Options {
            token_env: "MY_TOKEN".into(),
            ..Options::default()
        };
        let s = render(Client::ClaudeCode, &o, &[stdio("fs")]).unwrap();
        let v: serde_json::Value = serde_json::from_str(&s.body).unwrap();
        let args = v["mcpServers"]["fs"]["args"].as_array().unwrap();
        let pos = args.iter().position(|a| a == "--token-env").unwrap();
        assert_eq!(args[pos + 1], "MY_TOKEN");
        assert_eq!(v["mcpServers"]["fs"]["env"]["MY_TOKEN"], "${MY_TOKEN}");
        let spaced = Options {
            token_file: Some("/home/a b/token".into()),
            ..Options::default()
        };
        let s = render(Client::Codex, &spaced, &[http("gh")]).unwrap();
        assert!(s
            .body
            .contains("mcp-headers --token-file '/home/a b/token'"));
        let f = Options {
            token_file: Some("/home/a b/it's".into()),
            ..Options::default()
        };
        // A quote is refused, a space is quoted.
        assert!(render(Client::ClaudeCode, &f, &[http("gh")]).is_err());
        assert_eq!(shell_quote("/home/a b/t"), "'/home/a b/t'");
        assert_eq!(shell_quote("/run/t"), "/run/t");
        assert_eq!(shell_quote("it's"), r"'it'\''s'");
    }

    #[test]
    fn yaml_and_toml_keys() {
        assert_eq!(yaml_key("ok_key-1"), "ok_key-1");
        assert_eq!(yaml_key("yes"), "\"yes\"");
        assert_eq!(yaml_key("1abc"), "\"1abc\"");
        assert_eq!(yaml_key("a.b"), "\"a.b\"");
        assert_eq!(toml_key("a.b"), "\"a.b\"");
        assert_eq!(toml_key("ab"), "ab");
        let y = yaml(&Node::Obj(vec![
            ("e".into(), Node::Obj(vec![])),
            (
                "l".into(),
                Node::Arr(vec![Node::Obj(vec![]), Node::Arr(vec![Node::Int(1)])]),
            ),
        ]));
        assert!(y.contains("e: {}"));
        let j = json(&Node::Obj(vec![
            ("a".into(), Node::Arr(vec![])),
            ("o".into(), Node::Obj(vec![])),
            ("n".into(), Node::Arr(vec![Node::Arr(vec![])])),
        ]));
        assert!(j.contains("\"a\": []") && j.contains("\"o\": {}"));
        assert_eq!(Format::Text.extension(), "txt");
        assert_eq!(scalar(&Node::Arr(vec![])), "");
    }
}
