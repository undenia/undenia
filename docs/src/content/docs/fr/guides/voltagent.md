---
title: VoltAgent
description: Enregistrer chaque appel de modèle et chaque appel d'outil des agents VoltAgent en envoyant leurs spans OpenTelemetry à undenia-gateway.
---

[VoltAgent](https://voltagent.dev) appelle ses modèles avec l'AI SDK, dont la télémétrie décrit chaque appel de modèle et chaque appel d'outil avec des spans OpenTelemetry. Envoyez ces spans au [récepteur OpenTelemetry](/fr/guides/otel/) d'`undenia-gateway` : chaque appel de modèle devient un événement `llm.request` et un événement `llm.response`, chaque appel d'outil un `mcp.call` et un `mcp.result`, chaînés et signés par le gateway. Les prompts, les réponses, les arguments et les résultats d'outils sont réduits à des hash SHA-256 à leur arrivée au gateway.

Il n'y a aucun paquet Undenia à installer : vous copiez un fichier. Testé avec `@voltagent/core` 2.0.0 et 2.11.1.

## Configuration

Créez un jeton de gateway pour l'application (`undenia-gateway token --agent <id>`), puis :

```bash
npm install @opentelemetry/exporter-trace-otlp-proto @opentelemetry/resources @opentelemetry/sdk-trace-base
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20<jeton du gateway>"
export OTEL_EXPORTER_OTLP_TRACES_COMPRESSION=gzip
export OTEL_SERVICE_NAME=invoice-app   # nomme l'application
```

Copiez [`undenia.ts`](https://github.com/undenia/undenia/blob/main/integrations/voltagent/typescript/examples/undenia.ts) dans votre projet et créez vos agents avec `RecordedAgent` au lieu d'`Agent`. Les options sont les mêmes :

```ts
import { flush, RecordedAgent } from './undenia.ts'

const agent = new RecordedAgent({
  name: 'invoice_agent',
  instructions: 'Answer tersely.',
  model: openai('gpt-4.1-mini'),
  tools: [lookupInvoice],
})
```

Faites de même pour les sous-agents. Dans un script, appelez `await flush()` avant la fin du processus : il envoie les spans encore dans la file. Un exemple complet se trouve dans [`invoice-agent.ts`](https://github.com/undenia/undenia/blob/main/integrations/voltagent/typescript/examples/invoice-agent.ts).

L'observabilité propre à VoltAgent (console, VoltOps) ne change pas.

## Ce qui est enregistré

| Span de l'AI SDK | Événements Undenia |
| --- | --- |
| appel de modèle, en streaming ou non | `llm.request` + `llm.response` : modèle, fournisseur, nombre de tokens, hash de la requête et de la réponse |
| appel d'outil | `mcp.call` + `mcp.result` sur le serveur `<nom du service>:local` : outil, identifiant de l'appel, hash des arguments et du résultat |
| appel de modèle ou d'outil en échec | la même chose, avec `error`, jamais le message en clair |
| exécution d'un agent | aucun : contexte |

Quand un superviseur confie une tâche à un sous-agent, l'appel d'outil s'appelle `delegate_task`, et les appels du sous-agent sont enregistrés sous son nom.

## Quel agent est enregistré

Le gateway attribue chaque événement à son jeton. Le `name` de l'agent est conservé dans `declared_agent_id`.

## Contenu

Les spans transportent les prompts et les réponses en clair, sous TLS, jusqu'au gateway, qui les réduit à des hash et supprime le texte. Utilisez `https`, et placez le jeton dans l'en-tête, jamais dans l'URL. Si le contenu ne doit pas sortir du processus, ajoutez `recordInputs: false` et `recordOutputs: false` à côté d'`isEnabled` dans `undenia.ts` : les appels restent enregistrés, mais sans hash de leur contenu.

## Pannes d'Undenia

Les spans partent en arrière-plan. Un gateway lent, arrêté ou qui refuse le jeton ne ralentit pas les agents et ne les interrompt pas : des spans sont abandonnés quand la file est pleine.

## Limites

- Un agent créé avec `Agent` n'est pas enregistré, et rien ne vous en avertit.
- L'application déclare ses propres appels et pourrait en omettre. Pour enregistrer ce qui est vraiment parti vers le fournisseur, faites aussi passer les appels de modèle par le gateway (`baseURL` = `https://gateway.example.com/openai/v1`) et [empêchez le contournement](https://github.com/undenia/undenia/blob/main/gateway/README.md#prevent-bypass).
- L'AI SDK qualifie cette télémétrie d'expérimentale. Un test hebdomadaire vérifie la dernière version de VoltAgent.
- Un appel d'outil en échec ne porte pas le type de l'exception.
