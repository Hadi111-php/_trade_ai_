import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, readFile, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createServer } from 'node:net';
import { once } from 'node:events';
import { fileURLToPath } from 'node:url';

const appDir = fileURLToPath(new URL('.', import.meta.url));
const temporaryHome = await mkdtemp(join(tmpdir(), 'termux-files-test-'));
const portServer = createServer();
portServer.listen(0, '127.0.0.1');
await once(portServer, 'listening');
const { port } = portServer.address();
await new Promise(resolve => portServer.close(resolve));

const sharedDir = join(temporaryHome, 'storage', 'shared');
const homeFolder = join(temporaryHome, 'documents');
const outsideFolder = join(tmpdir(), `termux-outside-${process.pid}`);
await mkdir(sharedDir, { recursive: true });
await mkdir(homeFolder, { recursive: true });
await mkdir(outsideFolder, { recursive: true });
await writeFile(join(sharedDir, 'phone-note.txt'), 'hello from Android shared storage');
await writeFile(join(homeFolder, 'termux-note.txt'), 'hello from Termux home');
await writeFile(join(outsideFolder, 'secret.txt'), 'must never be listed');
await symlink(outsideFolder, join(sharedDir, 'outside-link'));

const child = spawn(process.execPath, ['server.js'], {
  cwd: appDir,
  env: { ...process.env, HOME: temporaryHome, PORT: String(port) },
  stdio: ['ignore', 'pipe', 'pipe']
});
const base = `http://127.0.0.1:${port}`;
let childLogs = '';
child.stdout.on('data', chunk => { childLogs += chunk.toString(); });
child.stderr.on('data', chunk => { childLogs += chunk.toString(); });

async function waitReady() {
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error(`server exited early: ${childLogs}`);
    try {
      const response = await fetch(`${base}/api/files/roots`);
      if (response.ok) return;
    } catch { /* wait until the local server binds */ }
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  throw new Error(`server startup timed out: ${childLogs}`);
}

try {
  await waitReady();
  const rootsResponse = await fetch(`${base}/api/files/roots`);
  const roots = await rootsResponse.json();
  assert.equal(roots.roots.find(root => root.id === 'shared').available, true);

  const listing = await fetch(`${base}/api/files/list?root=shared&path=`).then(r => r.json());
  assert(listing.items.some(item => item.name === 'phone-note.txt' && item.type === 'file'));
  assert(listing.items.some(item => item.name === 'outside-link' && item.type === 'link'));

  const traversal = await fetch(`${base}/api/files/list?root=shared&path=..%2F..%2F..`);
  assert.equal(traversal.status, 400, 'path traversal is rejected');
  const symlinkTraversal = await fetch(`${base}/api/files/list?root=shared&path=outside-link`);
  assert.equal(symlinkTraversal.status, 400, 'symlink to outside root is rejected');
  const badOrigin = await fetch(`${base}/api/files/roots`, { headers: { Origin: 'http://evil.example' } });
  assert.equal(badOrigin.status, 403, 'cross-origin browser requests are rejected');

  const copied = await fetch(`${base}/api/files/transfer`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sourceRoot: 'shared', sourcePath: '', destinationRoot: 'termux', destinationPath: 'documents', items: ['phone-note.txt'], mode: 'copy' })
  });
  assert.equal(copied.status, 200);
  assert.equal(await readFile(join(homeFolder, 'phone-note.txt'), 'utf8'), 'hello from Android shared storage');
  assert.equal(await readFile(join(sharedDir, 'phone-note.txt'), 'utf8'), 'hello from Android shared storage', 'copy preserves source');

  const overwrite = await fetch(`${base}/api/files/transfer`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sourceRoot: 'shared', sourcePath: '', destinationRoot: 'termux', destinationPath: 'documents', items: ['phone-note.txt'], mode: 'copy' })
  });
  assert.equal(overwrite.status, 400, 'existing destination is never overwritten');

  await writeFile(join(sharedDir, 'move-me.txt'), 'move across roots');
  const moved = await fetch(`${base}/api/files/transfer`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sourceRoot: 'shared', sourcePath: '', destinationRoot: 'termux', destinationPath: 'documents', items: ['move-me.txt'], mode: 'move' })
  });
  assert.equal(moved.status, 200);
  assert.equal(await readFile(join(homeFolder, 'move-me.txt'), 'utf8'), 'move across roots');
  await assert.rejects(readFile(join(sharedDir, 'move-me.txt')), { code: 'ENOENT' }, 'move removes source after copy');
  console.log('Termux Files API: PASS (roots, list, traversal/symlink/origin protection, copy, move and no-overwrite)');
} finally {
  child.kill('SIGTERM');
  await once(child, 'exit').catch(() => {});
  await rm(temporaryHome, { recursive: true, force: true });
  await rm(outsideFolder, { recursive: true, force: true });
}
