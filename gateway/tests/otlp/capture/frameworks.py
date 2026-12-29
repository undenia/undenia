# SPDX-License-Identifier: Apache-2.0
"""The frameworks captured, how to install them and how to run their app.

``pinned`` is what the committed fixtures were captured with (recorded in
each fixture's ``versions.json``); the weekly canary installs ``latest``
(the same distributions, unpinned) instead. Frameworks are installed in a
throw-away environment by ``uv run --with`` for each capture, never into the
harness's locked environment, so their dependency trees (and licences) stay
out of the repository's lock files.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Framework:
    name: str
    app: str
    pinned: tuple[str, ...]
    versions_of: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)
    # Run with this project's locked environment, not `uv run --with`.
    local: bool = False
    # The app exports OTLP logs too.
    logs: bool = False
    # `capture.py --all` takes the "frameworks" group; other groups (the
    # OpenLLMetry instrumentations) have their own workflow and `--group`.
    group: str = "frameworks"
    # Captured again with the latest releases by the weekly canary (False
    # for captures of a fixed old release).
    canary: bool = True

    @property
    def latest(self) -> tuple[str, ...]:
        """The pinned distributions without their versions (extras kept)."""
        return tuple(spec.split("==")[0] for spec in self.pinned)


_OTEL = (
    "opentelemetry-sdk==1.46.2",
    "opentelemetry-exporter-otlp-proto-http==1.46.2",
)

OPENLLMETRY = "0.64.2"
# traceloop-sdk before 0.64.1 imports `LogExporter`, removed in
# opentelemetry-sdk 1.46.0: older releases need the SDK below 1.46.
# They also import httpx without depending on it (openai 3 no longer does).
_OTEL_1_45 = (
    "opentelemetry-sdk==1.45.1",
    "opentelemetry-exporter-otlp-proto-http==1.45.1",
    "httpx==0.29.0",
)
_TRACELOOP_ENV = {
    # No anonymous usage telemetry (ignored by recent releases, which send none).
    "TRACELOOP_TELEMETRY": "false",
}


def _openllmetry(
    name: str,
    libs: tuple[str, ...],
    *instrumentations: str,
    env: dict[str, str] | None = None,
    app: str = "",
    also: tuple[str, ...] = (),
) -> list[Framework]:
    """The OpenLLMetry capture of one instrumented library, latest release."""
    pins = tuple(f"opentelemetry-instrumentation-{i}=={OPENLLMETRY}" for i in instrumentations)
    return [
        Framework(
            name=f"openllmetry-{name}",
            app=f"apps/openllmetry_{app or name}_app.py",
            pinned=(f"traceloop-sdk=={OPENLLMETRY}", *pins, *libs, *_OTEL),
            versions_of=(
                "traceloop-sdk",
                *(f"opentelemetry-instrumentation-{i}" for i in instrumentations),
                *(spec.split("==")[0] for spec in libs),
                *also,
            ),
            env={**_TRACELOOP_ENV, **(env or {})},
            group="openllmetry",
        )
    ]


FRAMEWORKS: dict[str, Framework] = {
    f.name: f
    for f in [
        # LangGraph has no OpenTelemetry output of its own: OpenInference's
        # LangChain instrumentation (Apache-2.0) is the common choice.
        Framework(
            name="langgraph",
            app="apps/langgraph_app.py",
            pinned=(
                "langgraph==1.3.6",
                "langchain-openai==1.8.11",
                "openai==2.54.0",
                "openinference-instrumentation-langchain==0.1.94",
                *_OTEL,
            ),
            versions_of=(
                "langgraph",
                "langchain-core",
                "langchain-openai",
                "openinference-instrumentation-langchain",
                "openai",
            ),
        ),
        # CrewAI's own telemetry goes to CrewAI: OpenInference for the crew,
        # agent and tool spans, and for its OpenAI client.
        Framework(
            name="crewai",
            app="apps/crewai_app.py",
            pinned=(
                "crewai==1.15.54",
                "openai==2.54.0",
                "openinference-instrumentation-crewai==1.1.34",
                "openinference-instrumentation-openai==0.1.81",
                *_OTEL,
            ),
            versions_of=(
                "crewai",
                "openinference-instrumentation-crewai",
                "openinference-instrumentation-openai",
                "openai",
            ),
            env={
                "CREWAI_DISABLE_TELEMETRY": "true",
                "CREWAI_DISABLE_TRACKING": "true",
                "CREWAI_TRACING_ENABLED": "false",
            },
        ),
        # The Agents SDK's OpenTelemetry bridge: OpenInference's trace processor.
        Framework(
            name="openai-agents",
            app="apps/openai_agents_app.py",
            pinned=(
                "openai-agents==0.29.0",
                "openai==3.75.0",
                "openinference-instrumentation-openai-agents==2.9.4",
                *_OTEL,
            ),
            versions_of=("openai-agents", "openinference-instrumentation-openai-agents", "openai"),
        ),
        # Strands: native GenAI spans, default and latest conventions.
        Framework(
            name="strands",
            app="apps/strands_app.py",
            pinned=("strands-agents[openai,otel]==1.70.0", "openai==3.75.0", *_OTEL),
            versions_of=("strands-agents", "openai"),
            env={"OTEL_SERVICE_NAME": "strands-app"},
        ),
        Framework(
            name="strands-latest",
            app="apps/strands_app.py",
            pinned=("strands-agents[openai,otel]==1.70.0", "openai==3.75.0", *_OTEL),
            versions_of=("strands-agents", "openai"),
            env={
                "OTEL_SERVICE_NAME": "strands-app",
                "OTEL_SEMCONV_STABILITY_OPT_IN": "gen_ai_latest_experimental",
            },
        ),
        # Microsoft Agent Framework: native GenAI spans; its
        # configure_otel_providers() also needs the gRPC exporter and the
        # logging instrumentation installed.
        Framework(
            name="agent-framework",
            app="apps/agent_framework_app.py",
            pinned=(
                "agent-framework-core==1.29.0",
                "agent-framework-openai==1.19.1",
                "openai==3.75.0",
                "opentelemetry-exporter-otlp-proto-grpc==1.46.2",
                "opentelemetry-instrumentation-logging==0.67b2",
                *_OTEL,
            ),
            versions_of=("agent-framework-core", "agent-framework-openai", "openai"),
        ),
        # OpenLLMetry (Traceloop SDK, #77): its instrumentations of the OpenAI,
        # Anthropic, LangChain and MCP clients plus the SDK's @agent / @tool
        # decorators, set up with Traceloop.init(exporter=OTLPSpanExporter()).
        # traceloop-sdk depends on every instrumentation without a version:
        # the ones the app uses are pinned to the same release.
        *_openllmetry("openai", ("openai==3.75.0",), "openai"),
        # anthropic 1.14+ emits its own spans (no content) beside
        # OpenLLMetry's: the guide turns them off, or each call counts twice.
        *_openllmetry(
            "anthropic",
            ("anthropic==2.25.0",),
            "anthropic",
            env={"ANTHROPIC_OPEN_TELEMETRY": "false"},
        ),
        *_openllmetry(
            "langchain",
            ("langgraph==1.3.6", "langchain-openai==1.8.11", "openai==3.75.0"),
            "langchain",
            "openai",
            also=("langchain-core",),
        ),
        # OpenLLMetry's MCP instrumentation supports mcp 1.x only: on mcp 2.x
        # it fails to start, and only the MCP SDK's own client spans remain.
        *_openllmetry("mcp", ("mcp==1.30.0", "openai==3.75.0"), "mcp", "openai"),
        *_openllmetry("mcp2", ("mcp==2.4.1", "openai==3.75.0"), "mcp", "openai", app="mcp"),
        # Oldest supported release (first with gen_ai.tool.name on @tool spans).
        Framework(
            name="openllmetry-openai-0.56",
            app="apps/openllmetry_openai_app.py",
            pinned=(
                "traceloop-sdk==0.56.1",
                "opentelemetry-instrumentation-openai==0.56.1",
                "openai==3.75.0",
                *_OTEL_1_45,
            ),
            versions_of=("traceloop-sdk", "opentelemetry-instrumentation-openai", "openai"),
            env=_TRACELOOP_ENV,
            group="openllmetry",
            canary=False,
        ),
        # Before 0.55: flattened gen_ai.prompt.N / gen_ai.completion.N
        # attributes, and @tool spans without gen_ai.tool.name (unsupported).
        Framework(
            name="openllmetry-openai-legacy",
            app="apps/openllmetry_openai_app.py",
            pinned=(
                "traceloop-sdk==0.53.4",
                "opentelemetry-instrumentation-openai==0.53.4",
                "openai==3.75.0",
                *_OTEL_1_45,
            ),
            versions_of=("traceloop-sdk", "opentelemetry-instrumentation-openai", "openai"),
            env=_TRACELOOP_ENV,
            group="openllmetry",
            canary=False,
        ),
        # Content as OTLP log events (#112): OpenTelemetry Python's OpenAI
        # instrumentation, default conventions. Locked in this project.
        Framework(
            name="python-openai-v2-logs",
            app="apps/openai_v2_logs_app.py",
            pinned=(),
            versions_of=("opentelemetry-instrumentation-openai-v2", "openai"),
            env={
                "APP_SERVICE": "logs-app",
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
                "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "true",
            },
            local=True,
            logs=True,
        ),
    ]
}
