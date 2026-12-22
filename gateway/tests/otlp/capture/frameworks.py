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

    @property
    def latest(self) -> tuple[str, ...]:
        """The pinned distributions without their versions (extras kept)."""
        return tuple(spec.split("==")[0] for spec in self.pinned)


_OTEL = (
    "opentelemetry-sdk==1.46.2",
    "opentelemetry-exporter-otlp-proto-http==1.46.2",
)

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
