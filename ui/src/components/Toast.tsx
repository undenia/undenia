// SPDX-License-Identifier: Apache-2.0
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { useT } from '../i18n/useT';
import { cx } from '../utils/cx';
import type { Tone } from './Badge';

export interface ToastOptions {
  title: ReactNode;
  description?: ReactNode;
  tone?: Exclude<Tone, 'accent'>;
  /**
   * Milliseconds before the toast hides itself. Defaults to 6000, or to no
   * timeout for `danger` toasts, which must be dismissed by the user. The
   * timer pauses while the toast is hovered or focused (WCAG 2.2.1).
   */
  duration?: number | null;
}

interface ToastItem extends ToastOptions {
  id: number;
}

interface ToastContextValue {
  show: (options: ToastOptions) => number;
  dismiss: (id: number) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

/** Returns `show` and `dismiss`. Must be used inside a `ToastProvider`. */
export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error('useToast must be used inside <ToastProvider>');
  return ctx;
}

const DEFAULT_DURATION = 6000;
const MAX_TOASTS = 5;

function Toast({ item, onDismiss }: { item: ToastItem; onDismiss: (id: number) => void }) {
  const t = useT();
  const duration = item.duration === undefined ? (item.tone === 'danger' ? null : DEFAULT_DURATION) : item.duration;
  const [paused, setPaused] = useState(false);
  const remaining = useRef(duration ?? 0);
  const startedAt = useRef(0);

  useEffect(() => {
    if (duration === null || paused) return;
    startedAt.current = Date.now();
    const timer = window.setTimeout(() => onDismiss(item.id), remaining.current);
    return () => {
      window.clearTimeout(timer);
      remaining.current -= Date.now() - startedAt.current;
    };
  }, [duration, paused, item.id, onDismiss]);

  return (
    // Hover only pauses the timer; the toast itself is not interactive.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className={cx('ud-toast', `ud-toast--${item.tone ?? 'neutral'}`)}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
    >
      <div className="ud-toast__content">
        <p className="ud-toast__title">{item.title}</p>
        {item.description && <p className="ud-toast__description">{item.description}</p>}
      </div>
      <button
        type="button"
        className="ud-icon-button"
        onClick={() => onDismiss(item.id)}
        aria-label={t('ui.common.dismiss')}
      >
        <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
          <path d="M3 3l10 10M13 3L3 13" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      </button>
    </div>
  );
}

/**
 * Hosts toasts in two live regions that exist before any message is added,
 * so screen readers announce them: polite for information, assertive for errors.
 */
export function ToastProvider({ children }: { children: ReactNode }) {
  const t = useT();
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextId = useRef(1);

  const dismiss = useCallback((id: number) => setItems((list) => list.filter((i) => i.id !== id)), []);
  const show = useCallback((options: ToastOptions) => {
    const id = nextId.current++;
    setItems((list) => [...list, { ...options, id }].slice(-MAX_TOASTS));
    return id;
  }, []);
  const value = useMemo(() => ({ show, dismiss }), [show, dismiss]);

  const polite = items.filter((i) => i.tone !== 'danger');
  const assertive = items.filter((i) => i.tone === 'danger');

  return (
    <ToastContext.Provider value={value}>
      {children}
      <section className="ud-toast-region" aria-label={t('ui.toast.region')}>
        <div role="status" aria-live="polite" className="ud-toast-stack">
          {polite.map((item) => (
            <Toast key={item.id} item={item} onDismiss={dismiss} />
          ))}
        </div>
        <div role="alert" aria-live="assertive" className="ud-toast-stack">
          {assertive.map((item) => (
            <Toast key={item.id} item={item} onDismiss={dismiss} />
          ))}
        </div>
      </section>
    </ToastContext.Provider>
  );
}
