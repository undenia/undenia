// SPDX-License-Identifier: Apache-2.0
import { Badge, type Tone } from '@undenia/ui';
import { useCallback, useEffect, useState } from 'react';
import { ApiError, get, type Alert } from '../api';
import { useAppT, type AppMessageId } from '../i18n';

const errorIds: Record<string, AppMessageId> = {
  invalid_credentials: 'app.error.invalidCredentials',
  rate_limited: 'app.error.rateLimited',
  weak_password: 'app.error.weakPassword',
  csrf: 'app.error.sessionExpired',
  unauthorized: 'app.error.sessionExpired',
  forbidden: 'app.error.forbidden',
  conflict: 'app.error.conflict',
  not_found: 'app.error.notFound',
  invalid_request: 'app.error.invalidRequest',
};

/** Translates an API error into a message for the user. */
export function useErrorMessage() {
  const t = useAppT();
  return useCallback(
    (err: unknown): string => {
      if (err instanceof ApiError) {
        const id = errorIds[err.code];
        return id ? t(id) : t('app.error.generic', { code: err.code });
      }
      return t('app.error.unreachable');
    },
    [t],
  );
}

/** Loads a resource; `reload` fetches it again. */
export function useResource<T>(path: string | null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    if (path === null) return;
    let alive = true;
    setLoading(true);
    get<T>(path)
      .then((d) => {
        if (alive) {
          setData(d);
          setError(null);
        }
      })
      .catch((e: unknown) => {
        if (alive) setError(e);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [path, version]);
  const reload = useCallback(() => setVersion((v) => v + 1), []);
  return { data, error, loading, reload };
}

export function levelTone(level: Alert['level']): Tone {
  switch (level) {
    case 'critical':
    case 'high':
      return 'danger';
    case 'medium':
      return 'warning';
    case 'low':
      return 'info';
    default:
      return 'neutral';
  }
}

const levelIds: Record<Alert['level'], AppMessageId> = {
  informational: 'app.level.informational',
  low: 'app.level.low',
  medium: 'app.level.medium',
  high: 'app.level.high',
  critical: 'app.level.critical',
};

export function LevelBadge({ level }: { level: Alert['level'] }) {
  const t = useAppT();
  return (
    <Badge tone={levelTone(level)} filled={level === 'critical'}>
      {t(levelIds[level] ?? 'app.level.informational')}
    </Badge>
  );
}

/** Renders an error, if any, as an alert. */
export function ErrorText({ error }: { error: unknown }) {
  const message = useErrorMessage();
  if (!error) return null;
  return <p role="alert">{message(error)}</p>;
}

export function shortId(id: string): string {
  return id.length > 13 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id;
}
