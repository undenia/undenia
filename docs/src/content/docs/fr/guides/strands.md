---
title: Strands Agents
description: Enregistrer chaque appel de modèle et chaque appel d'outil de vos agents Strands Agents (AWS), en Python ou en TypeScript, à partir des spans OpenTelemetry du framework.
---

[Strands Agents](https://strandsagents.com) (AWS) décrit déjà chaque appel de modèle et chaque appel d'outil par des spans OpenTelemetry qui suivent les conventions GenAI, en Python comme en TypeScript. Envoyez ces spans au [récepteur OpenTelemetry](/fr/guides/otel/) d'`undenia-gateway` : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil un `mcp.call` et un `mcp.result`, chaînés et signés par la passerelle. Les prompts, les réponses, les arguments et les résultats des outils sont réduits à des empreintes SHA-256 dès leur arrivée à la passerelle.

Rien à installer côté Undenia en dehors de la passerelle : aucun paquet, quelques lignes de configuration.

Testé avec Strands Agents pour Python 1.36.0 et 1.70.0 (versions prises en charge : 1.36 et suivantes, avant 2) et pour TypeScript 1.20.0 et 1.29.0 (1.20 et suivantes, avant 2), OpenTelemetry Python 1.46 et OpenTelemetry JS 2.x.

## Python

Émettez un jeton de passerelle pour l'application (`undenia-gateway token --agent <id>`), puis :

```bash
pip install "strands-agents[openai,otel]"
export OTEL_SERVICE_NAME=invoice-app
```

```python
import os

from opentelemetry.exporter.otlp.proto.http import Compression
from strands import Agent
from strands.telemetry import StrandsTelemetry

telemetry = StrandsTelemetry().setup_otlp_exporter(
    endpoint="https://gateway.example.com/v1/otlp/traces",
    headers={"Authorization": f"Bearer {os.environ['UNDENIA_TOKEN']}"},
    compression=Compression.Gzip,
    timeout=5,
)

agent = Agent(
    model=...,
    name="invoice_agent",
    tools=[...],
    trace_attributes={
        "gen_ai.agent.id": "invoice-agent-1",
        "gen_ai.agent.name": "invoice_agent",
    },
)
```

Appelez `telemetry.tracer_provider.shutdown()` avant la fin du processus pour envoyer les spans encore en file. Au lieu de passer des arguments, vous pouvez appeler `setup_otlp_exporter()` sans argument et définir les variables standard :

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton de passerelle>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5   # en secondes pour OpenTelemetry Python
```

Un exemple complet se trouve dans [`integrations/strands/examples/invoice_agent.py`](https://github.com/undenia/undenia/blob/main/integrations/strands/examples/invoice_agent.py).

## TypeScript

```bash
npm install @strands-agents/sdk openai zod @opentelemetry/api @opentelemetry/resources \
  @opentelemetry/sdk-trace-base @opentelemetry/sdk-trace-node @opentelemetry/sdk-metrics \
  @opentelemetry/exporter-trace-otlp-http @opentelemetry/exporter-metrics-otlp-http
export OTEL_SERVICE_NAME=invoice-app
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton de passerelle>"
export OTEL_EXPORTER_OTLP_TRACES_TIMEOUT=5000   # en millisecondes pour OpenTelemetry JS
```

```typescript
import { Agent } from '@strands-agents/sdk'
import { setupTracer } from '@strands-agents/sdk/telemetry'

const provider = setupTracer({ exporters: { otlp: true } })

const agent = new Agent({
  model: ...,
  name: 'invoice_agent',
  id: 'invoice-agent-1',
  tools: [...],
  traceAttributes: { 'gen_ai.agent.id': 'invoice-agent-1', 'gen_ai.agent.name': 'invoice_agent' },
})

// avant de quitter : envoyer les spans en file, sans échouer si la passerelle est injoignable
await provider.shutdown().catch(() => undefined)
```

L'exportateur TypeScript envoie de l'OTLP/JSON, que le récepteur accepte. `provider.shutdown()` est rejetée quand le dernier export échoue : interceptez-la, sinon votre application se termine en erreur quand la passerelle est arrêtée. Un exemple complet se trouve dans [`integrations/strands/typescript/examples/invoice-agent.ts`](https://github.com/undenia/undenia/blob/main/integrations/strands/typescript/examples/invoice-agent.ts).

## Nommer l'agent sur chaque span

Strands ne nomme l'agent que sur le span d'exécution (`invoke_agent`), qui se termine en dernier. Les appels exportés avant lui (toute exécution plus longue qu'un lot d'export, 5 secondes par défaut) n'auraient pas d'agent, et le récepteur les nommerait d'après `service.name`. Strands recopie `trace_attributes` (Python) et `traceAttributes` (TypeScript) sur chaque span de l'agent, appels de modèle et d'outil compris : placez-y `gen_ai.agent.id` et `gen_ai.agent.name`, comme ci-dessus. Ils deviennent `declared_agent_id` et `declared_agent_name`.

Strands se désigne lui-même (Python : `strands-agents`) ou désigne votre service (TypeScript) comme fournisseur de chaque appel de modèle. Pour enregistrer le vrai fournisseur du modèle dans les événements déclarés, ajoutez-le aux mêmes attributs : `"gen_ai.provider.name": "openai"`.

## Capture du contenu

Strands place toujours les prompts, les réponses, les arguments et les résultats des outils sur ses spans ; rien ne permet de le désactiver. La passerelle calcule l'empreinte du contenu et abandonne le texte en clair dès réception : `body_sha256`, `args_sha256` et `result_sha256` permettent ensuite de prouver quel contenu exact a été échangé. Si le contenu ne doit jamais atteindre la passerelle, réglez `otlp.content: reject` sur la passerelle : les spans porteurs de contenu sont alors refusés, et le récepteur n'enregistre rien de Strands (passez alors les appels de modèle par le proxy LLM de la passerelle).

N'activez pas la rédaction de Strands (`gen_ai_unredacted_attributes=...` dans `OTEL_SEMCONV_STABILITY_OPT_IN`, Python 1.47+) pour les spans envoyés à Undenia : elle remplace le contenu par `[REDACTED]` avant l'export, et la passerelle calculerait l'empreinte de ce texte de substitution.

Le contenu voyage en clair jusqu'à la passerelle, dans TLS : utilisez `https` et ne confiez le jeton de passerelle qu'à cette application. L'empreinte porte sur la sérialisation du contenu par Strands (ses événements ou attributs de span), qui peut changer d'une version à l'autre. Pour vérifier une empreinte, conservez le span et calculez-la comme le [documente le récepteur](/fr/guides/otel/#capture-du-contenu), par exemple pour le résultat d'un outil avec les conventions par défaut :

```python
from undenia.client import content_sha256

content_sha256({"attributes": {}, "events": [
    {"name": "gen_ai.choice", "attributes": {"message": message_json, "id": tool_call_id}},
]})
```

### Quelles conventions

Les deux modes fonctionnent. Les conventions par défaut de Strands sont le choix le plus simple. Avec `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`, Strands pour Python avant 1.51 ne transmet les arguments et le résultat d'un outil que sous forme de messages (`gen_ai.input.messages` / `gen_ai.output.messages` dans les événements `gen_ai.client.inference.operation.details` du span de l'outil) : le récepteur les hache comme `args_sha256` et `result_sha256` de l'appel (avec l'événement, comme dans la formule ci-dessus). Python à partir de 1.51 et TypeScript les placent dans `gen_ai.tool.call.arguments` / `gen_ai.tool.call.result`, qui sont alors hachés.

## Ce qui est enregistré

| Span Strands | Événements Undenia | Remarques |
| --- | --- | --- |
| `chat` | `llm.request` + `llm.response` | `provider`, `model` (le modèle demandé), `tokens_in`, `tokens_out`, `finish_reasons` ; `body_sha256` des messages de la requête et du prompt système (requête) et de la réponse (réponse). Les appels en streaming sont enregistrés de la même façon. |
| `execute_tool <outil>` | `mcp.call` + `mcp.result` | `tool`, `call_id` (l'identifiant d'appel d'outil donné par le modèle), `server` = `<service.name>:local` ; `args_sha256` de l'entrée de l'outil, `result_sha256` de sa sortie |
| `invoke_agent <agent>`, cycles de boucle | aucun | contexte ; le span d'exécution nomme l'agent des appels exportés avec lui |
| appel de modèle ou d'outil en échec | `error` | le type d'exception (`BadRequestError`, `RuntimeError`, `ModelError`, `Error`...), et `error_message_sha256` quand le span porte un message de statut. Le message lui-même n'est pas enregistré. |

La réponse finale de l'exécution et ses totaux, les descriptions et schémas des outils, les traces d'appel et tous les autres attributs sont abandonnés.

## Configuration la plus robuste

Les spans sont ce que l'application déclare. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, signé par la passerelle, faites passer les appels de modèle par le proxy LLM de la passerelle (`base_url` / `baseURL` = `https://gateway.example.com/openai/v1`, le jeton de passerelle comme clé d'API). Gardez les clés des fournisseurs hors de la machine de l'application et bloquez l'accès direct aux fournisseurs, comme le décrit la section [Prevent bypass](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass) de la passerelle : une application qui contourne l'exportateur, ou qui appelle directement un fournisseur, reste alors visible.

## Comportement en cas de panne

Les spans partent d'un processeur par lots, en arrière-plan. Une passerelle arrêtée, lente ou qui refuse le jeton ne casse ni ne bloque jamais l'agent : le processeur abandonne des spans quand sa file est pleine et l'exportateur renonce après son délai. Les tests chronomètrent les deux langages face à une passerelle lente, en erreur, qui refuse le jeton ou injoignable, et vérifient que l'agent n'est pas ralenti.

Strands pour Python avant 1.36 vide l'exportateur dans le fil de l'agent après chaque span : avec ces versions, une passerelle lente ralentit l'agent. Passez à la 1.36 ou à une version plus récente.

## Limites

- Les spans arrivent quand ils se terminent ; l'application peut en omettre. L'échantillonnage donne des preuves incomplètes : gardez l'échantillonneur par défaut, qui conserve tout.
- Pas d'identifiant de réponse ni de modèle de réponse : `response_id` est absent et `model` est le modèle demandé.
- Un appel d'outil en échec, avec les conventions récentes, n'a pas de résultat (Strands enregistre l'échec dans le statut du span) : son `mcp.result` porte `error` et `result_missing: true`. Un appel de modèle en échec n'a pas de réponse : `body_missing: true` sur son `llm.response`.
- Sans `trace_attributes`, les appels exportés avant leur span d'exécution sont nommés d'après `service.name` (voir plus haut).
