// SPDX-License-Identifier: Apache-2.0
import type { IntlShape } from 'react-intl';

const units: Array<[Intl.RelativeTimeFormatUnit, number]> = [
  ['year', 365 * 24 * 3600],
  ['month', 30 * 24 * 3600],
  ['week', 7 * 24 * 3600],
  ['day', 24 * 3600],
  ['hour', 3600],
  ['minute', 60],
  ['second', 1],
];

/** "5 minutes ago", in the current locale. */
export function formatRelative(intl: IntlShape, date: Date, now: Date = new Date()): string {
  const seconds = Math.round((date.getTime() - now.getTime()) / 1000);
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size || unit === 'second') {
      return intl.formatRelativeTime(Math.round(seconds / size), unit, { numeric: 'auto' });
    }
  }
  return '';
}
