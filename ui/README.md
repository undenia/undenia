# @undenia/ui

The Undenia design system: design tokens, accessible React components and the
ICU message catalogs shared by every Undenia interface, in English, French and
Spanish.

It is used by the [community server](../community-server/) and by the hosted
Undenia console, which adds its own screens on top. This package only contains
what the open source product needs; paid features are not part of it and never
will be.

## Install

```bash
npm install @undenia/ui react react-dom
```

React 18.2 or later is required.

```tsx
import '@undenia/ui/styles.css';
import { UndeniaIntlProvider, ToastProvider, EventTimeline, negotiateLocale } from '@undenia/ui';

const locale = negotiateLocale(navigator.languages);

export function App({ events }) {
  return (
    <UndeniaIntlProvider locale={locale}>
      <ToastProvider>
        <main className="ud-root">
          <EventTimeline events={events} />
        </main>
      </ToastProvider>
    </UndeniaIntlProvider>
  );
}
```

## Contents

| Export                                                         | What it is                                                                                         |
| -------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| `tokens`, `colorDark`, `colorLight`, `@undenia/ui/tokens.css`  | Colours, typography, spacing, radii, sizes and motion, as TypeScript and as `--ud-*` CSS variables |
| `applyTheme`, `ThemeSwitcher`                                  | Dark (reference) and light themes. Without `data-theme`, the system preference decides             |
| `UndeniaIntlProvider`, `negotiateLocale`, `uiMessages`, `useT` | ICU message formatting (FormatJS), locale negotiation and the package catalogs                     |
| `Button`, `Input`, `Select`                                    | Form controls with visible labels, hints and announced errors                                      |
| `Table`                                                        | Sortable columns (`aria-sort`), pagination, numeric-aware collation                                |
| `Badge`, `Status`, `Card`, `EmptyState`                        | Layout and state display; state is always written, never colour only                               |
| `Dialog`                                                       | Modal dialog: focus trap, Escape, focus restored to the opener                                     |
| `ToastProvider`, `useToast`                                    | Notifications in live regions; errors stay until dismissed, timers pause on hover and focus        |
| `Tabs`                                                         | WAI-ARIA tabs with arrow keys, Home and End                                                        |
| `CodeBlock`                                                    | Code with a copy button whose result is announced                                                  |
| `EventTimeline`, `describeEvent`                               | Display of events in the [Evidence Format v1](../spec/SPEC.md) (§6), unknown kinds included        |
| `ChainStatus`                                                  | Verification outcome: verified, incomplete or tampered (§7)                                        |
| `AgentCard`                                                    | An agent, its host, model, status and chain integrity                                              |
| `LanguageSwitcher`                                             | English, Français, Español, as a select or as links for static sites                               |

## Accessibility

Target: WCAG 2.2 level AA.

- Every text and background pair of both themes has a contrast of at least
  4.5:1, and control borders and the focus ring at least 3:1. This is tested
  in `test/tokens.test.ts`.
- Every component is checked with [axe-core](https://github.com/dequelabs/axe-core)
  in its tests, and keyboard behaviour is tested with Testing Library.
- Controls are at least 44 px high; animations stop when the user prefers
  reduced motion.

## Fonts

The design uses Geist, Geist Mono and Instrument Serif (SIL Open Font License
1.1). The package does not load fonts: self-host them in your application, or
the system fallbacks in the font stacks are used. Never load them from a
third-party CDN.

## Translations

Catalogs live in `src/i18n/messages/{en,fr,es}.json`, in ICU MessageFormat.
English is the reference. The tests fail when:

- a key is missing in a language, or exists only in one language;
- a message is not valid ICU, or does not use the same arguments as English;
- a key is not used by the code, or the code uses a key that does not exist.

After adding a key to `en.json`, run `npm run messages` to update the
generated `MessageId` type, then translate it in `fr.json` and `es.json`.

## Development

```bash
npm ci            # from the repository root (npm workspaces)
npm run lint -w ui
npm run typecheck -w ui
npm test -w ui
npm run build -w ui
npm run licenses:check -w ui
```

Design tokens are defined in `src/tokens/tokens.ts`; run `npm run tokens -w ui`
to regenerate `tokens.css` after changing them.

## Publishing

- Published to npm as `@undenia/ui` only by the
  [`ui-publish`](../.github/workflows/ui-publish.yml) workflow, when a tag
  `ui-vX.Y.Z` matching `package.json` is pushed.
- npm trusted publishing (OIDC): no npm token is stored anywhere. Every
  version carries npm provenance.
- The npm organization requires 2FA for every member.
- No install scripts; CI installs with `--ignore-scripts`.

## License

Apache-2.0. See [LICENSE](../LICENSE).
