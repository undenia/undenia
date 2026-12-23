// SPDX-License-Identifier: Apache-2.0
/** Stand-in for the parts of `n8n-workflow` the node uses (unit tests only). */
export const NodeConnectionTypes = { Main: "main" } as const;

export class NodeOperationError extends Error {
  override name = "NodeOperationError";
  readonly description: string | undefined;
  constructor(
    readonly node: { name: string },
    error: Error | string,
    options: { itemIndex?: number; description?: string } = {},
  ) {
    super(typeof error === "string" ? error : error.message);
    this.description = options.description;
  }
}
