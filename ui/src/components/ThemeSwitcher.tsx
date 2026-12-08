// SPDX-License-Identifier: Apache-2.0
import { useT } from '../i18n/useT';
import { isThemePreference, type ThemePreference } from '../theme/theme';
import { Select } from './Select';

export interface ThemeSwitcherProps {
  value: ThemePreference;
  onChange: (preference: ThemePreference) => void;
  className?: string;
}

/** Select between system, dark and light themes. Pair it with `applyTheme`. */
export function ThemeSwitcher({ value, onChange, className }: ThemeSwitcherProps) {
  const t = useT();
  return (
    <Select
      className={className}
      label={t('ui.themeSwitcher.label')}
      hideLabel
      value={value}
      options={[
        { value: 'system', label: t('ui.themeSwitcher.system') },
        { value: 'dark', label: t('ui.themeSwitcher.dark') },
        { value: 'light', label: t('ui.themeSwitcher.light') },
      ]}
      onChange={(event) => {
        if (isThemePreference(event.target.value)) onChange(event.target.value);
      }}
    />
  );
}
