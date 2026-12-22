---
title: Vercel AI SDK
description: Enregistrer chaque appel de modèle et chaque exécution d'outil d'une application Vercel AI SDK, avec un middleware ou avec la télémétrie OpenTelemetry de l'AI SDK.
---

Le connecteur `@undenia/ai-sdk` se branche sur le [Vercel AI SDK](https://github.com/vercel/ai) (`ai`). Son middleware de modèle de langage transforme chaque appel de modèle en un événement `llm.request` et un événement `llm.response`, et son enveloppe d'outils transforme chaque exécution d'outil en un événement `mcp.call` et un événement `mcp.result`. Les événements partent vers le capteur local ou vers `undenia-gateway`, qui les chaînent et les signent. Seuls des hash des prompts, des réponses, des entrées et des sorties d'outils sortent de votre application.

## Installation

```bash
npm install @undenia/ai-sdk
```

AI SDK 5, 6 ou 7 (testés : 5.0.0, 6.0.352, 7.1.18, plus la dernière version chaque semaine). Node.js 22 ou plus récent, ou un runtime edge (voir plus bas).

## Appels de modèle et outils

```ts
import { openai } from "@ai-sdk/openai";
import { generateText, stepCountIs, wrapLanguageModel } from "ai";
import { undeniaMiddleware, withUndenia } from "@undenia/ai-sdk";

const model = wrapLanguageModel({
  model: openai("gpt-4o"),
  middleware: undeniaMiddleware({ agentId: "support-bot" }),
});

const { text } = await generateText({
  model,
  tools: withUndenia({ lookupInvoice }, { agentId: "support-bot" }),
  stopWhen: stepCountIs(5),
  prompt,
});
```

`streamText`, `generateObject`, `streamObject` et `ToolLoopAgent` fonctionnent de la même façon : ils appellent tous le modèle enveloppé. Une réponse en streaming est enregistrée à la fin du flux, avec le hash de la réponse reconstituée, qui est le même que celui de la même réponse générée sans streaming. Pour envelopper tous les modèles d'un fournisseur, utilisez `wrapProvider({ provider, languageModelMiddleware: undeniaMiddleware() })`.

Par défaut, les événements partent vers le capteur local. Pour les envoyer à la passerelle :

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com
export UNDENIA_TOKEN=$(undenia-gateway token --config gateway.yaml --agent web-app-1 --name "Invoice web app" --ttl 28800)
```

`UNDENIA_CA_FILE` désigne une autorité de certification privée. Pour vos propres réglages, créez un enregistreur : `const undenia = createUndenia({ endpoint, token, defaultAgentId, onError })`, puis `undenia.middleware()` et `undenia.tools(...)`.

| Événement Undenia | Quand | Ce qui est enregistré |
| --- | --- | --- |
| `llm.request` | avant l'appel du modèle | `provider` (`openai.chat`), `model`, `request_id`, `stream`, `body_sha256` des options d'appel (prompt, outils, réglages) |
| `llm.response` | à la fin de l'appel | `tokens_in`, `tokens_out`, `finish_reason`, `response_id`, `response_model`, `tool_call_ids`, `duration_ms`, `body_sha256` de la réponse ; `error`, `status_code` en cas d'échec |
| `mcp.call` | avant l'exécution d'un outil | `server` (`ai-sdk:local`), `tool`, `call_id` (l'identifiant d'appel d'outil de l'AI SDK), `args_sha256` |
| `mcp.result` | quand l'outil renvoie un résultat ou lève une erreur | `result_sha256`, `duration_ms` ; `error` s'il a échoué |

Les `tool_call_ids` de `llm.response` sont les `call_id` des événements `mcp.call` qui suivent : ils relient la décision du modèle à l'exécution de l'outil. Pour les outils fournis par un client MCP, indiquez le nom du serveur : `withUndenia(await mcpClient.tools(), { server: "billing-mcp" })`. Les outils exécutés par le fournisseur (recherche web faite par le fournisseur) n'ont pas d'`execute` : ils sont laissés tels quels, et leurs résultats font partie du hash de la réponse.

## Serverless et runtimes edge

Sur Vercel Edge Functions, dans les routes edge de Next.js et sur Cloudflare Workers, le paquet choisit lui-même sa version edge (conditions d'export `edge-light` et `workerd` ; `@undenia/ai-sdk/edge` explicitement). Il envoie à la passerelle en HTTPS avec `fetch` : il n'y a pas de capteur local à cet endroit. Définissez `UNDENIA_ENDPOINT` et `UNDENIA_TOKEN`, ou passez `endpoint` et `token` à `createUndenia`.

Les plateformes serverless peuvent geler la fonction dès que la réponse est envoyée. Videz la file avant de répondre, ou confiez-le à la plateforme :

```ts
import { after } from "next/server";
import { flushUndenia } from "@undenia/ai-sdk";

after(() => flushUndenia());       // Next.js
ctx.waitUntil(undenia.flush());    // Cloudflare Workers
```

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement au processus de l'application ou à son jeton de passerelle. Le connecteur enregistre aussi l'agent qu'il revendique, dans `declared_agent_id` : d'abord `providerOptions: { undenia: { agentId } }` d'un appel, puis l'option `agentId` de `undeniaMiddleware` / `withUndenia`, sinon `ai-sdk`.

## OpenTelemetry à la place du middleware

L'AI SDK sait exporter ses propres spans, et `undenia-gateway` les transforme en ces mêmes événements, sans aucun paquet Undenia (voir [OpenTelemetry](/fr/guides/otel/)). Avec l'AI SDK 7 :

```ts
import { LegacyOpenTelemetry } from "@ai-sdk/otel";

await generateText({ model, tools, prompt, telemetry: { functionId: "support-bot", integrations: [new LegacyOpenTelemetry({ tracer })] } });
```

avec un exporteur OTLP/HTTP qui pointe vers la passerelle :

```bash
export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://gateway.example.com/v1/otlp/traces
export OTEL_EXPORTER_OTLP_TRACES_HEADERS="Authorization=Bearer%20$UNDENIA_TOKEN"
```

Avec l'AI SDK 5 ou 6, utilisez `experimental_telemetry: { isEnabled: true, functionId: "support-bot" }` et un fournisseur de traces enregistré. `functionId` devient le `declared_agent_id`. La différence : sur ce chemin, l'AI SDK place par défaut les prompts et les réponses dans les spans ; ils voyagent donc jusqu'à la passerelle, qui les réduit en hash à la réception et ne les stocke jamais. Réglez `recordInputs: false` et `recordOutputs: false` pour les garder dans votre processus (les hash portent alors sur un contenu vide). Le middleware calcule les hash dans votre processus, fonctionne avec le capteur local et sur les runtimes edge, et relie les appels d'outils aux appels de modèle par leur identifiant.

## Ce qui sort de votre application

Les noms du fournisseur et du modèle, l'identifiant de requête, les nombres de tokens, la raison de fin, l'identifiant de réponse, les noms d'outils et les identifiants d'appels d'outils, les durées, les noms de classes d'erreur et les codes HTTP, et des hash SHA-256 des options d'appel, de la réponse, des entrées et sorties d'outils et des messages d'erreur. Jamais un prompt, un prompt système, une définition d'outil, une réponse, une entrée ou une sortie d'outil, un message d'erreur, ni les en-têtes HTTP de l'appel.

## Pannes et mode strict

Une panne d'Undenia ne casse ni ne ralentit jamais votre application : les événements passent par une file bornée, les erreurs sont comptées (`undenia.stats`) et transmises à `onError`, et les erreurs du modèle et des outils arrivent telles quelles dans votre code. Les événements qui n'ont pas pu être envoyés sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`). Un mode strict, qui refuse un appel qu'Undenia n'a pas pu enregistrer, est prévu.

## Installation la plus solide

Le connecteur fait de l'application un témoin : quelqu'un qui la contrôle pourrait retirer le middleware. Pour enregistrer aussi ce qui est réellement parti vers le fournisseur du modèle, signé par construction, faites pointer la `baseURL` du fournisseur vers `undenia-gateway`, avec le jeton de passerelle de l'agent comme clé d'API (`createOpenAI({ baseURL: "https://gateway.example.com/openai/v1", apiKey: process.env.UNDENIA_TOKEN })`), et faites tourner le capteur local quand c'est possible.

## Limites

- Les modèles d'image, d'embedding, de synthèse vocale et de transcription ne sont pas enregistrés par le middleware (seuls les modèles de langage le sont).
- Un outil exécuté hors de l'AI SDK, ou un modèle appelé sans passer par le modèle enveloppé, n'est pas vu.
- Avec l'AI SDK 5 et 6, `streamText` exécute les outils pendant que le flux de l'étape est encore ouvert : `mcp.call` peut arriver avant le `llm.response` de cette étape. Reliez-les par `tool_call_ids`, pas par l'ordre.
- Une réponse en streaming de plus de 32 Mio (`maxStreamBytes`) est enregistrée avec `response_too_large` au lieu de son hash.
