// SPDX-License-Identifier: Apache-2.0
import { render, type RenderOptions } from '@testing-library/react';
import axe from 'axe-core';
import type { ReactElement, ReactNode } from 'react';
import { UndeniaIntlProvider, type Locale } from '../src/i18n';
import { ToastProvider } from '../src/components/Toast';

export function renderWithIntl(ui: ReactElement, locale: Locale = 'en', options?: RenderOptions) {
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <UndeniaIntlProvider locale={locale} timeZone="UTC">
      <ToastProvider>{children}</ToastProvider>
    </UndeniaIntlProvider>
  );
  return render(ui, { wrapper: Wrapper, ...options });
}

/** Runs axe on a container and returns the violations, formatted for assertions. */
export async function axeViolations(container: Element): Promise<string[]> {
  const results = await axe.run(container, {
    // Colour contrast needs real layout; it is covered by test/tokens.test.ts.
    rules: { 'color-contrast': { enabled: false } },
  });
  return results.violations.map((v) => `${v.id}: ${v.help} (${v.nodes.map((n) => n.target.join(' ')).join(', ')})`);
}
