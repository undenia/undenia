// SPDX-License-Identifier: Apache-2.0
// Writes credentials.json (OpenAI through the gateway, Undenia) and
// workflow.json (the template, with a fixed id) for the CI run of the
// Docker Compose example. The token comes from .env (UNDENIA_TOKEN).
import { readFileSync, writeFileSync } from "node:fs";

const token = process.env.UNDENIA_TOKEN;
if (!token) throw new Error("UNDENIA_TOKEN is not set");
const credentials = [
  { id: "UndExampleOpenAI", name: "OpenAI through Undenia gateway", type: "openAiApi", data: { apiKey: token, url: "http://gateway:8787/openai/v1" } },
  { id: "UndExampleUndenia", name: "Undenia gateway", type: "undeniaApi", data: { url: "http://gateway:8787", token, ignoreSslIssues: false } },
];
writeFileSync("credentials.json", JSON.stringify(credentials), { mode: 0o644 });
const workflow = JSON.parse(readFileSync("../workflow-template.json", "utf8"));
writeFileSync("workflow.json", JSON.stringify({ ...workflow, id: "UndExampleRefund1", active: false }), { mode: 0o644 });
