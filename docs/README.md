# Documentation sources

This folder is the **source** of the public user documentation published at
[undenia.com/docs](https://undenia.com/docs).

The site itself (theme, navigation, search, landing pages) is built with
[Starlight](https://starlight.astro.build/) from a separate repository. That build
pulls the Markdown files from this folder at a pinned commit of `undenia`, so the
documentation is reviewed and versioned together with the code it describes.
Nothing in this repository builds the site: there is no MkDocs or Astro
configuration here on purpose. This `README.md` is excluded from the site.

## Layout

```
docs/
├── index.md              landing page of the docs section
├── getting-started/      installation and first run
├── concepts/             how Undenia works and what the evidence proves
├── guides/               task-oriented guides
├── security.md
├── fr/                   French translations (same tree as above)
└── es/                   Spanish translations (same tree as above)
```

English is the root locale and the reference. A French or Spanish page lives at
the same relative path under `fr/` or `es/`. A page that is not translated yet
falls back to English on the site, so do not copy untranslated English text into
`fr/` or `es/`.

## Writing a page

Every page starts with Starlight front matter. The title is rendered as the page
heading, so do not repeat it as a `#` heading in the body.

```markdown
---
title: Verify a log
description: Verify an evidence bundle offline, without an account.
---

Body text starts here, with `##` sections.
```

Conventions:

- Plain Markdown (CommonMark + GitHub tables). No MDX components in this folder,
  so every page stays readable on GitHub.
- Callouts use Starlight asides: `:::note`, `:::tip`, `:::caution`, `:::danger`,
  with an optional title in brackets, for example `:::note[Draft]`.
- Diagrams use fenced `mermaid` blocks.
- Link to other pages with relative paths to the `.md` file
  (`[Install](getting-started/installation.md)`). The site build rewrites them to
  site URLs, and they keep working when browsing the repository.
- Commands shown in the docs must work as written on the platforms they claim
  to support. They are executed in CI once installers are published.
- Never put real tokens, keys, hostnames of customers or personal data in
  examples. Use obviously fake values such as `example.com`.

## Previewing

Read the rendered Markdown on GitHub, or ask in your pull request for a preview
build of the site. Changes to this folder follow the normal
[contribution process](../CONTRIBUTING.md).
