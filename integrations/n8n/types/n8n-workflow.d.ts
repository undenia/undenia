// SPDX-License-Identifier: Apache-2.0
/**
 * The subset of `n8n-workflow` this package uses, declared here so that the
 * package builds without installing `n8n-workflow` (fair-code, Sustainable
 * Use License, kept out of our lock file). At run time n8n provides the real
 * module (`peerDependencies: { "n8n-workflow": "*" }`); the integration tests
 * run the built node inside a real n8n.
 */
declare module "n8n-workflow" {
  export type IDataObject = Record<string, unknown>;

  export interface INodeExecutionData {
    json: IDataObject;
    pairedItem?: { item: number; input?: number } | undefined;
    error?: unknown;
  }

  export interface INode {
    id: string;
    name: string;
    type: string;
    typeVersion: number;
  }

  export interface IHttpRequestOptions {
    url: string;
    method?: "GET" | "POST";
    headers?: Record<string, string>;
    body?: unknown;
    json?: boolean;
    timeout?: number;
    skipSslCertificateValidation?: boolean;
    returnFullResponse?: boolean;
    ignoreHttpStatusErrors?: boolean;
  }

  export interface IN8nHttpFullResponse {
    body: unknown;
    statusCode: number;
    headers: Record<string, unknown>;
  }

  export interface Logger {
    warn(message: string, meta?: object): void;
    debug(message: string, meta?: object): void;
  }

  export interface IExecuteFunctions {
    getInputData(): INodeExecutionData[];
    getNodeParameter(name: string, itemIndex: number, fallback?: unknown): unknown;
    getNode(): INode;
    getWorkflow(): { id?: string | undefined; name?: string | undefined; active: boolean };
    getExecutionId(): string;
    getCredentials(type: string, itemIndex?: number): Promise<IDataObject>;
    continueOnFail(): boolean;
    logger: Logger;
    helpers: {
      httpRequestWithAuthentication(credentialsType: string, requestOptions: IHttpRequestOptions): Promise<unknown>;
    };
  }

  export const NodeConnectionTypes: { readonly Main: "main" };
  export type NodeConnectionType = "main";

  export interface INodePropertyOptions {
    name: string;
    value: string | number | boolean;
    description?: string;
    action?: string;
  }

  export interface INodeProperties {
    displayName: string;
    name: string;
    type: "string" | "number" | "boolean" | "options" | "collection" | "json" | "notice" | "hidden";
    default: unknown;
    description?: string;
    hint?: string;
    placeholder?: string;
    required?: boolean;
    noDataExpression?: boolean;
    options?: (INodePropertyOptions | INodeProperties)[];
    displayOptions?: { show?: Record<string, unknown[]>; hide?: Record<string, unknown[]> };
    typeOptions?: Record<string, unknown>;
  }

  export interface INodeTypeDescription {
    displayName: string;
    name: string;
    icon: string | { light: string; dark: string };
    group: string[];
    version: number | number[];
    subtitle?: string;
    description: string;
    defaults: { name: string };
    inputs: NodeConnectionType[];
    outputs: NodeConnectionType[];
    usableAsTool?: boolean;
    credentials?: { name: string; required?: boolean }[];
    properties: INodeProperties[];
  }

  export interface INodeType {
    description: INodeTypeDescription;
    execute?(this: IExecuteFunctions): Promise<INodeExecutionData[][]>;
  }

  export interface IAuthenticateGeneric {
    type: "generic";
    properties: { headers?: Record<string, string> };
  }

  export interface ICredentialTestRequest {
    request: {
      baseURL?: string;
      url: string;
      method?: "GET" | "POST";
      body?: unknown;
      json?: boolean;
      skipSslCertificateValidation?: string | boolean;
    };
  }

  export interface ICredentialType {
    name: string;
    displayName: string;
    icon?: string | { light: string; dark: string };
    documentationUrl?: string;
    properties: INodeProperties[];
    authenticate?: IAuthenticateGeneric;
    test?: ICredentialTestRequest;
  }

  export class NodeOperationError extends Error {
    constructor(node: INode, error: Error | string, options?: { itemIndex?: number; description?: string });
  }
}
