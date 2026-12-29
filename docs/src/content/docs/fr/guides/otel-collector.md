---
title: OpenTelemetry Collector
description: Envoyer à Undenia les spans GenAI de tous vos services depuis l'OpenTelemetry Collector que vous utilisez déjà, avec un fichier de configuration de plus.
---

Si vos services envoient déjà leurs traces à un [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/), vous pouvez ajouter Undenia comme une destination de plus, sans toucher au code des applications. Un fichier de configuration ajoute un pipeline qui ne garde que les spans lus par [`undenia-gateway`](https://github.com/undenia/undenia/tree/main/gateway) (appels de modèle, appels d'outils, spans d'agent) et les envoie avec l'exportateur standard `otlphttp` du Collector. La passerelle transforme chaque appel de modèle en un événement `llm.request` et un événement `llm.response`, et chaque appel d'outil en un événement `mcp.call` et un événement `mcp.result`, chaînés et signés avec sa propre clé, comme le décrit le [guide OpenTelemetry](/fr/guides/otel/). Les prompts, les réponses, les arguments et les résultats d'outils sont réduits à des hash SHA-256 dès leur arrivée.

Testé avec l'`otelcol-contrib` officiel 0.146.1 (plus ancienne version prise en charge), 0.167.0 et la dernière version publiée, chaque semaine, en binaire, avec l'image officielle et avec le chart Helm.

## Installation

Il faut un `undenia-gateway` en service et un jeton de passerelle pour le Collector (un jeton par Collector) :

```bash
undenia-gateway token --config gateway.yaml --agent otel-collector-prod --ttl 2592000
```

Téléchargez [`undenia.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/undenia.yaml) et chargez-le à côté de votre propre configuration. Le Collector fusionne les fichiers ; celui-ci ne fait qu'ajouter des composants et un pipeline `traces/undenia` alimenté par votre récepteur `otlp` :

```bash
export UNDENIA_ENDPOINT=https://undenia-gateway.internal:8787
export UNDENIA_TOKEN=<jeton de passerelle>
otelcol-contrib --config votre-config.yaml --config undenia.yaml
```

C'est tout. Vos applications continuent d'exporter vers le Collector comme avant, et votre backend de traces continue de recevoir tous les spans.

Pas encore de Collector ? [`standalone.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/standalone.yaml) ouvre OTLP sur les ports 4317 (gRPC) et 4318 (HTTP) : lancez `otelcol-contrib --config standalone.yaml --config undenia.yaml`, ou l'[exemple Docker Compose](https://github.com/undenia/undenia/tree/main/integrations/otel-collector/examples/compose), et faites-y pointer vos applications avec `OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector>:4318`.

## Contenu du fichier

```yaml
processors:
  filter/undenia:            # écarte les spans que la passerelle ne lit pas
    error_mode: ignore
    trace_conditions:
      - >-
        span.attributes["gen_ai.operation.name"] == nil and
        span.attributes["gen_ai.provider.name"] == nil and
        span.attributes["gen_ai.system"] == nil and
        span.attributes["llm.request.type"] == nil and
        span.attributes["gen_ai.agent.id"] == nil and
        span.attributes["gen_ai.agent.name"] == nil and
        span.attributes["gen_ai.tool.name"] == nil and
        span.attributes["traceloop.span.kind"] == nil and
        span.attributes["openinference.span.kind"] == nil and
        span.attributes["ai.operationId"] == nil
  batch/undenia:
    timeout: 5s
exporters:
  otlphttp/undenia:
    traces_endpoint: ${env:UNDENIA_ENDPOINT}/v1/otlp/traces
    headers:
      Authorization: Bearer ${env:UNDENIA_TOKEN}
    compression: gzip
    sending_queue: { enabled: true, queue_size: 1000 }
    retry_on_failure: { enabled: true, max_elapsed_time: 1h }
service:
  pipelines:
    traces/undenia:
      receivers: [otlp]
      processors: [filter/undenia, batch/undenia]
      exporters: [otlphttp/undenia]
```

Le filtre garde les spans des trois conventions que lit la passerelle (OpenTelemetry GenAI et OpenLLMetry, OpenInference, Vercel AI SDK) ; les spans HTTP, de base de données et les autres ne partent jamais vers la passerelle. Le regroupement de 5 secondes place plus souvent un span d'agent et ses appels dans la même requête, ce qui permet à la passerelle de nommer l'agent de chaque appel.

Les Collectors antérieurs à 0.146 ne connaissent pas `trace_conditions` : utilisez à la place la forme dépréciée `traces: { span: [<même condition>] }`.

## Kubernetes (Helm)

[`helm/values.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/helm/values.yaml) ajoute le même pipeline au chart officiel, avec l'image contrib et le jeton lu dans un secret :

```bash
kubectl create secret generic undenia-collector --from-literal=token=<jeton de passerelle>
helm repo add open-telemetry https://open-telemetry.github.io/opentelemetry-helm-charts
helm upgrade --install otel-collector open-telemetry/opentelemetry-collector \
  -f vos-values.yaml -f undenia-values.yaml
```

Renseignez dans les values l'adresse de la passerelle à l'intérieur du cluster (`UNDENIA_ENDPOINT`). Si vos network policies ne laissent les pods joindre que le DNS et la passerelle, autorisez le Collector à joindre le port agents de la passerelle.

## Échantillonnage

Une preuve échantillonnée hors du flux est une preuve qui manque. Le pipeline Undenia n'échantillonne jamais, et c'est un pipeline à part : l'échantillonnage de votre propre pipeline `traces` ne le touche pas. Gardez l'échantillonnage en tête désactivé (ou `parentbased_always_on`) dans les applications pour les traces qui contiennent des spans GenAI, car le Collector ne voit jamais les spans que les applications ont écartés.

Si vous faites du tail sampling sur votre propre pipeline, ajoutez une politique qui garde toute trace contenant un span GenAI, pour que votre backend et Undenia montrent les mêmes appels :

```yaml
- name: keep-every-trace-with-genai-spans
  type: ottl_condition
  ottl_condition:
    error_mode: ignore
    span:
      - span.attributes["gen_ai.operation.name"] != nil
      - span.attributes["gen_ai.provider.name"] != nil
      - span.attributes["gen_ai.system"] != nil
      - span.attributes["llm.request.type"] != nil
      - span.attributes["gen_ai.agent.id"] != nil
      - span.attributes["gen_ai.agent.name"] != nil
      - span.attributes["gen_ai.tool.name"] != nil
      - span.attributes["traceloop.span.kind"] != nil
      - span.attributes["openinference.span.kind"] != nil
      - span.attributes["ai.operationId"] != nil
```

## Traces entières

La passerelle nomme l'agent d'un appel d'après le span d'agent le plus proche au-dessus de lui dans la même requête. Avec le filtre par span, un span à vous placé entre l'agent et l'appel (une étape « plan » ou « step » sans attribut GenAI) est écarté, et cet appel est alors nommé d'après `service.name`. Pour garder ces spans, chargez la surcouche [`undenia-whole-traces.yaml`](https://github.com/undenia/undenia/blob/main/integrations/otel-collector/config/undenia-whole-traces.yaml) après `undenia.yaml` :

```bash
otelcol-contrib --config votre-config.yaml --config undenia.yaml --config undenia-whole-traces.yaml
```

Elle remplace le filtre par un processeur de tail sampling qui garde toute trace contenant un span GenAI et retient chaque trace 10 secondes. Le prix : de la mémoire dans le Collector et davantage de spans envoyés à la passerelle, qui ne lit que ceux qu'elle sait traduire.

## Ce qui est enregistré

Ce que décrit le [guide OpenTelemetry](/fr/guides/otel/) : les appels de modèle, les appels d'outils et leur issue, les tokens, les modèles, les hash du contenu, l'agent nommé par les spans (`declared_agent_id`). `via` porte le `service.name` et le `service.version` de l'application, pas ceux du Collector. Chaque événement est attribué à l'agent du jeton de passerelle du Collector.

## Ce qui sort du Collector

- Seulement les spans que garde le filtre, vers la passerelle, en OTLP/HTTP (protobuf, gzip). Le contenu capturé par vos instrumentations voyage avec eux, comme il voyagerait vers votre backend de traces ; la passerelle le hache à l'arrivée et ne le stocke, ne le journalise ni ne le recopie jamais. Pour garder tout le contenu dans votre réseau, réglez `otlp.content: reject` sur la passerelle et laissez la capture du contenu désactivée, ou supprimez les attributs de contenu avec un processeur `transform` dans le pipeline Undenia (les événements portent alors `body_missing`).
- Le jeton voyage dans l'en-tête `Authorization`, jamais dans l'URL. Le Collector traite les valeurs d'en-têtes comme des secrets : elles apparaissent en `[REDACTED]` dans `print-config` et jamais dans ses journaux. Utilisez `https` pour `UNDENIA_ENDPOINT` hors d'un réseau de confiance.
- Aucun des fichiers fournis n'utilise l'exportateur `debug`, qui affiche le contenu des spans en verbosité `detailed`.

## Le modèle de confiance, en clair

Le Collector transmet ce que vos applications déclarent. La passerelle signe ce qu'elle reçoit, avec l'heure de réception, et l'attribue au jeton du Collector ; elle garde l'agent nommé par vos spans comme une déclaration (`declared_agent_id`). Quelqu'un qui contrôle une application ou le Collector peut omettre des spans, mais ne peut ni modifier ni supprimer les événements déjà chaînés. Pour une preuve qui ne dépend pas de ce que déclarent les applications, faites aussi passer leurs appels de modèle par le proxy LLM de la passerelle.

## Empêcher le contournement

Les spans décrivent des appels ; ils n'empêchent pas les appels qui s'en passent. Gardez les clés des fournisseurs hors des machines des applications et bloquez la sortie directe vers les fournisseurs, pour que les appels de modèle passent aussi par le proxy de la passerelle, comme le décrit la section [Prevent bypass](https://github.com/undenia/undenia/tree/main/gateway#prevent-bypass) de la passerelle. Distribuez la configuration du Collector de façon centralisée (values Helm, gestion de configuration) pour que le pipeline Undenia ne puisse pas être retiré sur une machine sans que cela se voie : un Collector qui cesse d'envoyer apparaît comme un trou dans les événements de son jeton.

## Comportement en cas de panne

Undenia n'ajoute rien côté application. Dans le Collector, le pipeline Undenia est à part : une passerelle arrêtée, lente ou qui refuse le jeton ne ralentit ni le récepteur ni vos propres pipelines. Les spans attendent dans une file en mémoire bornée et sont renvoyés pendant une heure au plus (les réponses `429` et `503` de la passerelle portent `Retry-After`) ; quand la file est pleine, les nouveaux lots Undenia sont écartés et journalisés, sans jamais bloquer. Un jeton refusé (`401`) n'est pas renvoyé : cherchez les erreurs `otlphttp/undenia` dans les journaux du Collector. Pour garder la file d'attente à travers les redémarrages du Collector, ajoutez une extension `file_storage` et réglez `sending_queue.storage` sur `otlphttp/undenia`.

## Limites

- La passerelle n'accepte OTLP qu'en HTTP : le Collector utilise `otlphttp`, pas l'exportateur gRPC `otlp`. Vos applications peuvent toujours envoyer en gRPC au Collector.
- Les spans sont rapportés après coup ; la passerelle enregistre ce que déclarent les applications, au moment où elle le reçoit.
- Le contenu que des instrumentations envoient sous forme d'événements de log, et non sur les spans, n'est pas lu.
- Avec le filtre par span, les appels situés sous un span non GenAI sont nommés d'après `service.name` (voir Traces entières).
- Un redémarrage du Collector perd la file en mémoire, sauf si vous configurez un stockage persistant.
