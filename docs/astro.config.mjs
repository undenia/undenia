// @ts-check
// docs.undenia.com: versioned user documentation (Starlight), in English,
// French and Spanish. Each build is one version, served under /<version>/:
//   DOCS_VERSION=next     built from main on every push
//   DOCS_VERSION=v0.1.0   built from a release tag
// /latest/ and the version list are handled on the server (scripts/versions.mjs).
import starlight from '@astrojs/starlight';
import { defineConfig, passthroughImageService } from 'astro/config';
import { existsSync } from 'node:fs';
import starlightTypeDoc, { typeDocSidebarGroup } from 'starlight-typedoc';

const version = process.env.DOCS_VERSION || 'next';
if (!/^(next|v\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?)$/.test(version)) {
  throw new Error(`DOCS_VERSION must be "next" or vX.Y.Z, got "${version}"`);
}
const base = `/${version}`;

const locales = {
  en: { label: 'English', lang: 'en' },
  fr: { label: 'Français', lang: 'fr' },
  es: { label: 'Español', lang: 'es' },
};

// The TypeScript reference needs the SDK's dependencies (types); CI installs them.
const withTypeScriptReference = existsSync(new URL('../sdks/typescript/node_modules/', import.meta.url));

const referenceItems = [
  { slug: 'reference/evidence-format' },
  {
    label: 'Command line',
    translations: { fr: 'Ligne de commande', es: 'Línea de comandos' },
    items: [{ autogenerate: { directory: 'reference/cli' } }],
  },
  { slug: 'reference/python' },
  { slug: 'reference/connectors' },
  ...(withTypeScriptReference ? [typeDocSidebarGroup] : []),
];

export default defineConfig({
  site: 'https://docs.undenia.com',
  base,
  trailingSlash: 'always',
  output: 'static',
  build: {
    format: 'directory',
    // No inline <style> blocks: everything is served from /_astro/, which keeps
    // the Content-Security-Policy strict (see scripts/htaccess.mjs).
    inlineStylesheets: 'never',
  },
  devToolbar: { enabled: false },
  // Never inline assets as data: URIs (fonts and scripts included): the CSP only allows 'self'.
  vite: {
    build: { assetsInlineLimit: 0 },
    define: { 'import.meta.env.DOCS_VERSION': JSON.stringify(version) },
  },
  image: { service: passthroughImageService() },
  integrations: [
    starlight({
      title: 'Undenia Docs',
      description: 'Undenia records what AI agents really do and turns it into tamper-evident evidence.',
      logo: { src: './src/assets/logo.svg', replacesTitle: false },
      favicon: '/favicon.svg',
      defaultLocale: 'en',
      locales,
      social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/undenia/undenia' }],
      editLink: { baseUrl: 'https://github.com/undenia/undenia/edit/main/docs/' },
      lastUpdated: false,
      components: {
        SiteTitle: './src/components/SiteTitle.astro',
        Banner: './src/components/Banner.astro',
      },
      customCss: [
        '@fontsource/geist-sans/400.css',
        '@fontsource/geist-sans/500.css',
        '@fontsource/geist-sans/600.css',
        '@fontsource/geist-mono/400.css',
        '@fontsource/instrument-serif/400.css',
        './src/styles/tokens.css',
        './src/styles/starlight.css',
      ],
      plugins: withTypeScriptReference
        ? [
            starlightTypeDoc({
              entryPoints: ['../sdks/typescript/src/index.ts', '../sdks/typescript/src/node.ts'],
              tsconfig: '../sdks/typescript/tsconfig.json',
              output: 'en/reference/typescript',
              sidebar: { label: 'TypeScript SDK', collapsed: true },
              typeDoc: { excludePrivate: true, excludeInternal: true, gitRevision: process.env.DOCS_GIT_REVISION || 'main' },
            }),
          ]
        : [],
      sidebar: [
        {
          label: 'Start here',
          translations: { fr: 'Démarrer', es: 'Empezar' },
          items: [
            { slug: 'index' },
            { slug: 'getting-started/installation' },
            { slug: 'getting-started/first-run' },
          ],
        },
        {
          label: 'Concepts',
          translations: { fr: 'Concepts', es: 'Conceptos' },
          items: [{ slug: 'concepts/how-it-works' }, { slug: 'concepts/evidence' }],
        },
        {
          label: 'Guides',
          translations: { fr: 'Guides', es: 'Guías' },
          // Generated from the folder, so each connector's page appears as soon
          // as it is merged; `sidebar.order` keeps the general guides first.
          items: [{ autogenerate: { directory: 'guides' } }],
        },
        {
          label: 'Reference',
          translations: { fr: 'Référence', es: 'Referencia' },
          items: referenceItems,
        },
        { slug: 'security' },
      ],
    }),
  ],
});
