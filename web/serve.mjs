// `npm run serve` / `node serve.mjs`: serve the built site in `web/dist/` (plus
// local `/r2/` files from `config/r2.json`, matching `vite.config.ts`) directly
// with `node:http`, and run one-shot `vite build` whenever an input changes.
//
// Why not `vite build --watch` + `vite preview`?
//   - `vite build --watch` kept ~650 MB PSS resident indefinitely while idle
//     (holding Rolldown's build graph and ~97 MB of `summaries/` assets in RAM).
//     Running a one-shot `vite build` on change takes ~1.3 s and frees all of
//     Vite's memory as soon as it exits.
//   - Serving `dist/` directly with `node:http` avoids keeping a second Node
//     process (`vite preview`, ~77 MB PSS) running just for static files.
//
// At startup, an input fingerprint (`web/dist/.build-fingerprint`) skips the
// initial build when `dist/` is already fresh. Otherwise the first build runs
// before listening, so `serve.mjs` never serves a missing or stale `dist/`.
// If a later rebuild fails, the server keeps serving the last good `dist/`.
//
// The port follows argus-config/ports.md (matching `web/vite.config.ts`):
// cosh's user port (7212, strict) outside an agent session or with
// `DEV_PORT=user`, else a random port in 20000-32767. `--port N` overrides.
import { execFileSync, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import {
  createReadStream,
  existsSync,
  readdirSync,
  readFileSync,
  statSync,
  watch,
  writeFileSync,
} from 'node:fs';
import { createServer } from 'node:http';
import { basename, dirname, extname, join, posix, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

export const USER_PORT = 7212;
export const FINGERPRINT_FILE = '.build-fingerprint';

/** A file's path under its R2 prefix (same contract as `web/src/r2.ts` and `web/vite.config.ts`). */
export const R2_PATH = /^((?:\d{4}H[12]\/)?[a-z0-9._~-]+@[a-z0-9._@~-]+|\d{4}Q[1-4])\.json$/;

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.csv': 'text/csv; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.txt': 'text/plain; charset=utf-8',
  '.xml': 'application/xml; charset=utf-8',
  '.map': 'application/json; charset=utf-8',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.wasm': 'application/wasm',
  '.webp': 'image/webp',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
};

/** Entries at the top level of `web/` that do not feed `vite build`. */
const WEB_IGNORE = new Set([
  'dist',
  'node_modules',
  'test',
  'serve.mjs',
  'cosh-serve.service',
  'README.md',
]);

/** Input directories relative to the repo root (matching `WEB_INPUTS` in `cosh/web_sandbox.py`). */
const RECURSIVE_INPUTS = [
  { rel: 'web/src', settleMs: 1000 },
  { rel: 'web/public', settleMs: 5000 },
  { rel: 'summaries', settleMs: 5000 },
  { rel: 'data/public', settleMs: 5000 },
  { rel: 'config', settleMs: 1000 },
  { rel: 'scripts/sentiment_prompts', settleMs: 1000 },
];

const SETTLE_MS = 1000;
const RANDOM_PORT_MIN = 20000;
const RANDOM_PORT_SPAN = 12768;

const webDirDefault = fileURLToPath(new URL('.', import.meta.url));
const repoRootDefault = dirname(webDirDefault);

/** The local `data/private` directory holding R2 preview folders (same rule as `vite.config.ts`). */
export function resolveDataDir(repoRoot = repoRootDefault, env = process.env) {
  if (env.COSH_DATA_DIR) return env.COSH_DATA_DIR;
  try {
    const common = execFileSync(
      'git',
      ['-C', repoRoot, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] },
    ).trim();
    if (basename(common) === '.git') return join(dirname(common), 'data', 'private');
  } catch {
    // Not a git checkout or git unavailable inside sandbox.
  }
  return join(repoRoot, 'data', 'private');
}

function hashTree(hash, absDir, prefix) {
  let entries;
  try {
    entries = readdirSync(absDir, { withFileTypes: true });
  } catch {
    return;
  }
  entries.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  for (const entry of entries) {
    if (entry.name.startsWith('.')) continue;
    const abs = join(absDir, entry.name);
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
    let st;
    try {
      st = statSync(abs);
    } catch {
      continue;
    }
    if (st.isDirectory()) {
      hashTree(hash, abs, rel);
    } else if (st.isFile()) {
      hash.update(`${rel}\0${st.size}\0${Math.trunc(st.mtimeMs)}\n`);
    }
  }
}

/** Deterministic SHA-256 over all build inputs' paths, sizes and mtimes. */
export function computeInputFingerprint(repoRoot = repoRootDefault) {
  const hash = createHash('sha256');
  const webDir = join(repoRoot, 'web');
  let top;
  try {
    top = readdirSync(webDir, { withFileTypes: true });
  } catch {
    top = [];
  }
  top.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  for (const entry of top) {
    if (entry.name.startsWith('.') || WEB_IGNORE.has(entry.name)) continue;
    if (entry.name === 'src' || entry.name === 'public') continue;
    const abs = join(webDir, entry.name);
    let st;
    try {
      st = statSync(abs);
    } catch {
      continue;
    }
    if (st.isFile()) {
      hash.update(`web/${entry.name}\0${st.size}\0${Math.trunc(st.mtimeMs)}\n`);
    }
  }
  for (const { rel } of RECURSIVE_INPUTS) {
    hashTree(hash, join(repoRoot, rel), rel);
  }
  return hash.digest('hex');
}

export function isDistFresh(distDir, fingerprint) {
  const indexFile = join(distDir, 'index.html');
  const fpFile = join(distDir, FINGERPRINT_FILE);
  if (!existsSync(indexFile) || !existsSync(fpFile)) return false;
  try {
    return readFileSync(fpFile, 'utf8').trim() === fingerprint;
  } catch {
    return false;
  }
}

function statFile(filePath) {
  try {
    const st = statSync(filePath);
    return st.isFile() ? st : null;
  } catch {
    return null;
  }
}

function streamFile(req, res, filePath, headers, status = 200) {
  res.writeHead(status, headers);
  if (req.method === 'HEAD') {
    res.end();
    return;
  }
  const stream = createReadStream(filePath);
  stream.on('error', () => {
    if (!res.headersSent) res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.destroy();
  });
  res.on('close', () => stream.destroy());
  stream.pipe(res);
}

/** Build the HTTP request handler serving `distDir` and local `/r2/` files. */
export function createHandler({
  distDir,
  r2ConfigPath,
  dataDir,
  waitForBuild = null,
}) {
  const absDist = resolve(distDir);

  function send404(req, res) {
    const notFoundPage = join(absDist, '404.html');
    const st = statFile(notFoundPage);
    if (!st) {
      res.writeHead(404, {
        'Content-Type': 'text/plain; charset=utf-8',
        'Cache-Control': 'no-cache',
      });
      res.end(req.method === 'HEAD' ? '' : 'Not Found');
      return;
    }
    streamFile(req, res, notFoundPage, {
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Length': st.size,
      'Cache-Control': 'no-cache',
    }, 404);
  }

  function tryServeR2(req, res, rawPath) {
    if (!rawPath.startsWith('/r2/')) return false;
    let decoded;
    try {
      decoded = decodeURIComponent(rawPath);
    } catch {
      res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end(req.method === 'HEAD' ? '' : 'Bad Request');
      return true;
    }
    let r2;
    try {
      r2 = JSON.parse(readFileSync(r2ConfigPath, 'utf8'));
    } catch {
      return false;
    }
    const prefixes = r2?.prefixes ?? {};
    const prefix = Object.keys(prefixes).find((p) => decoded.startsWith(`/r2/${p}/`));
    const m = prefix ? R2_PATH.exec(decoded.slice(`/r2/${prefix}/`.length)) : null;
    if (!prefix || !m) return false;

    const folder = prefixes[prefix];
    const file = join(dataDir, folder, `${m[1]}.json.gz`);
    const st = statFile(file);
    if (!st) {
      const msg = `not in ${folder}/ of the local data directory`;
      res.writeHead(404, {
        'Content-Type': 'text/plain; charset=utf-8',
        'Cache-Control': 'no-cache',
        'Content-Length': Buffer.byteLength(msg),
      });
      res.end(req.method === 'HEAD' ? '' : msg);
      return true;
    }
    streamFile(req, res, file, {
      'Content-Type': 'application/json',
      'Content-Encoding': 'gzip',
      'Content-Length': st.size,
      'Cache-Control': 'no-cache',
    });
    return true;
  }

  return async (req, res) => {
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      res.writeHead(405, {
        'Content-Type': 'text/plain; charset=utf-8',
        Allow: 'GET, HEAD',
      });
      res.end('Method Not Allowed');
      return;
    }

    const rawPath = (req.url ?? '/').split(/[?#]/)[0];
    if (tryServeR2(req, res, rawPath)) return;

    if (waitForBuild) {
      try {
        await waitForBuild();
      } catch {
        // Build failed; still serve whatever remains in dist/.
      }
    }

    let decoded;
    try {
      decoded = decodeURIComponent(rawPath);
    } catch {
      res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end(req.method === 'HEAD' ? '' : 'Bad Request');
      return;
    }
    if (decoded.includes('\0')) {
      res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end(req.method === 'HEAD' ? '' : 'Bad Request');
      return;
    }

    const trailingSlash = decoded.endsWith('/');
    const norm = posix.normalize(decoded.startsWith('/') ? decoded : `/${decoded}`);
    const segments = norm.split('/').filter(Boolean);
    if (segments.some((s) => s.startsWith('.'))) {
      send404(req, res);
      return;
    }

    const candidates = trailingSlash
      ? [join(absDist, ...segments, 'index.html')]
      : [join(absDist, ...segments), join(absDist, ...segments) + '.html'];

    let target = null;
    let st = null;
    for (const c of candidates) {
      if (!c.startsWith(absDist + sep)) continue;
      const found = statFile(c);
      if (found) {
        target = c;
        st = found;
        break;
      }
    }
    if (!target || !st) {
      send404(req, res);
      return;
    }

    const etag = `W/"${st.size.toString(16)}-${Math.trunc(st.mtimeMs).toString(16)}"`;
    const isHashedAsset = segments[0] === 'assets';
    const cacheControl = isHashedAsset ? 'public, max-age=31536000, immutable' : 'no-cache';

    if (req.headers['if-none-match'] === etag) {
      res.writeHead(304, { ETag: etag, 'Cache-Control': cacheControl });
      res.end();
      return;
    }

    const contentType = MIME[extname(target).toLowerCase()] ?? 'application/octet-stream';
    streamFile(req, res, target, {
      'Content-Type': contentType,
      'Content-Length': st.size,
      ETag: etag,
      'Cache-Control': cacheControl,
    });
  };
}

export function parseArgs(argv) {
  let port = null;
  let watchEnabled = true;
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--port' && i + 1 < argv.length) {
      port = Number(argv[++i]);
    } else if (a.startsWith('--port=')) {
      port = Number(a.slice('--port='.length));
    } else if (a === '--no-watch') {
      watchEnabled = false;
    } else {
      throw new Error(`serve.mjs: unknown argument ${a}`);
    }
  }
  if (port !== null && (!Number.isInteger(port) || port < 1 || port > 65535)) {
    throw new Error(`serve.mjs: invalid --port ${port} (expected 1-65535; never use 0)`);
  }
  return { port, watchEnabled };
}

function listenOnPort(server, port) {
  return new Promise((res, rej) => {
    const onErr = (err) => {
      server.off('listening', onOk);
      rej(err);
    };
    const onOk = () => {
      server.off('error', onErr);
      res(server.address().port);
    };
    server.once('error', onErr);
    server.once('listening', onOk);
    server.listen(port, '127.0.0.1');
  });
}

export async function bindServer(server, { port = null, env = process.env } = {}) {
  const inAgent = Boolean(env.CLAUDECODE || env.ANTIGRAVITY_AGENT);
  const forUser = !inAgent || env.DEV_PORT === 'user';
  if (port !== null) return listenOnPort(server, port);
  if (forUser) return listenOnPort(server, USER_PORT);
  for (let attempt = 0; attempt < 25; attempt++) {
    const p = RANDOM_PORT_MIN + Math.floor(Math.random() * RANDOM_PORT_SPAN);
    try {
      return await listenOnPort(server, p);
    } catch (err) {
      if (err?.code !== 'EADDRINUSE') throw err;
    }
  }
  throw new Error('serve.mjs: could not bind a free port in 20000-32767');
}

function runMain() {
  const opts = parseArgs(process.argv.slice(2));
  const webDir = webDirDefault;
  const repoRoot = repoRootDefault;
  const distDir = join(webDir, 'dist');
  const vite = join(webDir, 'node_modules/vite/bin/vite.js');
  const r2ConfigPath = join(repoRoot, 'config/r2.json');
  const dataDir = resolveDataDir(repoRoot);

  let stopping = false;
  let buildChild = null;
  let buildPromise = null;
  let rebuildQueued = false;
  let lastBuiltFp = null;
  let pendingTimer = null;
  const watchers = new Map();
  let server = null;

  function stop(code) {
    if (stopping) return;
    stopping = true;
    process.exitCode = code;
    clearTimeout(pendingTimer);
    for (const w of watchers.values()) {
      try {
        w.close();
      } catch {
        // Ignore already-closed watchers.
      }
    }
    watchers.clear();
    if (buildChild) buildChild.kill('SIGTERM');
    if (server) {
      server.close();
      server.closeAllConnections?.();
    }
  }

  for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => stop(0));

  // `kill <npm's pid>` doesn't reach this script: npm exits without passing the
  // signal on, and this script is reparented. Notice that and stop too.
  const parent = process.ppid;
  setInterval(() => {
    if (process.ppid !== parent) stop(0);
  }, 1000).unref();

  function runOneShotBuild(reason) {
    if (stopping) return Promise.resolve(false);
    if (buildPromise) {
      rebuildQueued = true;
      return buildPromise;
    }
    const fpBefore = computeInputFingerprint(repoRoot);
    if (lastBuiltFp && fpBefore === lastBuiltFp && existsSync(join(distDir, 'index.html'))) {
      return Promise.resolve(true);
    }
    console.error(`serve: ${reason}; running one-shot vite build`);
    buildPromise = new Promise((resolveBuild) => {
      const child = spawn(
        process.execPath,
        [vite, 'build', '--configLoader', 'runner'],
        { cwd: webDir, stdio: 'inherit' },
      );
      buildChild = child;
      child.on('exit', (code, signal) => {
        if (buildChild === child) buildChild = null;
        buildPromise = null;
        if (stopping) {
          resolveBuild(false);
          return;
        }
        if (code === 0) {
          const fpAfter = computeInputFingerprint(repoRoot);
          if (fpAfter === fpBefore) {
            try {
              writeFileSync(join(distDir, FINGERPRINT_FILE), `${fpBefore}\n`, 'utf8');
              lastBuiltFp = fpBefore;
            } catch (e) {
              console.error(`serve: could not write ${FINGERPRINT_FILE} (${e.message})`);
            }
          } else {
            rebuildQueued = true;
          }
          resolveBuild(true);
        } else {
          console.error(`serve: vite build failed (${signal ?? code}); keeping last build`);
          resolveBuild(false);
        }
        if (rebuildQueued && !stopping) {
          rebuildQueued = false;
          scheduleBuild('changes arrived during build', SETTLE_MS);
        }
      });
    });
    return buildPromise;
  }

  function scheduleBuild(why, ms) {
    if (stopping) return;
    clearTimeout(pendingTimer);
    pendingTimer = setTimeout(() => {
      pendingTimer = null;
      void runOneShotBuild(why);
    }, ms);
  }

  function ensureRecursiveWatch(rel, settleMs) {
    if (watchers.has(rel)) return;
    const abs = join(repoRoot, rel);
    if (!existsSync(abs)) return;
    try {
      const w = watch(abs, { recursive: true }, (_event, name) => {
        if (name && basename(name).startsWith('.')) return;
        scheduleBuild(`${rel}/ changed`, settleMs);
      });
      w.on('error', () => {
        w.close();
        watchers.delete(rel);
      });
      watchers.set(rel, w);
    } catch (e) {
      console.error(`serve: can't watch ${rel}/ (${e.message}); restart to pick up changes there`);
    }
  }

  function startWatchers() {
    // Watch web/ non-recursively so node_modules/ and dist/ are never watched.
    try {
      const w = watch(webDir, (_event, name) => {
        if (!name || name.startsWith('.') || WEB_IGNORE.has(name)) return;
        if (name === 'src') {
          ensureRecursiveWatch('web/src', SETTLE_MS);
          scheduleBuild('web/src/ changed', SETTLE_MS);
        } else if (name === 'public') {
          ensureRecursiveWatch('web/public', 5000);
          scheduleBuild('web/public/ changed', 5000);
        } else {
          scheduleBuild(`web/${name} changed`, SETTLE_MS);
        }
      });
      w.on('error', (e) => console.error(`serve: web/ watch error (${e.message})`));
      watchers.set('web', w);
    } catch (e) {
      console.error(`serve: can't watch web/ (${e.message})`);
    }
    for (const { rel, settleMs } of RECURSIVE_INPUTS) {
      ensureRecursiveWatch(rel, settleMs);
    }
  }

  void (async () => {
    const initialFp = computeInputFingerprint(repoRoot);
    if (isDistFresh(distDir, initialFp)) {
      lastBuiltFp = initialFp;
      console.error('serve: dist/ is up to date; skipping initial build');
    } else {
      const ok = await runOneShotBuild('dist/ missing or stale');
      if (stopping) return;
      if (!ok) {
        console.error('serve: first build failed; exiting');
        stop(1);
        return;
      }
    }

    const handler = createHandler({
      distDir,
      r2ConfigPath,
      dataDir,
      waitForBuild: () => buildPromise,
    });
    server = createServer((req, res) => {
      void handler(req, res);
    });
    try {
      const boundPort = await bindServer(server, { port: opts.port });
      console.error(`serve: listening on http://localhost:${boundPort}/`);
    } catch (err) {
      console.error(`serve: failed to listen (${err.message})`);
      stop(1);
      return;
    }

    if (opts.watchEnabled) startWatchers();
  })();
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  runMain();
}
