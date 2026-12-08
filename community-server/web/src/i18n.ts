// SPDX-License-Identifier: Apache-2.0
import type { Locale, Messages } from '@undenia/ui';
import { useIntl } from 'react-intl';
import en from './messages/en.json';
import es from './messages/es.json';
import fr from './messages/fr.json';

/** Messages of this application, merged over the @undenia/ui catalogs. */
export const appMessages: Readonly<Record<Locale, Messages>> = { en, fr, es };

export type AppMessageId = keyof typeof en;

type Values = Record<string, string | number | boolean | Date | null | undefined>;

/** Typed lookup of application messages (only ids present in en.json compile). */
export function useAppT() {
  const intl = useIntl();
  return (id: AppMessageId, values?: Values): string => intl.formatMessage({ id }, values);
}

/** Formats a Unix time in milliseconds as a localized date and time. */
export function useFormatTime() {
  const intl = useIntl();
  return (ms: number | null | undefined): string =>
    ms === null || ms === undefined
      ? '—'
      : intl.formatDate(new Date(ms), { dateStyle: 'medium', timeStyle: 'medium' });
}
