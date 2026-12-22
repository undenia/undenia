---
title: Mastra
description: Enregistrer chaque appel de modèle et chaque appel d'outil de vos agents et workflows Mastra.
---

Le paquet `@undenia/mastra` est un exportateur d'observabilité pour [Mastra](https://mastra.ai). Chaque appel de modèle d'un agent devient un événement `llm.request` et un événement `llm.response` ; chaque appel d'outil (outil Mastra, outil MCP, outil exécuté par le fournisseur) devient un événement `mcp.call` et un événement `mcp.result`. Les événements vont au capteur local ou à `undenia-gateway`, qui les chaînent et les signent. Seules les empreintes des prompts, des réponses, des arguments et des résultats d'outils quittent votre processus.

## Installation

```bash
npm install @undenia/mastra @mastra/observability
```

Mastra 1.0 ou plus récent (`@mastra/core` et `@mastra/observability` 1.x), Node.js 22 ou plus récent.

```ts
import { Mastra } from "@mastra/core";
import { Observability } from "@mastra/observability";
import { UndeniaExporter } from "@undenia/mastra";

export const mastra = new Mastra({
  agents: { weatherAgent },
  workflows: { weatherWorkflow },
  observability: new Observability({
    configs: {
      undenia: { serviceName: "my-app", exporters: [new UndeniaExporter()] },
    },
  }),
});
```

```bash
export UNDENIA_ENDPOINT=https://gateway.example.com   # ou unix:///run/undenia/sdk.sock (par défaut)
export UNDENIA_TOKEN=<jeton de la passerelle>
```

Vous pouvez garder vos autres exportateurs (Mastra Studio, Langfuse, OpenTelemetry…) dans la même liste `exporters`. Dans un script de courte durée ou une fonction serverless, appelez `await mastra.shutdown()` (ou `await exporter.flush()`) avant la fin du processus, comme pour tout exportateur Mastra.

## Ce qui est enregistré

| Mastra | Undenia |
| --- | --- |
| Chaque appel au fournisseur du modèle (span `model_inference` ; `model_step` sur les versions de Mastra qui ne l'ont pas) | `llm.request` + `llm.response` : fournisseur, modèle, nombre de jetons, raison de fin, empreintes du prompt et de la réponse |
| Outil Mastra (`createTool`) | `mcp.call` + `mcp.result` avec `server: "mastra:local"` |
| Outil MCP (`@mastra/mcp`) | `mcp.call` + `mcp.result` avec le nom du serveur MCP |
| Outil exécuté par le fournisseur (recherche web, exécution de code) | `mcp.call` + `mcp.result` avec `server: "mastra:provider"` |
| Workflow et étape | `workflow` et `step` sur les événements des appels faits à l'intérieur |

Un appel en échec est enregistré avec `error` (la classe de l'erreur, par exemple `AI_APICallError`, jamais son message). Un appel dont vous avez masqué le contenu avec `tracingOptions: { hideInput: true, hideOutput: true }` est enregistré avec `content_withheld: true`.

## Appels de modèle via la passerelle

L'exportateur enregistre ce que Mastra a vu. Pour enregistrer aussi ce qui est réellement parti chez le fournisseur, signé par la passerelle avec sa propre clé, faites pointer le modèle vers `undenia-gateway`, avec le jeton de la passerelle comme clé d'API. La clé du fournisseur n'arrive alors jamais jusqu'à l'application.

```ts
new Agent({
  id: "weather-agent",
  name: "Weather Agent",
  instructions: "…",
  model: { id: "openai/gpt-4o-mini", url: "https://gateway.example.com/openai/v1", apiKey: process.env.UNDENIA_TOKEN },
});
```

## Quel agent est enregistré

La passerelle ou le capteur attribue chaque événement à votre processus ou à son jeton de passerelle. L'exportateur enregistre aussi l'agent Mastra à l'origine de l'appel (son `id`, et son `name` comme nom affiché) dans `declared_agent_id`. Un outil appelé directement par une étape de workflow est enregistré sous l'id du workflow. Changez l'ordre avec `agentFrom: ["workflow", "agent"]`, et la valeur de repli avec `defaultAgentId` (par défaut `mastra`).

## Pannes

Une panne d'Undenia ne casse ni ne ralentit jamais Mastra. Mastra n'attend pas ses exportateurs, l'exportateur intercepte toutes ses erreurs et les compte (`exporter.stats`, et `onError` si vous en passez un), et les événements attendent dans une file bornée. Les événements qui n'ont pas pu être envoyés sont comptés, et ce nombre est chaîné dans les événements suivants (`connector_dropped`).

Il n'y a pas de mode strict : un exportateur reçoit les spans pendant ou après l'appel, il ne peut donc pas refuser un appel. Pour être sûr que chaque appel de modèle est enregistré, faites passer les modèles par `undenia-gateway` comme ci-dessus.

## Ce qui quitte votre processus

L'id et le nom de l'agent, les ids du workflow et de l'étape, les noms de l'outil et du serveur MCP, les noms du modèle et du fournisseur, les ids de span et de trace, les horodatages, le nombre de jetons, la raison de fin, la classe de l'erreur, et les empreintes SHA-256 du prompt, de la réponse, des arguments et du résultat de l'outil. Jamais les instructions, un prompt, une réponse, un argument, un résultat, un message d'erreur, les `metadata` de Mastra ni le contexte de requête.

## OpenTelemetry à la place

L'exportateur OpenTelemetry de Mastra (`@mastra/otel-exporter`) peut aussi envoyer au [récepteur OTLP](/fr/guides/otel/) de la passerelle, qui réduit le contenu à des empreintes dès sa réception. Utilisez-le si vous ne pouvez pas ajouter de paquet à l'application. L'exportateur natif est préférable : avec OpenTelemetry, les prompts et les réponses voyagent en clair jusqu'à la passerelle (et à travers tout collecteur sur le chemin), et le workflow, l'étape et le serveur MCP sont perdus.

## Configuration la plus solide

L'exportateur fait de Mastra un témoin : quelqu'un qui contrôle l'application pourrait le retirer. Faites aussi passer les appels de modèle par `undenia-gateway`, et faites tourner le capteur local sur la machine, qui observe les processus et les fichiers de lui-même.

## Limites

- L'empreinte du prompt est celle du prompt tel que Mastra l'enregistre sur le span (une liste de messages où les appels d'outils précédents sont résumés), pas celle du corps HTTP : elle ne sera pas égale à l'empreinte que la passerelle enregistre pour le même appel.
- Les outils exécutés dans un client navigateur (spans `client_tool_call`) ne sont pas enregistrés : leur résultat n'est pas sur le span.
- Les empreintes d'un contenu court ou facile à deviner (une réponse oui/non, un petit nombre) peuvent être retrouvées en essayant des valeurs.
- Mastra 0.x n'est pas pris en charge.
