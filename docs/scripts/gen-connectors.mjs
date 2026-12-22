// Generates the connector compatibility page, before the Astro build:
//   src/content/docs/{en,fr,es}/reference/connectors.md
// from the manifests integrations/<key>/compat.json (and
// gateway/examples/mcp-clients/ci/compat.json), which CI checks against the
// workflows (.github/scripts/check-connectors-compat.py).
//
// The last weekly canary run of each connector and its latest release come
// from the GitHub REST API. Sources, in order:
//   CONNECTORS_STATUS_FILE   a JSON file written by `--status-out` (the weekly
//                            job of connectors-compat.yml uploads one)
//   the GitHub API           GITHUB_API_URL (default https://api.github.com),
//                            GITHUB_TOKEN if set; skipped with CONNECTORS_STATUS=offline
// Any failure (offline build, rate limit) leaves the status out of the page:
// the build never fails, and never waits more than a few seconds, for it.
//
//   node scripts/gen-connectors.mjs                   write the three pages
//   node scripts/gen-connectors.mjs --status-out F    fetch the status into F (fails if it cannot)
//   node scripts/gen-connectors.mjs --resolved        print the versions read from lock files
import { existsSync, readdirSync } from 'node:fs';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const docs = new URL('..', import.meta.url).pathname;
export const REPO_ROOT = join(docs, '..');
// integrations/<key>/compat.json, and the MCP client setups' one in their CI kit.
const EXTRA_MANIFESTS = ['gateway/examples/mcp-clients/ci/compat.json'];
export const LOCALES = ['en', 'fr', 'es'];
const TIMEOUT_MS = 6000;

// --- manifests ---------------------------------------------------------------

export function manifestPaths(root = REPO_ROOT) {
  const out = EXTRA_MANIFESTS.filter((file) => existsSync(join(root, file)));
  for (const entry of readdirSync(join(root, 'integrations'), { withFileTypes: true })) {
    const file = join('integrations', entry.name, 'compat.json');
    if (entry.isDirectory() && existsSync(join(root, file))) out.push(file);
  }
  return out.sort();
}

const KIND_ORDER = { connector: 0, receiver: 1, setup: 2 };

export async function loadManifests(root = REPO_ROOT) {
  const manifests = [];
  for (const file of manifestPaths(root)) {
    const m = JSON.parse(await readFile(join(root, file), 'utf8'));
    for (const tool of m.tools) {
      tool.lockedVersion = await resolveLocked(root, tool);
      tool.supportedRange = await resolveSupported(root, tool);
    }
    manifests.push(m);
  }
  return manifests.sort((a, b) => KIND_ORDER[a.kind] - KIND_ORDER[b.kind] || a.title.localeCompare(b.title));
}

const norm = (name) => name.toLowerCase().replace(/[-_.]+/g, '-');

/** Version of `pkg` in a uv.lock (uv writes `name` then `version` in each [[package]]). */
export function uvLockVersion(text, pkg) {
  for (const m of text.matchAll(/^\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"/gm)) {
    if (norm(m[1]) === norm(pkg)) return m[2];
  }
  return null;
}

/** Version of a direct dependency of the root importer in a pnpm-lock.yaml (v9). */
export function pnpmLockVersion(text, pkg) {
  const importer = /^importers:\n\n {2}\.:\n((?: {4}.*\n|\n)*)/m.exec(text);
  if (!importer) return null;
  const quoted = pkg.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');
  const entry = new RegExp(`^ {6}'?${quoted}'?:\\n {8}specifier: .*\\n {8}version: ([^\\s(]+)`, 'm').exec(importer[1]);
  return entry ? entry[1] : null;
}

/** Items of the TOML array that starts at `text[start]` (`[`), with comments skipped. */
function tomlStrings(text, start) {
  const items = [];
  let i = start + 1;
  while (i < text.length && text[i] !== ']') {
    const c = text[i];
    if (c === '#') {
      while (i < text.length && text[i] !== '\n') i++;
    } else if (c === '"' || c === "'") {
      const close = text.indexOf(c, i + 1);
      if (close < 0) break;
      items.push(text.slice(i + 1, close));
      i = close + 1;
    } else {
      i++;
    }
  }
  return items;
}

/** Requirement on `pkg` in the [project] dependencies of a pyproject.toml, without the name. */
export function pyprojectRange(text, pkg) {
  const lines = text.split('\n');
  let inProject = false;
  let offset = 0;
  for (const line of lines) {
    if (/^\[/.test(line)) inProject = line.trim() === '[project]';
    else if (inProject && /^dependencies\s*=\s*\[/.test(line)) {
      for (const item of tomlStrings(text, offset + line.indexOf('['))) {
        const req = /^\s*([A-Za-z0-9._-]+)(.*)$/.exec(item);
        if (req && norm(req[1]) === norm(pkg)) return req[2].replace(/\s+/g, '');
      }
      return null;
    }
    offset += line.length + 1;
  }
  return null;
}

function pointer(value, path) {
  for (const part of path.replace(/^\//, '').split('/')) value = value?.[part];
  return value ?? null;
}

async function resolveLocked(root, tool) {
  const src = tool.locked;
  if (src === null || src === undefined || typeof src === 'string') return src ?? null;
  const read = (f) => readFile(join(root, f), 'utf8');
  if (src.uv_lock) return uvLockVersion(await read(src.uv_lock), tool.package);
  if (src.pnpm_lock) return pnpmLockVersion(await read(src.pnpm_lock), tool.package);
  if (src.json) return pointer(JSON.parse(await read(src.json.file)), src.json.pointer);
  return null;
}

async function resolveSupported(root, tool) {
  const src = tool.supported;
  if (!src) return null;
  const read = (f) => readFile(join(root, f), 'utf8');
  if (src.pyproject) return pyprojectRange(await read(src.pyproject), tool.package);
  if (src.package_json) return JSON.parse(await read(src.package_json.file))[src.package_json.field]?.[tool.package] ?? null;
  return null;
}

// --- status (GitHub REST API) ------------------------------------------------

async function getJson(url, token) {
  const headers = { Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'undenia-docs' };
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(url, { headers, signal: AbortSignal.timeout(TIMEOUT_MS) });
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`);
  return res.json();
}

const versionKey = (tag) => tag.split(/[.-]/).map((p) => (/^\d+$/.test(p) ? p.padStart(8, '0') : p)).join('.');

/**
 * Last completed scheduled run of each workflow, latest release of each tag prefix.
 * Request URLs are built from constants and from ids the API returned, never
 * from the manifests: those only select among the answers.
 */
export async function fetchStatus(manifests, { api = 'https://api.github.com', repo = 'undenia/undenia', token } = {}) {
  const base = `${api.replace(/\/$/, '')}/repos/${repo}`;
  const workflows = {};
  const releases = {};
  const prefixes = [...new Set(manifests.flatMap((m) => m.packages.map((p) => p.release_tag)).filter(Boolean))];
  const [published, tagRefs, listed] = await Promise.all([
    getJson(`${base}/releases?per_page=100`, token),
    getJson(`${base}/git/matching-refs/tags/integration-`, token),
    getJson(`${base}/actions/workflows?per_page=100`, token),
  ]);
  const byPath = new Map((listed.workflows || []).map((w) => [w.path, w.id]));
  const ids = manifests.map((m) => byPath.get(`.github/workflows/${m.workflow}`));
  const runs = await Promise.all(
    ids.map((id) =>
      Number.isInteger(id)
        ? getJson(`${base}/actions/workflows/${id}/runs?event=schedule&status=completed&per_page=1`, token)
        : { workflow_runs: [] },
    ),
  );
  manifests.forEach((m, i) => {
    const run = runs[i].workflow_runs?.[0];
    workflows[m.workflow] = run ? { conclusion: run.conclusion, url: run.html_url, date: run.created_at } : null;
  });
  const tags = tagRefs.map((r) => r.ref.replace('refs/tags/', ''));
  for (const prefix of prefixes) {
    const candidates = published.filter((r) => !r.draft && r.tag_name.startsWith(prefix));
    candidates.sort((a, b) => versionKey(b.tag_name).localeCompare(versionKey(a.tag_name)));
    let latest = candidates[0] && { tag: candidates[0].tag_name, url: candidates[0].html_url, date: candidates[0].published_at };
    if (!latest) {
      // A tag without a GitHub release still counts.
      const tag = tags.filter((t) => t.startsWith(prefix)).sort((a, b) => versionKey(b).localeCompare(versionKey(a)))[0];
      latest = tag ? { tag, url: `https://github.com/${repo}/tree/${tag}`, date: null } : null;
    }
    releases[prefix] = latest;
  }
  return { fetched_at: new Date().toISOString(), repo, workflows, releases };
}

export async function loadStatus(manifests, env = process.env) {
  if (env.CONNECTORS_STATUS_FILE) {
    try {
      return JSON.parse(await readFile(env.CONNECTORS_STATUS_FILE, 'utf8'));
    } catch (e) {
      console.warn(`gen-connectors: cannot read ${env.CONNECTORS_STATUS_FILE} (${e.message})`);
    }
  }
  if (env.CONNECTORS_STATUS === 'offline') return null;
  try {
    return await fetchStatus(manifests, { api: env.GITHUB_API_URL, repo: env.GITHUB_REPOSITORY, token: env.GITHUB_TOKEN });
  } catch (e) {
    console.warn(`gen-connectors: canary and release status not available (${e.message}); page written without it.`);
    return null;
  }
}

// --- page ------------------------------------------------------------------

const T = {
  en: {
    title: 'Connector compatibility',
    description: 'Tool versions each Undenia connector is tested with, the last weekly canary run and the latest release.',
    generated: 'Generated from the `compat.json` manifest of each connector, which CI checks against the test workflows. Do not edit: change the manifest instead.',
    intro: 'Every connector is tested in CI with the lowest supported version of its tool, the version in its lock file and, every week, the newest release (the canary). This page lists those versions so you can check that yours is supported before installing.',
    legend: [
      '**Lowest**: the oldest version tested; older ones are not supported.',
      '**Locked**: the version in the lock file or pinned in CI, tested on every change.',
      '**Canary**: what the weekly run installs (`latest`: the newest release; `main`: the development branch; `stable`: the newest stable release).',
      '**Supported range**: the requirement the package declares to the package manager.',
    ],
    summary: 'Summary',
    details: 'Details',
    cols: { connector: 'Connector', tools: 'Tested with', canary: 'Weekly canary', release: 'Latest release', tool: 'Tool', range: 'Supported range', lowest: 'Lowest', locked: 'Locked', canaryCol: 'Canary', package: 'Package', runtimes: 'Runtimes' },
    kinds: { connector: 'connector', receiver: 'receiver', setup: 'configuration' },
    passed: 'passed', failed: 'failed', other: (c) => c, never: 'no run yet', unknown: 'not available in this build',
    noRelease: 'not released yet', notPublished: 'Nothing to install: ',
    status: (s) => (s ? `Canary and release status as of ${s.fetched_at.slice(0, 10)}.` : 'The canary and release status could not be fetched for this build (offline build): see the workflow links.'),
    ci: 'CI workflow', lastRun: 'Last weekly run', release: 'Latest release', guide: 'Guide', colon: ':',
    none: '—',
  },
  fr: {
    title: 'Compatibilité des connecteurs',
    description: "Versions des outils avec lesquelles chaque connecteur Undenia est testé, dernier canari hebdomadaire et dernière version publiée.",
    generated: "Page générée à partir du manifeste `compat.json` de chaque connecteur, que la CI compare aux workflows de test. Ne la modifiez pas : modifiez le manifeste.",
    intro: "Chaque connecteur est testé en CI avec la plus ancienne version prise en charge de son outil, la version de son fichier de verrouillage et, chaque semaine, la dernière version publiée (le canari). Cette page liste ces versions pour que vous vérifiiez que la vôtre est prise en charge avant l'installation.",
    legend: [
      '**Minimale** : la plus ancienne version testée ; les versions antérieures ne sont pas prises en charge.',
      '**Verrouillée** : la version du fichier de verrouillage ou fixée dans la CI, testée à chaque modification.',
      '**Canari** : ce que le passage hebdomadaire installe (`latest` : la dernière version ; `main` : la branche de développement ; `stable` : la dernière version stable).',
      '**Plage prise en charge** : la contrainte que le paquet déclare au gestionnaire de paquets.',
    ],
    summary: 'Résumé',
    details: 'Détails',
    cols: { connector: 'Connecteur', tools: 'Testé avec', canary: 'Canari hebdomadaire', release: 'Dernière version', tool: 'Outil', range: 'Plage prise en charge', lowest: 'Minimale', locked: 'Verrouillée', canaryCol: 'Canari', package: 'Paquet', runtimes: 'Environnements' },
    kinds: { connector: 'connecteur', receiver: 'récepteur', setup: 'configuration' },
    passed: 'réussi', failed: 'échoué', other: (c) => c, never: 'pas encore exécuté', unknown: 'non disponible dans cette génération du site',
    noRelease: 'pas encore publié', notPublished: 'Rien à installer : ',
    status: (s) => (s ? `État du canari et des versions au ${s.fetched_at.slice(0, 10)}.` : "L'état du canari et des versions n'a pas pu être récupéré pour cette construction (construction hors ligne) : voir les liens vers les workflows."),
    ci: 'Workflow de CI', lastRun: 'Dernier passage hebdomadaire', release: 'Dernière version', guide: 'Guide', colon: '\u00a0:',
    none: '—',
  },
  es: {
    title: 'Compatibilidad de los conectores',
    description: 'Versiones de las herramientas con las que se prueba cada conector de Undenia, última ejecución semanal del canario y última versión publicada.',
    generated: 'Página generada a partir del manifiesto `compat.json` de cada conector, que la CI compara con los workflows de prueba. No la edite: cambie el manifiesto.',
    intro: 'Cada conector se prueba en CI con la versión más antigua admitida de su herramienta, la versión de su archivo de bloqueo y, cada semana, la última versión publicada (el canario). Esta página enumera esas versiones para que compruebe que la suya es compatible antes de instalar.',
    legend: [
      '**Mínima**: la versión más antigua probada; las anteriores no son compatibles.',
      '**Bloqueada**: la versión del archivo de bloqueo o fijada en la CI, probada en cada cambio.',
      '**Canario**: lo que instala la ejecución semanal (`latest`: la última versión; `main`: la rama de desarrollo; `stable`: la última versión estable).',
      '**Rango admitido**: el requisito que el paquete declara al gestor de paquetes.',
    ],
    summary: 'Resumen',
    details: 'Detalles',
    cols: { connector: 'Conector', tools: 'Probado con', canary: 'Canario semanal', release: 'Última versión', tool: 'Herramienta', range: 'Rango admitido', lowest: 'Mínima', locked: 'Bloqueada', canaryCol: 'Canario', package: 'Paquete', runtimes: 'Entornos' },
    kinds: { connector: 'conector', receiver: 'receptor', setup: 'configuración' },
    passed: 'correcto', failed: 'fallido', other: (c) => c, never: 'aún sin ejecutar', unknown: 'no disponible en esta compilación',
    noRelease: 'aún sin publicar', notPublished: 'Nada que instalar: ',
    status: (s) => (s ? `Estado del canario y de las versiones a ${s.fetched_at.slice(0, 10)}.` : 'No se pudo obtener el estado del canario y de las versiones para esta compilación (compilación sin conexión): consulte los enlaces a los workflows.'),
    ci: 'Workflow de CI', lastRun: 'Última ejecución semanal', release: 'Última versión', guide: 'Guía', colon: ':',
    none: '—',
  },
};

const REGISTRY_URL = {
  pypi: (p) => `https://pypi.org/project/${p}/`,
  npm: (p) => `https://www.npmjs.com/package/${p}`,
  github: (p) => `https://github.com/${p}/releases`,
};
const REGISTRY_NAME = { pypi: 'PyPI', npm: 'npm', github: 'GitHub' };
const RUNTIME_NAME = { python: 'Python', node: 'Node.js' };

/** Id Starlight gives the heading (github-slugger, for the ASCII titles of the manifests). */
export const anchor = (title) => title.toLowerCase().replace(/[^a-z0-9 _-]/g, '').replace(/ /g, '-');

const cell = (text) => String(text).replace(/\\/g, '\\\\').replace(/\|/g, '\\|').replace(/\n/g, ' ');
const code = (text) => (text ? `\`${text}\`` : null);

function testedRange(tool) {
  const parts = [];
  const { lowest, lockedVersion: locked, canary } = tool;
  if (lowest && locked && lowest !== locked) parts.push(`${lowest} – ${locked}`);
  else if (lowest || locked) parts.push(lowest || locked);
  if (canary) parts.push(canary);
  return parts.join(', ');
}

function runCell(t, run, status, m) {
  const runs = `https://github.com/${status?.repo || 'undenia/undenia'}/actions/workflows/${m.workflow}?query=event%3Aschedule`;
  if (!status) return `[${t.unknown}](${runs})`;
  if (!run) return `[${t.never}](${runs})`;
  const word = run.conclusion === 'success' ? `✓ ${t.passed}` : run.conclusion === 'failure' ? `✗ ${t.failed}` : t.other(run.conclusion);
  return `[${word}](${run.url}) (${run.date.slice(0, 10)})`;
}

function releaseCell(t, m, status) {
  const prefixes = [...new Set(m.packages.map((p) => p.release_tag).filter(Boolean))];
  if (!prefixes.length) return t.none;
  if (!status) return t.unknown;
  const out = prefixes.map((prefix) => {
    const r = status.releases?.[prefix];
    return r ? `[${r.tag.slice(prefix.length - 1)}](${r.url})` : t.noRelease;
  });
  return out.join(', ');
}

export function renderPage(lang, manifests, status) {
  const t = T[lang];
  const lines = [
    '---',
    `title: ${t.title}`,
    `description: ${t.description}`,
    'editUrl: false',
    '---',
    '',
    ':::note',
    t.generated,
    ':::',
    '',
    t.intro,
    '',
    ...t.legend.map((l) => `- ${l}`),
    '',
    t.status(status),
    '',
    `## ${t.summary}`,
    '',
    `| ${t.cols.connector} | ${t.cols.tools} | ${t.cols.canary} | ${t.cols.release} |`,
    '| --- | --- | --- | --- |',
  ];
  for (const m of manifests) {
    const tools = m.tools.map((tool) => `${tool.name} ${testedRange(tool)}`).join('<br>');
    lines.push(
      `| [${cell(m.title)}](#${anchor(m.title)}) (${t.kinds[m.kind]}) | ${cell(tools)} | ${runCell(t, status?.workflows?.[m.workflow], status, m)} | ${releaseCell(t, m, status)} |`,
    );
  }
  lines.push('', `## ${t.details}`);
  for (const m of manifests) {
    lines.push('', `### ${m.title}`, '');
    if (m.packages.length) {
      lines.push(`| ${t.cols.package} | ${t.cols.runtimes} |`, '| --- | --- |');
      for (const p of m.packages) {
        const runtimes = Object.entries(p.runtimes).map(([k, v]) => `${RUNTIME_NAME[k]} ${v.join(', ')}`).join('; ');
        lines.push(`| [\`${p.name}\`](${REGISTRY_URL[p.registry](p.name)}) (${REGISTRY_NAME[p.registry]}) | ${runtimes} |`);
      }
      lines.push('');
    }
    if (m.note) lines.push(m.note[lang], '');
    lines.push(
      `| ${t.cols.tool} | ${t.cols.range} | ${t.cols.lowest} | ${t.cols.locked} | ${t.cols.canaryCol} |`,
      '| --- | --- | --- | --- | --- |',
    );
    for (const tool of m.tools) {
      const name = `${cell(tool.name)} ([\`${tool.package}\`](${REGISTRY_URL[tool.registry](tool.package)}))`;
      const cols = [code(tool.supportedRange), tool.lowest, tool.lockedVersion, code(tool.canary)].map((v) => (v ? cell(v) : t.none));
      lines.push(`| ${name} | ${cols.join(' | ')} |`);
    }
    const notes = m.tools.filter((tool) => tool.note).map((tool) => `${tool.name}${t.colon} ${tool.note[lang]}`);
    if (notes.length) lines.push('', ...notes.map((n) => `- ${n}`));
    const workflowUrl = `https://github.com/${status?.repo || 'undenia/undenia'}/actions/workflows/${m.workflow}`;
    lines.push(
      '',
      `- ${t.guide}${t.colon} [${m.title}](/${lang}/guides/${m.guide}/)`,
      `- ${t.ci}${t.colon} [\`${m.workflow}\`](${workflowUrl})`,
      `- ${t.lastRun}${t.colon} ${runCell(t, status?.workflows?.[m.workflow], status, m)}`,
    );
    if (m.packages.some((p) => p.release_tag)) lines.push(`- ${t.release}${t.colon} ${releaseCell(t, m, status)}`);
  }
  return `${lines.join('\n')}\n`;
}

export async function writePages(manifests, status, root = docs) {
  for (const lang of LOCALES) {
    const dir = join(root, 'src/content/docs', lang, 'reference');
    await mkdir(dir, { recursive: true });
    await writeFile(join(dir, 'connectors.md'), renderPage(lang, manifests, status));
  }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const manifests = await loadManifests();
  const args = process.argv.slice(2);
  if (args[0] === '--resolved') {
    const out = {};
    for (const m of manifests) {
      out[m.key] = Object.fromEntries(m.tools.map((t) => [t.package, { locked: t.lockedVersion, supported: t.supportedRange }]));
    }
    console.log(JSON.stringify(out, null, 2));
  } else if (args[0] === '--status-out') {
    const status = await fetchStatus(manifests, {
      api: process.env.GITHUB_API_URL,
      repo: process.env.GITHUB_REPOSITORY,
      token: process.env.GITHUB_TOKEN,
    });
    await writeFile(args[1], `${JSON.stringify(status, null, 2)}\n`);
    console.log(`gen-connectors: status of ${manifests.length} connectors written to ${args[1]}.`);
  } else {
    const status = await loadStatus(manifests);
    await writePages(manifests, status);
    console.log(`gen-connectors: compatibility page written for ${manifests.length} connectors (${status ? 'with' : 'without'} status).`);
  }
}
