// SPDX-License-Identifier: Apache-2.0
import { localeNames, locales, isLocale, type Locale } from '../i18n';
import { useT } from '../i18n/useT';
import { cx } from '../utils/cx';
import { Select } from './Select';

interface CommonProps {
  value: Locale;
  className?: string;
}

export interface LanguageSelectProps extends CommonProps {
  variant?: 'select';
  onChange: (locale: Locale) => void;
}

export interface LanguageLinksProps extends CommonProps {
  /** Links for static sites: one link per language, no JavaScript needed. */
  variant: 'links';
  getHref: (locale: Locale) => string;
}

export type LanguageSwitcherProps = LanguageSelectProps | LanguageLinksProps;

/**
 * Lets the user pick English, French or Spanish. Language names are shown in
 * their own language and marked with `lang` so screen readers pronounce them.
 */
export function LanguageSwitcher(props: LanguageSwitcherProps) {
  const t = useT();
  const label = t('ui.languageSwitcher.label');

  if (props.variant === 'links') {
    return (
      <nav className={cx('ud-lang-links', props.className)} aria-label={label}>
        <ul>
          {locales.map((locale) => (
            <li key={locale}>
              <a
                href={props.getHref(locale)}
                hrefLang={locale}
                lang={locale}
                aria-current={locale === props.value ? 'true' : undefined}
              >
                {localeNames[locale]}
              </a>
            </li>
          ))}
        </ul>
      </nav>
    );
  }

  const { onChange } = props;
  return (
    <Select
      className={props.className}
      label={label}
      hideLabel
      value={props.value}
      options={locales.map((l) => ({ value: l, label: localeNames[l], lang: l }))}
      onChange={(event) => {
        if (isLocale(event.target.value)) onChange(event.target.value);
      }}
    />
  );
}
