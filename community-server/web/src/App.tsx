// SPDX-License-Identifier: Apache-2.0
import {
  LanguageSwitcher,
  ThemeSwitcher,
  ToastProvider,
  UndeniaIntlProvider,
  applyTheme,
  isLocale,
  isThemePreference,
  negotiateLocale,
  useT,
  type Locale,
  type ThemePreference,
} from '@undenia/ui';
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { ApiError, get, post, setCsrfToken, type Me, type SessionInfo } from './api';
import { appMessages, useAppT, type AppMessageId } from './i18n';
import { Link, useLocation } from './router';
import { AgentsScreen } from './screens/Agents';
import { AlertsScreen } from './screens/Alerts';
import { ApprovalsScreen } from './screens/Approvals';
import { ExportScreen } from './screens/Export';
import { LoginScreen, SetupScreen } from './screens/Login';
import { SettingsScreen } from './screens/Settings';
import { TimelineScreen } from './screens/Timeline';
import { VerifyScreen } from './screens/Verify';

const LOCALE_KEY = 'undenia.locale';
const THEME_KEY = 'undenia.theme';

function initialLocale(): Locale {
  const saved = localStorage.getItem(LOCALE_KEY);
  return isLocale(saved) ? saved : negotiateLocale(navigator.languages);
}

function initialTheme(): ThemePreference {
  const saved = localStorage.getItem(THEME_KEY);
  return isThemePreference(saved) ? saved : 'system';
}

const routes: { path: string; label: AppMessageId }[] = [
  { path: '/agents', label: 'app.nav.agents' },
  { path: '/timeline', label: 'app.nav.timeline' },
  { path: '/verify', label: 'app.nav.verify' },
  { path: '/alerts', label: 'app.nav.alerts' },
  { path: '/approvals', label: 'app.nav.approvals' },
  { path: '/export', label: 'app.nav.export' },
  { path: '/settings', label: 'app.nav.settings' },
];

type Phase = { kind: 'loading' } | { kind: 'setup' } | { kind: 'login' } | { kind: 'ready'; me: Me } | { kind: 'error' };

function Shell({
  locale,
  onLocale,
  theme,
  onTheme,
}: {
  locale: Locale;
  onLocale: (l: Locale) => void;
  theme: ThemePreference;
  onTheme: (t: ThemePreference) => void;
}) {
  const t = useAppT();
  const tu = useT();
  const url = useLocation();
  const [phase, setPhase] = useState<Phase>({ kind: 'loading' });

  const refresh = useCallback(async () => {
    try {
      const setup = await get<{ required: boolean }>('/v1/setup');
      if (setup.required) {
        setPhase({ kind: 'setup' });
        return;
      }
      const s = await get<SessionInfo>('/v1/auth/session');
      setCsrfToken(s.csrf_token);
      setPhase({ kind: 'ready', me: s.user });
    } catch (e) {
      setPhase(e instanceof ApiError && e.status === 401 ? { kind: 'login' } : { kind: 'error' });
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const logout = async () => {
    try {
      await post('/v1/auth/logout');
    } finally {
      setCsrfToken('');
      setPhase({ kind: 'login' });
    }
  };

  const path = url.pathname === '/' ? '/agents' : url.pathname;
  let content: ReactNode;
  switch (phase.kind) {
    case 'loading':
      content = <p role="status">{tu('ui.common.loading')}</p>;
      break;
    case 'error':
      content = <p role="alert">{t('app.error.unreachable')}</p>;
      break;
    case 'setup':
      content = <SetupScreen onDone={refresh} />;
      break;
    case 'login':
      content = <LoginScreen onDone={refresh} />;
      break;
    case 'ready': {
      const me = phase.me;
      const screens: Record<string, ReactNode> = {
        '/agents': <AgentsScreen />,
        '/timeline': <TimelineScreen url={url} />,
        '/verify': <VerifyScreen />,
        '/alerts': <AlertsScreen />,
        '/approvals': <ApprovalsScreen />,
        '/export': <ExportScreen />,
        '/settings': <SettingsScreen me={me} />,
      };
      content = screens[path] ?? <p>{t('app.error.notFound')}</p>;
      break;
    }
  }

  return (
    <div className="app">
      <a className="app-skip" href="#main">
        {t('app.skipToContent')}
      </a>
      <header className="app-header">
        <span className="app-brand">Undenia</span>
        <span className="ud-eyebrow">{t('app.edition')}</span>
        {phase.kind === 'ready' && (
          <nav aria-label={t('app.nav.label')} className="app-nav">
            <ul>
              {routes.map((r) => (
                <li key={r.path}>
                  <Link to={r.path} current={path === r.path}>
                    {t(r.label)}
                  </Link>
                </li>
              ))}
            </ul>
          </nav>
        )}
        <div className="app-tools">
          <LanguageSwitcher value={locale} onChange={onLocale} />
          <ThemeSwitcher value={theme} onChange={onTheme} />
          {phase.kind === 'ready' && (
            <span className="app-user">
              <span>{phase.me.username}</span>
              <button type="button" className="ud-button ud-button--ghost ud-button--sm" onClick={() => void logout()}>
                {t('app.logout')}
              </button>
            </span>
          )}
        </div>
      </header>
      <main id="main" className="app-main" tabIndex={-1}>
        {content}
      </main>
    </div>
  );
}

export function App() {
  const [locale, setLocale] = useState<Locale>(initialLocale);
  const [theme, setTheme] = useState<ThemePreference>(initialTheme);

  useEffect(() => {
    document.documentElement.lang = locale;
    localStorage.setItem(LOCALE_KEY, locale);
  }, [locale]);
  useEffect(() => {
    applyTheme(theme);
    localStorage.setItem(THEME_KEY, theme);
  }, [theme]);

  return (
    <UndeniaIntlProvider locale={locale} messages={appMessages[locale]}>
      <ToastProvider>
        <Shell locale={locale} onLocale={setLocale} theme={theme} onTheme={setTheme} />
      </ToastProvider>
    </UndeniaIntlProvider>
  );
}
