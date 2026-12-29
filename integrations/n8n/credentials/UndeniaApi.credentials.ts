// SPDX-License-Identifier: Apache-2.0
/**
 * Undenia credential: the gateway URL and a gateway token (one token per n8n
 * instance or per team; it is the identity the gateway attributes events to).
 * The test sends an empty batch to `POST /v1/declared`: 202 when the token is
 * valid, 401 otherwise.
 */
import type { IAuthenticateGeneric, ICredentialTestRequest, ICredentialType, INodeProperties } from "n8n-workflow";

export class UndeniaApi implements ICredentialType {
  name = "undeniaApi";

  displayName = "Undenia Gateway API";

  icon = { light: "file:../nodes/Undenia/undenia.svg", dark: "file:../nodes/Undenia/undenia.dark.svg" } as const;

  documentationUrl = "https://docs.undenia.com/guides/n8n/";

  properties: INodeProperties[] = [
    {
      displayName: "Gateway URL",
      name: "url",
      type: "string",
      default: "",
      required: true,
      placeholder: "https://undenia-gateway.internal:8787",
      description: "Base URL of undenia-gateway. Use https, or http only on a private network.",
    },
    {
      displayName: "Gateway Token",
      name: "token",
      type: "string",
      typeOptions: { password: true },
      default: "",
      required: true,
      description: "Token made with `undenia-gateway token --agent <id>`",
    },
    {
      displayName: "Ignore SSL Issues (Insecure)",
      name: "ignoreSslIssues",
      type: "boolean",
      default: false,
      description: "Whether to accept a gateway certificate that cannot be verified. Prefer a trusted CA (NODE_EXTRA_CA_CERTS).",
    },
  ];

  authenticate: IAuthenticateGeneric = {
    type: "generic",
    properties: { headers: { Authorization: "=Bearer {{$credentials.token}}" } },
  };

  test: ICredentialTestRequest = {
    request: {
      baseURL: '={{ $credentials.url.replace(new RegExp("/+$"), "") }}',
      url: "/v1/declared",
      method: "POST",
      body: { events: [] },
      json: true,
      skipSslCertificateValidation: "={{ $credentials.ignoreSslIssues }}",
    },
  };
}
