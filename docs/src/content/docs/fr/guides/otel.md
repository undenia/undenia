---
title: OpenTelemetry (GenAI)
description: Enregistrer les appels de modèles et d'outils décrits par vos spans OpenTelemetry GenAI, sans changer votre code.
---

Si vos agents ou vos frameworks émettent déjà des traces OpenTelemetry, `undenia-gateway` peut en faire des preuves. Il suffit de faire pointer votre exportateur de traces OTLP/HTTP vers la passerelle : chaque span qui décrit un appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque span qui décrit un appel d'outil devient un événement `mcp.call` et un événement `mcp.result`. La passerelle les chaîne et les signe avec sa propre clé. Les prompts, les réponses, les arguments et les résultats des outils sont réduits à leur empreinte SHA-256 dès leur arrivée : ils ne sont jamais stockés, journalisés ni recopiés dans un événement.

Le récepteur lit trois conventions de spans :

- les [conventions sémantiques GenAI d'OpenTelemetry](https://github.com/open-telemetry/semantic-conventions-genai) (`gen_ai.*`), de semconv 1.26 jusqu'aux versions publiées séparément, ainsi que les attributs aplatis d'OpenLLMetry ;
- [OpenInference](https://github.com/Arize-ai/openinference) (`openinference.span.kind`, `llm.*`, `tool.*`, `input.value`, `output.value`), utilisé par les instrumentations d'Arize, smolagents et Agno ;
- la télémétrie `ai.*` du Vercel AI SDK (`LegacyOpenTelemetry`). Sa nouvelle intégration `OpenTelemetry` émet les conventions GenAI.

## Activation

Le récepteur est livré avec `undenia-gateway` et il est actif par défaut sur `POST /v1/otlp/traces`, sur l'écoute réservée aux agents. Il accepte OTLP/HTTP avec un corps protobuf ou JSON, compressé en gzip ou non. Émettez un jeton de passerelle pour l'application (`undenia-gateway token --agent <id>`), puis renseignez les variables standard de l'exportateur :

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton de passerelle>"
export OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_TRACES_SAMPLER=parentbased_always_on
```

L'espace après `Bearer` s'écrit `%20`, comme l'exige la spécification OpenTelemetry pour les valeurs d'en-tête. OTLP sur gRPC n'est pas accepté : utilisez `http/protobuf` ou `http/json`.

Si vos spans passent déjà par un OpenTelemetry Collector, ajoutez la passerelle comme exportateur supplémentaire :

```yaml
exporters:
  otlphttp/undenia:
    traces_endpoint: https://gateway.example.com/v1/otlp/traces
    headers:
      Authorization: "Bearer ${env:UNDENIA_TOKEN}"
service:
  pipelines:
    traces:
      exporters: [otlphttp/undenia]
```

Les événements sont alors attribués au jeton du collecteur : donnez à chaque collecteur son propre jeton.

Réglages facultatifs, dans la configuration de la passerelle :

```yaml
otlp:
  enabled: true                   # sert POST /v1/otlp/traces
  max_body_bytes: 4194304         # corps de la requête tel que reçu
  max_decompressed_bytes: 16777216
  max_spans_per_request: 10000
  spans_per_minute: 60000         # par jeton ; au-delà, l'exportateur reçoit 429 et réessaie
  content: hash                   # ou reject
```

## Capture du contenu

La plupart des instrumentations ne placent les prompts et les réponses sur les spans que si vous activez la capture du contenu (par exemple `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT`). Capture activée, la passerelle calcule l'empreinte du contenu et jette le texte en clair dès la réception : `body_sha256`, `args_sha256` et `result_sha256` permettent alors de prouver plus tard quel contenu exact a été échangé. Capture désactivée, les événements enregistrent quand même qui a appelé quel modèle ou quel outil, quand, avec combien de jetons et avec quel résultat, et portent `body_missing: true` (ou `args_missing`, `result_missing`).

Si le contenu ne doit jamais atteindre la passerelle, réglez `otlp.content: reject` : les spans qui portent du contenu sont refusés (comptés dans `rejected_spans` de la réponse OTLP). Laissez alors la capture désactivée dans vos instrumentations.

Pour vérifier une empreinte, calculez-la comme la passerelle : le JSON canonique RFC 8785 de `{"attributes": {<nom>: <valeur>}, "events": [...]}` avec les attributs de contenu du span, puis SHA-256 en base64url. Avec le SDK Python :

```python
from undenia.client import content_sha256

content_sha256({"attributes": {"gen_ai.tool.call.arguments": arguments_json}, "events": []})
```

Les entiers hors de ±(2^53−1) et les nombres à virgule sont écrits sous forme de chaînes, les octets en base64. Le contenu trouvé dans des événements de span figure sous `events`, sous la forme `{"name": ..., "attributes": {...}}`.

## Ce qui est enregistré

| Span | Événements | Contenu enregistré |
| --- | --- | --- |
| `gen_ai.operation.name` = `chat`, `text_completion`, `generate_content`, `embeddings` ; OpenInference `LLM`, `EMBEDDING` ; Vercel `ai.*.doGenerate`, `doStream`, `doEmbed` | `llm.request` + `llm.response` | `provider`, `model`, `request_model`, `request_id` (l'identifiant du span), `response_id`, `tokens_in`, `tokens_out`, `finish_reasons`, `body_sha256` de l'entrée et de la sortie, `error` et `error_message_sha256` quand le statut du span est une erreur |
| `execute_tool` (y compris les spans clients MCP) ; OpenInference `TOOL` ; Vercel `ai.toolCall` | `mcp.call` + `mcp.result` | `server` (`<service.name>:local`, ou l'adresse du serveur MCP), `tool`, `call_id`, `tool_type`, `args_sha256`, `result_sha256`, `error` |
| `invoke_agent`, `create_agent`, workflows, étapes ; OpenInference `AGENT`, `CHAIN` ; Vercel `ai.generateText` | aucun | nomme l'agent des spans situés en dessous |

Chaque événement porte aussi `via` (`service.name` et `service.version` de la ressource), `convention`, `operation`, `trace_id`, `span_id`, `parent_span_id`, `started_at`, `ended_at`, `otel_scope` (nom et version de l'instrumentation), `semconv` (tiré de l'URL de schéma) et `conversation_id` s'il est présent. Rien d'autre n'est recopié : les autres attributs, les noms de spans, les identifiants d'utilisateurs, les URL et les messages d'exception sont écartés.

Quand un span d'appel de modèle en contient un autre (une fonction du SDK autour de la requête au fournisseur, un span `execute_tool` autour d'un span client MCP), seul le plus profond est enregistré. Un span envoyé deux fois par un exportateur qui réessaie n'est enregistré qu'une fois.

## Quel agent est enregistré

Chaque événement est attribué à l'agent du jeton de passerelle, comme tout ce que la passerelle enregistre. L'agent nommé par les spans est conservé dans `declared_agent_id` et `declared_agent_name` : le `gen_ai.agent.id` ou le `gen_ai.agent.name` du span lui-même (`agent.name` pour OpenInference, ou `graph.node.id` sur un span `AGENT` ; `ai.telemetry.functionId` pour Vercel), sinon celui de son ancêtre le plus proche dans le même export, sinon le `service.name` de la ressource.

## Compatibilité

Testé avec des requêtes OTLP capturées depuis chaque instrumentation (`gateway/tests/fixtures/otlp/`) et, pour OpenTelemetry Python, avec un test de bout en bout.

| Source | Ce qu'elle envoie | Ce qu'Undenia enregistre |
| --- | --- | --- |
| OpenTelemetry Python, `opentelemetry-instrumentation-openai-v2` 2.4b0 avec `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental` et la capture `span_only` | spans `chat` et `embeddings` (semconv 1.37), messages sur les spans | appels de modèles avec l'empreinte des messages ; embeddings sans contenu (`body_missing`) |
| Même instrumentation, réglages par défaut (semconv 1.30) | spans sans contenu ; les messages partent en événements de logs | appels de modèles sans contenu (`body_missing`) |
| Pydantic AI 1.107 (`Agent.instrument_all()`) | `chat`, `execute_tool` (`tool_arguments`, `tool_response`), `invoke_agent` | appels de modèles et d'outils avec empreintes ; agent tiré de `gen_ai.agent.name` |
| OpenInference, `openinference-instrumentation-openai` 0.1.81 | spans `LLM`, `EMBEDDING`, `TOOL`, `AGENT`, messages aplatis | appels de modèles et d'outils avec empreintes |
| Vercel AI SDK 7.1, `LegacyOpenTelemetry` | `ai.generateText.doGenerate`, `ai.toolCall`, `ai.generateText` | appels de modèles et d'outils avec empreintes ; agent tiré de `functionId` |
| Vercel AI SDK 7.1, `OpenTelemetry` | `chat`, `execute_tool`, `invoke_agent`, `step` | appels de modèles et d'outils avec empreintes |
| OpenLLMetry (`llm.request.type`, `gen_ai.prompt.N.*`) | prompts et réponses aplatis | appels de modèles avec empreintes (tests unitaires uniquement) |

### Frameworks d'agents

Chaque framework ci-dessous a fait tourner un agent à un outil face à un faux fournisseur de modèles ; son export OTLP a été capturé, débarrassé de tout contenu puis rejoué à travers la passerelle (`gateway/tests/otlp_frameworks.rs`). Une tâche hebdomadaire refait la capture avec les dernières versions et signale tout changement dans les attributs envoyés.

| Framework (version testée) | Comment exporter | Spans | Ce qu'Undenia enregistre | Lacunes connues |
| --- | --- | --- | --- | --- |
| LangGraph 1.3 | `openinference-instrumentation-langchain` 0.1.94 (`LangChainInstrumentor().instrument()`) | OpenInference `LLM`, `TOOL`, `CHAIN`, `AGENT` | appels de modèles et d'outils avec empreintes | aucun nom d'agent sur les spans (l'agent est `service.name`) ; pas d'identifiant d'appel d'outil (`call_id` est l'identifiant du span) |
| CrewAI 1.15 | `openinference-instrumentation-crewai` 1.1.34, plus `openinference-instrumentation-openai` pour les appels de modèles | OpenInference `LLM`, `TOOL`, `AGENT`, `CHAIN` | appels de modèles et d'outils avec empreintes ; agent tiré de `graph.node.id` (le rôle de l'agent) | pas d'identifiant d'appel d'outil ; la télémétrie propre à CrewAI part chez CrewAI, pas vers OpenTelemetry |
| OpenAI Agents SDK 0.29 | `openinference-instrumentation-openai-agents` 2.9.4 (le processeur de traces du SDK relayé vers OpenTelemetry) | OpenInference `LLM` (API Responses), `TOOL`, `AGENT`, `CHAIN` | appels de modèles et d'outils avec empreintes ; agent tiré de `agent.name` | pas d'identifiant d'appel d'outil |
| Strands Agents 1.70 | natif : `StrandsTelemetry().setup_otlp_exporter()` | GenAI `invoke_agent`, `execute_event_loop_cycle`, `chat`, `execute_tool` ; contenu dans les événements des spans (par défaut) ou sur les spans (`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`) | appels de modèles et d'outils avec empreintes, identifiants d'appels d'outils, agent tiré de `gen_ai.agent.name` | `provider` vaut `strands-agents` et non le fournisseur du modèle ; ni identifiant ni modèle de réponse ; l'`agent_id` donné à `Agent` n'est pas exporté |
| Microsoft Agent Framework 1.29 | natif : `configure_otel_providers(enable_sensitive_data=True)` | GenAI `invoke_agent`, `chat`, `execute_tool` (semconv 1.37+) | appels de modèles et d'outils avec empreintes, identifiants d'appels d'outils et de réponses, agent tiré de `gen_ai.agent.id` et `gen_ai.agent.name` | aucune constatée |

Codex CLI et Gemini CLI émettent aussi ces conventions, mais aucune capture n'a encore été faite pour eux.

`opentelemetry-instrumentation-openai-v2` 2.4b0 exige `opentelemetry-util-genai` en version inférieure à 1.0 : les versions suivantes ont supprimé un module qu'il importe.

## Comportement en cas de panne

L'exportateur tourne en arrière-plan de votre application : une passerelle arrêtée, lente ou qui refuse le jeton ne casse ni ne bloque jamais vos appels. Le SDK OpenTelemetry abandonne le lot après son délai (`OTEL_EXPORTER_OTLP_TRACES_TIMEOUT`, 10 secondes par défaut). La passerelle répond `429` avec `Retry-After` au-delà du budget de spans et `503` quand elle ne peut pas enregistrer, pour que les exportateurs réessaient ; elle répond `400` à une requête mal formée, `413` à une requête trop grosse et `415` à un autre encodage ou une autre compression. Les spans dont l'identifiant de trace ou de span est invalide sont comptés dans `rejected_spans` et le reste de la requête est enregistré.

## Limites

- Les spans sont rapportés après coup, quand ils se terminent. La passerelle enregistre ce que l'application rapporte, signé à l'arrivée : l'application peut omettre des spans. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, faites passer les appels de modèles par le proxy LLM de la passerelle, comme le fait le test de bout en bout.
- **L'échantillonnage donne des preuves incomplètes.** Un span écarté par l'échantillonnage n'est jamais exporté. Utilisez `parentbased_always_on` (ou aucun échantillonnage) pour les traces qui contiennent des spans GenAI, et évitez l'échantillonnage en queue (tail sampling) devant la passerelle.
- Les exportateurs envoient les enfants avant leurs parents. Quand un span `invoke_agent` arrive dans un export postérieur à celui de ses enfants, ceux-ci sont nommés d'après `service.name`. Faites tenir une exécution d'agent dans un seul export (le délai par défaut entre deux lots est de 5 secondes) ou placez `gen_ai.agent.name` sur les spans enfants.
- Le contenu que les instrumentations envoient en événements de logs, et non sur les spans, n'est pas lu : ces appels sont enregistrés sans contenu.
- Le contenu stocké ailleurs et référencé par une URI (attributs `*_ref`) n'est ni récupéré ni haché.
