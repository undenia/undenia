// SPDX-License-Identifier: Apache-2.0
import { useEffect, useRef, useState } from 'react';
import { useT } from '../i18n/useT';
import { cx } from '../utils/cx';

export interface CodeBlockProps {
  code: string;
  /** Language shown above the code, e.g. `bash`. Purely informational. */
  language?: string;
  /** Accessible name of the code region, e.g. "Install command". */
  label?: string;
  /** Hides the copy button, e.g. for output samples. */
  copyable?: boolean;
  className?: string;
}

type CopyState = 'idle' | 'copied' | 'failed';

/** Preformatted code with a copy button. The result of the copy is announced. */
export function CodeBlock({ code, language, label, copyable = true, className }: CodeBlockProps) {
  const t = useT();
  const [state, setState] = useState<CopyState>('idle');
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const copy = async () => {
    window.clearTimeout(timer.current);
    try {
      if (!navigator.clipboard) throw new Error('Clipboard API unavailable');
      await navigator.clipboard.writeText(code);
      setState('copied');
    } catch {
      setState('failed');
    }
    timer.current = window.setTimeout(() => setState('idle'), 4000);
  };

  return (
    <figure className={cx('ud-code', className)}>
      {(language || copyable) && (
        <figcaption className="ud-code__header">
          <span className="ud-code__language">{language ?? ''}</span>
          {copyable && (
            <button type="button" className="ud-code__copy" onClick={copy} aria-label={t('ui.codeBlock.copyLabel')}>
              {t('ui.codeBlock.copy')}
            </button>
          )}
        </figcaption>
      )}
      {/* tabIndex lets keyboard users scroll long lines (WCAG 2.1.1). */}
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex */}
      <pre className="ud-code__pre" tabIndex={0} aria-label={label}>
        <code>{code}</code>
      </pre>
      <p className={cx('ud-code__status', state === 'failed' && 'ud-code__status--error')} role="status">
        {state === 'copied' && t('ui.codeBlock.copied')}
        {state === 'failed' && t('ui.codeBlock.copyFailed')}
      </p>
    </figure>
  );
}
