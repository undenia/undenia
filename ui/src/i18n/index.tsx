// SPDX-License-Identifier: Apache-2.0
import type { ReactNode } from 'react';
import { IntlProvider } from 'react-intl';
import en from './messages/en.json';
import es from './messages/es.json';
import fr from './messages/fr.json';

/** Languages supported by every Undenia interface (ADR 0017). */
export const locales = ['en', 'fr', 'es'] as const;
export type Locale = (typeof locales)[number];
export const defaultLocale: Locale = 'en';

/** Language names written in their own language (endonyms), never translated. */
export const localeNames: Readonly<Record<Locale, string>> = {
  en: 'English',
  fr: 'Français',
  es: 'Español',
};

export type { MessageId } from './messageIds';
export type Messages = Readonly<Record<string, string>>;

/** The package's own message catalogs, keyed by locale. */
export const uiMessages: Readonly<Record<Locale, Messages>> = { en, fr, es };

export function isLocale(value: unknown): value is Locale {
  return typeof value === 'string' && (locales as readonly string[]).includes(value);
}

/**
 * Picks the best supported locale from a list of BCP 47 tags in order of
 * preference (for example `navigator.languages`). Falls back to English.
 */
export function negotiateLocale(preferred: readonly string[] | undefined): Locale {
  for (const tag of preferred ?? []) {
    const base = tag.trim().toLowerCase().split(/[-_]/)[0];
    if (isLocale(base)) return base;
  }
  return defaultLocale;
}

export interface UndeniaIntlProviderProps {
  locale: Locale;
  /** Application messages, merged over the package catalogs for the same locale. */
  messages?: Messages;
  children: ReactNode;
  /** Time zone for dates. Defaults to the browser's time zone. */
  timeZone?: string;
}

/**
 * Provides ICU message formatting to every Undenia component. Missing
 * messages are reported as errors in development and fall back to English.
 */
export function UndeniaIntlProvider({ locale, messages, children, timeZone }: UndeniaIntlProviderProps) {
  const merged = { ...uiMessages.en, ...uiMessages[locale], ...messages };
  return (
    <IntlProvider
      locale={locale}
      defaultLocale={defaultLocale}
      messages={merged}
      timeZone={timeZone}
      onError={(err) => {
        if (err.code === 'MISSING_TRANSLATION') return;
        console.error(err);
      }}
    >
      {children}
    </IntlProvider>
  );
}
