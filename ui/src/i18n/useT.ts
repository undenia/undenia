// SPDX-License-Identifier: Apache-2.0
import { useIntl } from 'react-intl';
import type { MessageId } from './index';

type Values = Record<string, string | number | boolean | Date | null | undefined>;

/** Typed message lookup: only ids that exist in the English catalog compile. */
export function useT() {
  const intl = useIntl();
  return (id: MessageId, values?: Values): string => intl.formatMessage({ id }, values);
}
