import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { gzipSync } from 'node:zlib';
import { afterAll, beforeAll, test } from 'vitest';

type ServeMod = {
  USER_PORT: number;
  FINGERPRINT_FILE: string;
  computeInputFingerprint: (repoRoot: string) => string;
  isDistFresh: (distDir: string, fp: string) => boolean;
  createHandler: (opts: {
    distDir: string;
    r2ConfigPath: string;
    dataDir: string;
    waitForBuild?: (() => Promise<unknown> | null) | null;
  }) => (req: IncomingMessage, res: ServerResponse) => Promise<void>;
  parseArgs: (argv: string[]) => { port: number | null; watchEnabled: boolean };
  bindServer: (
    server: ReturnType<typeof createServer>,
    opts?: { port?: number | null; env?: Record<string, string | undefined> },
  ) => Promise<number>;
};

let serve: ServeMod;
let root: string;
let distDir: string;
let dataDir: string;
let r2ConfigPath: string;
let baseUrl: string;
let server: ReturnType<typeof createServer>;
let activeBuild: Promise<void> | null = null;

beforeAll(async () => {
  const servePath = fileURLToPath(new URL('../serve.mjs', import.meta.url));
  serve = (await import(/* @vite-ignore */ pathToFileURL(servePath).href)) as ServeMod;

  root = mkdtempSync(join(tmpdir(), 'cosh-serve-test-'));
  distDir = join(root, 'web', 'dist');
  dataDir = join(root, 'data', 'private');
  r2ConfigPath = join(root, 'config', 'r2.json');

  mkdirSync(join(distDir, 'assets'), { recursive: true });
  mkdirSync(join(distDir, 'review-load'), { recursive: true });
  mkdirSync(join(root, 'config'), { recursive: true });
  mkdirSync(join(dataDir, 'feedback-people'), { recursive: true });
  mkdirSync(join(dataDir, 'review-threads', '2025H2'), { recursive: true });
  mkdirSync(join(dataDir, 'review-threads-v5', '2025H2'), { recursive: true });

  writeFileSync(join(distDir, 'index.html'), '<!doctype html><title>home</title>');
  writeFileSync(join(distDir, 'value.html'), '<!doctype html><title>value</title>');
  writeFileSync(join(distDir, 'review-load.html'), '<!doctype html><title>review-load</title>');
  writeFileSync(join(distDir, 'review-load', 'all.json'), '{"ok":true}');
  writeFileSync(join(distDir, '404.html'), '<!doctype html><main class="not-found">404</main>');
  writeFileSync(join(distDir, 'assets', 'app-abc123.js'), 'console.log(1);\n');
  writeFileSync(join(distDir, serve.FINGERPRINT_FILE), 'deadbeef\n');

  writeFileSync(
    r2ConfigPath,
    JSON.stringify({
      prefixes: {
        'review-feedback/people/v2': 'feedback-people',
        'review-feedback/threads/v4': 'review-threads',
      },
    }),
  );
  writeFileSync(
    join(dataDir, 'feedback-people', 'alice@example.com.json.gz'),
    gzipSync(Buffer.from('{"user":"alice"}')),
  );
  writeFileSync(
    join(dataDir, 'review-threads', '2025H2', 'alice@example.com.json.gz'),
    gzipSync(Buffer.from('{"v":4}')),
  );
  writeFileSync(
    join(dataDir, 'review-threads-v5', '2025H2', 'alice@example.com.json.gz'),
    gzipSync(Buffer.from('{"v":5}')),
  );

  const handler = serve.createHandler({
    distDir,
    r2ConfigPath,
    dataDir,
    waitForBuild: () => activeBuild,
  });
  server = createServer((req, res) => {
    void handler(req, res);
  });
  const port = await serve.bindServer(server, { env: { CLAUDECODE: '1' } });
  baseUrl = `http://127.0.0.1:${port}`;
});

afterAll(async () => {
  await new Promise<void>((res) => server?.close(() => res()));
  if (root) rmSync(root, { recursive: true, force: true });
});

test('serves static pages, extensionless HTML fallback even beside a same-named directory, and hashed assets with ETag', async () => {
  const home = await fetch(`${baseUrl}/`);
  assert.equal(home.status, 200);
  assert.match(home.headers.get('content-type') ?? '', /text\/html/);
  assert.equal(home.headers.get('cache-control'), 'no-cache');
  assert.equal(await home.text(), '<!doctype html><title>home</title>');

  const value = await fetch(`${baseUrl}/value`);
  assert.equal(value.status, 200);
  assert.equal(await value.text(), '<!doctype html><title>value</title>');

  // dist/review-load/ is a directory AND dist/review-load.html is a file.
  const loadPage = await fetch(`${baseUrl}/review-load`);
  assert.equal(loadPage.status, 200);
  assert.equal(await loadPage.text(), '<!doctype html><title>review-load</title>');

  const loadJson = await fetch(`${baseUrl}/review-load/all.json`);
  assert.equal(loadJson.status, 200);
  assert.match(loadJson.headers.get('content-type') ?? '', /application\/json/);
  assert.equal(await loadJson.text(), '{"ok":true}');

  const asset = await fetch(`${baseUrl}/assets/app-abc123.js`);
  assert.equal(asset.status, 200);
  assert.match(asset.headers.get('content-type') ?? '', /text\/javascript/);
  assert.match(asset.headers.get('cache-control') ?? '', /immutable/);
  const etag = asset.headers.get('etag');
  assert.ok(etag);

  const notMod = await fetch(`${baseUrl}/assets/app-abc123.js`, {
    headers: { 'If-None-Match': etag },
  });
  assert.equal(notMod.status, 304);

  const head = await fetch(`${baseUrl}/value`, { method: 'HEAD' });
  assert.equal(head.status, 200);
  assert.equal(await head.text(), '');

  const post = await fetch(`${baseUrl}/value`, { method: 'POST' });
  assert.equal(post.status, 405);
});

test('returns 404.html for unknown URLs, dotfiles, and traversal attempts', async () => {
  for (const p of ['/nope', '/no-such-page.html', '/assets/missing.js', '/.build-fingerprint', '/../../etc/passwd', '/review-load/']) {
    const res = await fetch(`${baseUrl}${p}`);
    assert.equal(res.status, 404, p);
    assert.match(await res.text(), /not-found/, p);
  }
  const badPct = await fetch(`${baseUrl}/%E0%A4%A`);
  assert.equal(badPct.status, 400);
});

test('serves local /r2/ gzipped files, rereads r2.json per request, and rejects bad paths', async () => {
  const person = await fetch(`${baseUrl}/r2/review-feedback/people/v2/alice%40example.com.json?v=1`);
  assert.equal(person.status, 200);
  assert.equal(person.headers.get('content-type'), 'application/json');
  assert.equal(person.headers.get('cache-control'), 'no-cache');
  assert.deepEqual(await person.json(), { user: 'alice' });

  const missing = await fetch(`${baseUrl}/r2/review-feedback/people/v2/nobody@example.com.json`);
  assert.equal(missing.status, 404);
  assert.match(await missing.text(), /feedback-people\//);

  const badR2 = await fetch(`${baseUrl}/r2/review-feedback/people/v2/../../etc/passwd`);
  assert.equal(badR2.status, 404);

  // Move prefix in r2.json without restarting the server.
  writeFileSync(
    r2ConfigPath,
    JSON.stringify({
      prefixes: {
        'review-feedback/people/v2': 'feedback-people',
        'review-feedback/threads/v5': 'review-threads-v5',
      },
    }),
  );
  const v5 = await fetch(`${baseUrl}/r2/review-feedback/threads/v5/2025H2/alice@example.com.json`);
  assert.equal(v5.status, 200);
  assert.deepEqual(await v5.json(), { v: 5 });
});

test('waits for an in-flight rebuild before serving static files', async () => {
  let finishBuild!: () => void;
  activeBuild = new Promise<void>((r) => {
    finishBuild = r;
  });
  let settled = false;
  const reqPromise = fetch(`${baseUrl}/value`).then((res) => {
    settled = true;
    return res;
  });
  // Yield to the event loop without sleeping: /r2/ must still answer while static waits.
  const r2Res = await fetch(`${baseUrl}/r2/review-feedback/people/v2/alice@example.com.json`);
  assert.equal(r2Res.status, 200);
  assert.equal(settled, false);

  finishBuild();
  activeBuild = null;
  const staticRes = await reqPromise;
  assert.equal(staticRes.status, 200);
  assert.equal(settled, true);
});

test('input fingerprint tracks inputs and ignores dist, node_modules, test and serve.mjs', () => {
  const repo = mkdtempSync(join(tmpdir(), 'cosh-fp-test-'));
  try {
    mkdirSync(join(repo, 'web', 'src'), { recursive: true });
    mkdirSync(join(repo, 'web', 'dist'), { recursive: true });
    mkdirSync(join(repo, 'web', 'node_modules', 'pkg'), { recursive: true });
    mkdirSync(join(repo, 'web', 'test'), { recursive: true });
    mkdirSync(join(repo, 'summaries'), { recursive: true });
    writeFileSync(join(repo, 'web', 'index.html'), '<h1>v1</h1>');
    writeFileSync(join(repo, 'web', 'src', 'a.ts'), 'export const x = 1;');
    writeFileSync(join(repo, 'summaries', 's.json'), '{}');

    const fp1 = serve.computeInputFingerprint(repo);
    assert.equal(serve.isDistFresh(join(repo, 'web', 'dist'), fp1), false);

    // Ignored files do not change the fingerprint.
    writeFileSync(join(repo, 'web', 'dist', 'index.html'), '<h1>built</h1>');
    writeFileSync(join(repo, 'web', 'dist', serve.FINGERPRINT_FILE), `${fp1}\n`);
    writeFileSync(join(repo, 'web', 'node_modules', 'pkg', 'x.js'), '1');
    writeFileSync(join(repo, 'web', 'test', 't.test.ts'), '1');
    writeFileSync(join(repo, 'web', 'serve.mjs'), '// changed');
    assert.equal(serve.computeInputFingerprint(repo), fp1);
    assert.equal(serve.isDistFresh(join(repo, 'web', 'dist'), fp1), true);

    // Real input change invalidates freshness.
    writeFileSync(join(repo, 'summaries', 's.json'), '{"updated":true}');
    const fp2 = serve.computeInputFingerprint(repo);
    assert.notEqual(fp2, fp1);
    assert.equal(serve.isDistFresh(join(repo, 'web', 'dist'), fp2), false);
  } finally {
    rmSync(repo, { recursive: true, force: true });
  }
});

test('parseArgs validates --port and rejects port 0', () => {
  assert.deepEqual(serve.parseArgs([]), { port: null, watchEnabled: true });
  assert.deepEqual(serve.parseArgs(['--port', '7212', '--no-watch']), { port: 7212, watchEnabled: false });
  assert.deepEqual(serve.parseArgs(['--port=25000']), { port: 25000, watchEnabled: true });
  assert.throws(() => serve.parseArgs(['--port', '0']));
  assert.throws(() => serve.parseArgs(['--unknown']));
});
