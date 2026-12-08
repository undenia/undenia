// SPDX-License-Identifier: Apache-2.0
import { useId } from 'react';

/** Stable DOM id, optionally overridden by the caller. */
export function useStableId(explicit?: string): string {
  const generated = useId();
  return explicit ?? `ud${generated.replace(/[^a-zA-Z0-9_-]/g, '')}`;
}
