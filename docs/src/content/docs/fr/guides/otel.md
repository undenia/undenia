---
title: OpenTelemetry (GenAI)
description: Enregistrer les appels de modèles et d'outils décrits par vos spans OpenTelemetry GenAI, sans changer votre code.
---

Si vos agents ou vos frameworks émettent déjà des traces OpenTelemetry, `undenia-gateway` peut en faire des preuves. Il suffit de faire pointer votre exportateur de traces OTLP (HTTP ou gRPC) vers la passerelle : chaque span qui décrit un appel de modèle devient un événement `llm.request` et un événement `llm.response`, et chaque span qui décrit un appel d'outil devient un événement `mcp.call` et un événement `mcp.result`. La passerelle les chaîne et les signe avec sa propre clé. Les prompts, les réponses, les arguments et les résultats des outils sont réduits à leur empreinte SHA-256 dès leur arrivée : ils ne sont jamais stockés, journalisés ni recopiés dans un événement.

Le récepteur lit trois conventions de spans :

- les [conventions sémantiques GenAI d'OpenTelemetry](https://github.com/open-telemetry/semantic-conventions-genai) (`gen_ai.*`), de semconv 1.26 jusqu'aux versions publiées séparément, ainsi que les attributs aplatis d'OpenLLMetry ;
- [OpenInference](https://github.com/Arize-ai/openinference) (`openinference.span.kind`, `llm.*`, `tool.*`, `input.value`, `output.value`), utilisé par les instrumentations d'Arize, smolagents et Agno ;
- la télémétrie `ai.*` du Vercel AI SDK (`LegacyOpenTelemetry`). Sa nouvelle intégration `OpenTelemetry` émet les conventions GenAI.

## Activation

Le récepteur est livré avec `undenia-gateway` et il est actif par défaut sur `POST /v1/otlp/traces` (et `POST /v1/otlp/logs`, voir [Contenu envoyé en événements de logs](#contenu-envoyé-en-événements-de-logs)), sur l'écoute réservée aux agents. Il accepte OTLP/HTTP avec un corps protobuf ou JSON, compressé en gzip ou non, et OTLP/gRPC sur une écoute dédiée quand `otlp.grpc_listen` est défini. Émettez un jeton de passerelle pour l'application (`undenia-gateway token --agent <id>`), puis renseignez les variables standard de l'exportateur :

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton de passerelle>"
export OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_TRACES_SAMPLER=parentbased_always_on
```

L'espace après `Bearer` s'écrit `%20`, comme l'exige la spécification OpenTelemetry pour les valeurs d'en-tête.

### En gRPC

Beaucoup de SDK et de collecteurs utilisent par défaut OTLP/gRPC sur le port 4317. Réglez `otlp.grpc_listen` (désactivé par défaut) : la passerelle y sert les méthodes d'export de `TraceService` et de `LogsService`, avec le même code que les routes HTTP : même jeton de passerelle (métadonnée `authorization: Bearer <jeton>`), mêmes limites de débit et de taille, mêmes preuves. Les requêtes compressées en gzip sont acceptées.

```yaml
otlp:
  grpc_listen: 0.0.0.0:4317
```

```bash
export OTEL_EXPORTER_OTLP_PROTOCOL=grpc
export OTEL_EXPORTER_OTLP_ENDPOINT=https://gateway.example.com:4317
export OTEL_EXPORTER_OTLP_HEADERS="authorization=Bearer%20<jeton de passerelle>"
```

Comme l'écouteur HTTP, l'écouteur gRPC parle en clair (HTTP/2 sans TLS) : placez TLS devant lui (un répartiteur de charge ou un proxy qui relaie le gRPC), ou gardez-le sur un réseau privé. Les exportateurs reçoivent `UNAUTHENTICATED` sans jeton valide, `INVALID_ARGUMENT` pour une requête mal formée ou trop grosse (pas de nouvel essai) et `UNAVAILABLE` quand le budget de spans ou l'enregistreur refuse (nouvel essai).

Un exportateur qui ne reçoit qu'une adresse de base (`OTEL_EXPORTER_OTLP_ENDPOINT`, ou un outil comme Gemini CLI qui ajoute lui-même `/v1/traces`, `/v1/logs` et `/v1/metrics`) peut utiliser `https://gateway.example.com/v1/otlp` : le récepteur sert aussi `/v1/otlp/v1/traces` et `/v1/otlp/v1/logs`. Les métriques sont acceptées puis ignorées, en HTTP comme en gRPC, pour qu'un exportateur de tous les signaux n'affiche aucune erreur.

Si vos spans passent déjà par un OpenTelemetry Collector, ajoutez la passerelle comme exportateur supplémentaire (pour les logs aussi, quand vos instrumentations envoient le contenu en événements de logs) :

```yaml
exporters:
  otlphttp/undenia:
    traces_endpoint: https://gateway.example.com/v1/otlp/traces
    logs_endpoint: https://gateway.example.com/v1/otlp/logs
    headers:
      Authorization: "Bearer ${env:UNDENIA_TOKEN}"
  # ou en gRPC, vers otlp.grpc_listen (TLS terminé devant la passerelle)
  otlp/undenia:
    endpoint: gateway.example.com:4317
    headers:
      authorization: "Bearer ${env:UNDENIA_TOKEN}"
service:
  pipelines:
    traces:
      exporters: [otlphttp/undenia]
    logs:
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
  spans_per_minute: 60000         # par jeton (spans et enregistrements de logs) ; au-delà, 429 et nouvel essai
  content: hash                   # ou reject
  grpc_listen: 0.0.0.0:4317       # écouteur OTLP/gRPC, désactivé s'il n'est pas défini
  logs_buffer: 100000             # empreintes d'enregistrements de logs en attente de leur span
  logs_ttl_secs: 60               # durée d'attente d'une empreinte
  logs_wait_ms: 2000              # durée d'attente d'un span sans contenu pour ses logs
  max_held_spans: 10000           # spans en attente à la fois ; au-delà, le plus ancien est enregistré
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

## Contenu envoyé en événements de logs

Certaines instrumentations envoient les prompts et les réponses en **événements de logs** OTLP liés au span, et non sur le span : l'instrumentation OpenAI d'OpenTelemetry Python avec ses conventions par défaut (`gen_ai.user.message`, `gen_ai.choice`...), et d'autres avec des événements `gen_ai.client.inference.operation.details`. Exportez aussi vos logs vers la passerelle (`OTEL_LOGS_EXPORTER=otlp`, point d'accès `/v1/otlp/logs`, ou l'écouteur gRPC) : ce contenu est alors haché dans les événements de son span.

- Chaque enregistrement de log GenAI est réduit à une empreinte SHA-256 dès son arrivée ; seule cette empreinte est conservée, avec les identifiants de trace et de span, en attendant le span (dans la limite de `otlp.logs_buffer`, et au plus `otlp.logs_ttl_secs`). Les corps ne sont jamais stockés, journalisés ni recopiés.
- À l'arrivée du span, les empreintes de ses enregistrements d'entrée (messages, instructions, arguments d'outil) sont combinées dans `body_sha256` de `llm.request` (ou `args_sha256` de `mcp.call`), celles de ses enregistrements de sortie (choix, résultats d'outil) dans `body_sha256` de `llm.response` (ou `result_sha256`). `body_log_records` (`args_log_records`, `result_log_records`) indique combien d'enregistrements ont été combinés, et `body_missing` disparaît.
- Les logs et les traces quittent l'application à des rythmes différents (par défaut toutes les secondes pour les logs, toutes les cinq secondes pour les spans) : un span d'appel de modèle ou d'outil sans contenu, venant d'un jeton qui envoie des logs, attend donc jusqu'à `otlp.logs_wait_ms` ses enregistrements avant d'être enregistré. Les enregistrements arrivés plus tard sont abandonnés.

Les enregistrements de logs d'un jeton ne sont jamais rapprochés que des spans du même jeton. Les autres enregistrements sont comptés et ignorés. Avec `otlp.content: reject`, les enregistrements de logs GenAI sont refusés (`rejected_log_records`).

Pour vérifier une telle empreinte : l'empreinte d'un enregistrement est `content_sha256({"name": <nom de l'événement>, "attributes": {...}, "body": <corps>})`, avec tous les attributs de l'enregistrement sauf `event.name` (pour `gen_ai.client.inference.operation.details`, seulement ses attributs de contenu, et `"body": null`) ; l'empreinte combinée est `content_sha256({"span": <l'empreinte du contenu du span lui-même, ou None>, "logs": [<empreintes dans l'ordre chronologique>]})`.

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
| Même instrumentation, réglages par défaut (semconv 1.30) | spans sans contenu ; les messages partent en événements de logs | appels de modèles sans contenu (`body_missing`) ; si les logs sont aussi exportés vers la passerelle, appels de modèles avec l'empreinte des événements de logs (`body_log_records`) |
| Pydantic AI 1.107 (`Agent.instrument_all()`) | `chat`, `execute_tool` (`tool_arguments`, `tool_response`), `invoke_agent` | appels de modèles et d'outils avec empreintes ; agent tiré de `gen_ai.agent.name` |
| OpenInference, `openinference-instrumentation-openai` 0.1.81 | spans `LLM`, `EMBEDDING`, `TOOL`, `AGENT`, messages aplatis | appels de modèles et d'outils avec empreintes |
| Vercel AI SDK 7.1, `LegacyOpenTelemetry` | `ai.generateText.doGenerate`, `ai.toolCall`, `ai.generateText` | appels de modèles et d'outils avec empreintes ; agent tiré de `functionId` |
| Vercel AI SDK 7.1, `OpenTelemetry` | `chat`, `execute_tool`, `invoke_agent`, `step` | appels de modèles et d'outils avec empreintes |
| OpenLLMetry 0.64 (SDK Traceloop ; instrumentations OpenAI, Anthropic, LangChain, MCP), `Traceloop.init(exporter=OTLPSpanExporter())` | spans d'appel de modèle avec `gen_ai.input.messages` / `gen_ai.output.messages`, spans d'outil `@tool` et LangChain, spans `@agent` / workflow ; avant 0.55, attributs aplatis `gen_ai.prompt.N.*` et `llm.request.type` | appels de modèles avec empreintes (aussi 0.53 et 0.56, `gateway/tests/otlp_openllmetry.rs`) ; appels d'outil sans empreinte des arguments et résultats `@tool` (`traceloop.entity.*` non lus) ; spans d'outil MCP non reconnus ; voir le [guide OpenLLMetry](/fr/guides/openllmetry/) |

### Frameworks d'agents

Chaque framework ci-dessous a fait tourner un agent à un outil face à un faux fournisseur de modèles ; son export OTLP a été capturé, débarrassé de tout contenu puis rejoué à travers la passerelle (`gateway/tests/otlp_frameworks.rs`). Une tâche hebdomadaire refait la capture avec les dernières versions et signale tout changement dans les attributs envoyés.

| Framework (version testée) | Comment exporter | Spans | Ce qu'Undenia enregistre | Lacunes connues |
| --- | --- | --- | --- | --- |
| LangGraph 1.3 | `openinference-instrumentation-langchain` 0.1.94 (`LangChainInstrumentor().instrument()`) | OpenInference `LLM`, `TOOL`, `CHAIN`, `AGENT` | appels de modèles et d'outils avec empreintes | aucun nom d'agent sur les spans (l'agent est `service.name`) ; pas d'identifiant d'appel d'outil (`call_id` est l'identifiant du span) |
| CrewAI 1.15 | `openinference-instrumentation-crewai` 1.1.34, plus `openinference-instrumentation-openai` pour les appels de modèles | OpenInference `LLM`, `TOOL`, `AGENT`, `CHAIN` | appels de modèles et d'outils avec empreintes ; agent tiré de `graph.node.id` (le rôle de l'agent) | pas d'identifiant d'appel d'outil ; la télémétrie propre à CrewAI part chez CrewAI, pas vers OpenTelemetry |
| OpenAI Agents SDK 0.29 | `openinference-instrumentation-openai-agents` 2.9.4 (le processeur de traces du SDK relayé vers OpenTelemetry) | OpenInference `LLM` (API Responses), `TOOL`, `AGENT`, `CHAIN` | appels de modèles et d'outils avec empreintes ; agent tiré de `agent.name` | pas d'identifiant d'appel d'outil |
| Strands Agents 1.70 | natif : `StrandsTelemetry().setup_otlp_exporter()` | GenAI `invoke_agent`, `execute_event_loop_cycle`, `chat`, `execute_tool` ; contenu dans les événements des spans (par défaut) ou sur les spans (`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`) | appels de modèles et d'outils avec empreintes, identifiants d'appels d'outils, agent tiré de `gen_ai.agent.name` | `provider` vaut `strands-agents` et non le fournisseur du modèle ; ni identifiant ni modèle de réponse ; l'`agent_id` donné à `Agent` n'est pas exporté |
| Microsoft Agent Framework 1.29 | natif : `configure_otel_providers(enable_sensitive_data=True)` | GenAI `invoke_agent`, `chat`, `execute_tool` (semconv 1.37+) | appels de modèles et d'outils avec empreintes, identifiants d'appels d'outils et de réponses, agent tiré de `gen_ai.agent.id` et `gen_ai.agent.name` | aucune constatée |

Codex CLI ne suit aucune de ces conventions : le récepteur a une table à part pour les appels d'outils de Codex, lus dans ses traces et ses événements de journal (capturés avec Codex 0.170.0 et 0.179.0, `gateway/tests/otlp_codex.rs`) ; voir le [guide Codex CLI](/fr/guides/codex/#opentelemetry). Gemini CLI a aussi sa propre table, pour ses spans `llm_call` et `tool_call` d'outils intégrés ; voir le [guide Gemini CLI](/fr/guides/gemini-cli/#opentelemetry). Bifrost suit les conventions GenAI et ajoute ses clés virtuelles et le nom de ses serveurs MCP, que le récepteur lit ; voir le [guide Bifrost](/fr/guides/bifrost/).

`opentelemetry-instrumentation-openai-v2` 2.4b0 exige `opentelemetry-util-genai` en version inférieure à 1.0 : les versions suivantes ont supprimé un module qu'il importe.

## Comportement en cas de panne

L'exportateur tourne en arrière-plan de votre application : une passerelle arrêtée, lente ou qui refuse le jeton ne casse ni ne bloque jamais vos appels. Le SDK OpenTelemetry abandonne le lot après son délai (`OTEL_EXPORTER_OTLP_TRACES_TIMEOUT`, 10 secondes par défaut). La passerelle répond `429` avec `Retry-After` au-delà du budget de spans et `503` quand elle ne peut pas enregistrer, pour que les exportateurs réessaient ; elle répond `400` à une requête mal formée, `413` à une requête trop grosse et `415` à un autre encodage ou une autre compression. Les spans dont l'identifiant de trace ou de span est invalide sont comptés dans `rejected_spans` et le reste de la requête est enregistré. En gRPC, les mêmes cas donnent `UNAUTHENTICATED`, `INVALID_ARGUMENT` et `UNAVAILABLE`.

## Limites

- Les spans sont rapportés après coup, quand ils se terminent. La passerelle enregistre ce que l'application rapporte, signé à l'arrivée : l'application peut omettre des spans. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur, faites passer les appels de modèles par le proxy LLM de la passerelle, comme le fait le test de bout en bout.
- **L'échantillonnage donne des preuves incomplètes.** Un span écarté par l'échantillonnage n'est jamais exporté. Utilisez `parentbased_always_on` (ou aucun échantillonnage) pour les traces qui contiennent des spans GenAI, et évitez l'échantillonnage en queue (tail sampling) devant la passerelle.
- Les exportateurs envoient les enfants avant leurs parents. Quand un span `invoke_agent` arrive dans un export postérieur à celui de ses enfants, ceux-ci sont nommés d'après `service.name`. Faites tenir une exécution d'agent dans un seul export (le délai par défaut entre deux lots est de 5 secondes) ou placez `gen_ai.agent.name` sur les spans enfants.
- Le contenu envoyé en événements de logs n'est rattaché qu'aux spans du même jeton, et seulement si les enregistrements arrivent avant le span ou moins de `otlp.logs_wait_ms` après lui. Les spans d'un jeton ne commencent à attendre qu'une fois que ce jeton a envoyé des logs GenAI : exportez les logs au moins aussi souvent que les traces (c'est le cas des réglages par défaut des SDK). Un span mis en attente a déjà reçu sa réponse : si l'enregistrement échoue ensuite, l'exportateur ne peut pas réessayer (l'échec est compté et journalisé).
- Le contenu stocké ailleurs et référencé par une URI (attributs `*_ref`) n'est ni récupéré ni haché.
