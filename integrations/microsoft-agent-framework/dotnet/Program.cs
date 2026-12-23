// SPDX-License-Identifier: Apache-2.0
// Microsoft Agent Framework (.NET) → undenia-gateway: the cases of e2e/app.py.
//
// One agent (invoice_agent, id invoice-agent-1) with two tools, run through
// five cases: tool, stream, model-error, tool-error, chat-completions. The
// chat client and the agent are instrumented with UseOpenTelemetry and
// EnableSensitiveData (the gateway hashes the content at reception). The
// OTLP exporter gets the gateway's full traces URL and the token header in
// code: the .NET exporter does not read OTEL_EXPORTER_OTLP_TRACES_ENDPOINT /
// _HEADERS here, and it appends /v1/traces to OTEL_EXPORTER_OTLP_ENDPOINT,
// which is not the gateway's route (/v1/otlp/traces).
//
// UNDENIA_ENDPOINT is the gateway's base URL, UNDENIA_TOKEN the gateway token.
// OPENAI_BASE_URL / OPENAI_API_KEY point the model at a provider (the fake
// one, or the gateway's LLM proxy). APP_CASES picks the cases (default: all),
// APP_FLUSH_EACH=1 exports once per case (fixture capture).

using System.ClientModel;
using System.ComponentModel;
using Microsoft.Agents.AI;
using Microsoft.Extensions.AI;
using OpenAI;
using OpenTelemetry;
using OpenTelemetry.Exporter;
using OpenTelemetry.Resources;
using OpenTelemetry.Trace;

const string SourceName = "InvoiceApp";
const string Prompt = "CANARY-PROMPT-8811 what does alice owe on invoice 77?";
const string StreamPrompt = "CANARY-PROMPT-8812 stream it: what does alice owe?";
const string ChargePrompt = "CHARGE CANARY-PROMPT-8813 charge alice's card";
const string FailPrompt = "CANARY-PROMPT-8814 this call fails";
const string CcPrompt = "CANARY-PROMPT-8815 what does alice owe, via chat completions?";
const string Instructions = "CANARY-SYSTEM-8816 answer tersely";

var service = Environment.GetEnvironmentVariable("APP_SERVICE") ?? "agent-framework-dotnet-app";
using var tracerProvider = Sdk.CreateTracerProviderBuilder()
    .SetResourceBuilder(ResourceBuilder.CreateDefault().AddService(service, serviceVersion: "1.0.0"))
    .AddSource(SourceName)
    .AddOtlpExporter(o =>
    {
        o.Endpoint = new Uri(Environment.GetEnvironmentVariable("UNDENIA_ENDPOINT")!.TrimEnd('/') + "/v1/otlp/traces");
        o.Protocol = OtlpExportProtocol.HttpProtobuf;
        o.Headers = "Authorization=Bearer " + Environment.GetEnvironmentVariable("UNDENIA_TOKEN");
        o.TimeoutMilliseconds = 5000;
    })
    .Build();

var openai = new OpenAIClient(
    new ApiKeyCredential(Environment.GetEnvironmentVariable("OPENAI_API_KEY")!),
    new OpenAIClientOptions
    {
        Endpoint = new Uri(Environment.GetEnvironmentVariable("OPENAI_BASE_URL")!),
        NetworkTimeout = TimeSpan.FromSeconds(30),
    });

AIAgent MakeAgent(IChatClient inner)
{
    var client = inner.AsBuilder()
        .UseOpenTelemetry(sourceName: SourceName, configure: c => c.EnableSensitiveData = true)
        .Build();
    var agent = new ChatClientAgent(client, new ChatClientAgentOptions
    {
        Id = "invoice-agent-1",
        Name = "invoice_agent",
        ChatOptions = new ChatOptions
        {
            Instructions = Instructions,
            Tools =
            [
                AIFunctionFactory.Create(Tools.LookupInvoice, name: "lookup_invoice"),
                AIFunctionFactory.Create(Tools.ChargeCard, name: "charge_card"),
            ],
        },
    });
    return agent.AsBuilder()
        .UseOpenTelemetry(sourceName: SourceName, configure: c => c.EnableSensitiveData = true)
        .Build();
}

IChatClient Responses(string model) => openai.GetResponsesClient().AsIChatClient(model);
IChatClient ChatCompletions(string model) => openai.GetChatClient(model).AsIChatClient();

async Task<bool> RunCase(string name)
{
    switch (name)
    {
        case "tool":
            return (await MakeAgent(Responses("gpt-e2e")).RunAsync(Prompt)).Text.Contains("CANARY-ANSWER");
        case "stream":
            var text = "";
            await foreach (var update in MakeAgent(Responses("gpt-e2e")).RunStreamingAsync(StreamPrompt))
            {
                text += update.Text;
            }
            return text.Contains("CANARY-ANSWER");
        case "model-error":
            try
            {
                await MakeAgent(Responses("always-fails")).RunAsync(FailPrompt);
                return false;
            }
            catch (Exception)
            {
                return true;
            }
        case "tool-error":
            return (await MakeAgent(Responses("gpt-e2e")).RunAsync(ChargePrompt)).Text.Contains("CANARY-ANSWER");
        case "chat-completions":
            return (await MakeAgent(ChatCompletions("gpt-e2e")).RunAsync(CcPrompt)).Text.Contains("CANARY-ANSWER");
        default:
            throw new ArgumentException($"unknown case {name}");
    }
}

var cases = (Environment.GetEnvironmentVariable("APP_CASES") ?? "tool,stream,model-error,tool-error,chat-completions")
    .Split(',', StringSplitOptions.RemoveEmptyEntries);
var flushEach = Environment.GetEnvironmentVariable("APP_FLUSH_EACH") == "1";
var ok = 0;
foreach (var c in cases)
{
    if (await RunCase(c))
    {
        ok++;
    }
    else
    {
        Console.Error.WriteLine($"case {c}: unexpected answer");
    }
    if (flushEach)
    {
        tracerProvider.ForceFlush();
    }
}
Console.WriteLine($"{{\"ok\": {ok}, \"cases\": {cases.Length}}}");
return ok == cases.Length ? 0 : 1;

static class Tools
{
    [Description("Look an invoice up.")]
    public static string LookupInvoice(string query) => $"CANARY-RESULT-8817 invoice 77: 42 ({query.Length} chars asked)";

    [Description("Charge the customer's card.")]
    public static string ChargeCard(string query) =>
        throw new InvalidOperationException("CANARY-TOOLERROR-8818 card processor password rejected");
}
