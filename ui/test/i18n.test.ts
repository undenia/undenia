// SPDX-License-Identifier: Apache-2.0
// Fails when a translation key is missing, orphaned or malformed in any language.
import { parse, TYPE, type MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { execFileSync } from 'node:child_process';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { locales, negotiateLocale, uiMessages } from '../src/i18n';

const reference = uiMessages.en;
const referenceKeys = Object.keys(reference).sort();

/** Collects `name:type` for every argument of a parsed message, recursively. */
function argumentsOf(elements: MessageFormatElement[], out = new Set<string>()): Set<string> {
  for (const el of elements) {
    switch (el.type) {
      case TYPE.argument:
        out.add(`${el.value}:argument`);
        break;
      case TYPE.number:
      case TYPE.date:
      case TYPE.time:
        out.add(`${el.value}:${TYPE[el.type]}`);
        break;
      case TYPE.plural:
      case TYPE.select:
        out.add(`${el.value}:${TYPE[el.type]}`);
        for (const option of Object.values(el.options)) argumentsOf(option.value, out);
        break;
      case TYPE.tag:
        out.add(`<${el.value}>`);
        argumentsOf(el.children, out);
        break;
      default:
        break;
    }
  }
  return out;
}

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sourceFiles(path);
    // messageIds.ts lists every key by construction, so it does not count as a use.
    return /\.(ts|tsx)$/.test(name) && name !== 'messageIds.ts' ? [path] : [];
  });
}

describe('message catalogs', () => {
  it.each(locales)('%s has exactly the same keys as en', (locale) => {
    const keys = Object.keys(uiMessages[locale]).sort();
    const missing = referenceKeys.filter((k) => !keys.includes(k));
    const orphans = keys.filter((k) => !referenceKeys.includes(k));
    expect({ missing, orphans }).toEqual({ missing: [], orphans: [] });
  });

  it.each(locales)('%s messages are valid ICU and use the same arguments as en', (locale) => {
    const problems: string[] = [];
    for (const key of referenceKeys) {
      const message = uiMessages[locale][key];
      if (!message || !message.trim()) {
        problems.push(`${key}: empty`);
        continue;
      }
      try {
        const args = [...argumentsOf(parse(message))].sort();
        const expected = [...argumentsOf(parse(reference[key] ?? ''))].sort();
        if (JSON.stringify(args) !== JSON.stringify(expected)) {
          problems.push(`${key}: arguments ${args.join(',')} differ from en ${expected.join(',')}`);
        }
      } catch (error) {
        problems.push(`${key}: ${(error as Error).message}`);
      }
    }
    expect(problems).toEqual([]);
  });

  it('every key is used by the source code and every used key exists', () => {
    const source = sourceFiles(join(__dirname, '../src'))
      .map((f) => readFileSync(f, 'utf8'))
      .join('\n');
    const used = new Set([...source.matchAll(/['"`](ui\.[A-Za-z0-9_.]+)['"`]/g)].map((m) => m[1] ?? ''));
    const unused = referenceKeys.filter((k) => !used.has(k));
    const unknown = [...used].filter((k) => !(k in reference));
    expect({ unused, unknown }).toEqual({ unused: [], unknown: [] });
  });
});

describe('generated message ids', () => {
  it('messageIds.ts matches the English catalog', () => {
    expect(() =>
      execFileSync(process.execPath, [join(__dirname, '../scripts/gen-message-ids.mjs'), '--check'], { stdio: 'pipe' }),
    ).not.toThrow();
  });
});

describe('negotiateLocale', () => {
  it('picks the first supported language', () => {
    expect(negotiateLocale(['de-DE', 'es-MX', 'fr'])).toBe('es');
    expect(negotiateLocale(['fr_CA'])).toBe('fr');
  });
  it('falls back to English', () => {
    expect(negotiateLocale(['de', 'it'])).toBe('en');
    expect(negotiateLocale(undefined)).toBe('en');
    expect(negotiateLocale([])).toBe('en');
  });
});
