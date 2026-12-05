#!/usr/bin/env node

import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const root = resolve(import.meta.dirname, '..');
const args = process.argv.slice(2);
assert.ok(args.length === 0 || (args.length === 2 && args[0] === '--artifact-dir' && args[1].length > 0),
  'usage: test-packed.mjs [--artifact-dir DIRECTORY]');
const artifactDir = args.length ? resolve(args[1]) : null;
if (artifactDir !== null) mkdirSync(artifactDir); // Require a fresh export directory.
const temp = mkdtempSync(join(tmpdir(), 'vcp-webmcp-pack-'));
try {
  execFileSync('npm', ['run', 'prepack'], {
    cwd: root,
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe']
  });
  const packResults = JSON.parse(
    execFileSync('npm', ['pack', '--ignore-scripts', '--json', '--pack-destination', temp], {
      cwd: root,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe']
    })
  );
  assert.ok(Array.isArray(packResults) && packResults.length === 1, 'npm pack must return exactly one artifact');
  const [packed] = packResults;
  assert.equal(packed.name, '@creedspace/vcp-sdk');
  assert.ok(packed.integrity.startsWith('sha512-'));
  assert.equal(typeof packed.filename, 'string');
  assert.ok(packed.filename === basename(packed.filename) &&
    !packed.filename.includes('\\') && !packed.filename.includes('\0') &&
    packed.filename.length > 4 && packed.filename.endsWith('.tgz'), 'invalid tarball filename');
  const tarball = join(temp, packed.filename);
  const tarballBytes = readFileSync(tarball);
  execFileSync('tar', ['-xzf', '-', '-C', temp], { input: tarballBytes });
  const packageJson = JSON.parse(readFileSync(join(temp, 'package', 'package.json'), 'utf8'));
  assert.deepEqual(packageJson.files, ['dist', 'README.md', 'LICENSE']);
  const module = await import(pathToFileURL(join(temp, 'package', 'dist', 'index.js')));
  assert.equal(typeof module.registerVCPTools, 'function');

  const signals = [];
  globalThis.document = {
    modelContext: {
      async registerTool(_tool, options) {
        signals.push(options.signal);
      }
    }
  };
  const registration = await module.registerVCPTools();
  assert.equal(registration.api, 'document');
  assert.ok(registration.registered.length > 0);
  assert.equal(registration.failed.length, 0);
  assert.ok(signals.every((signal) => !signal.aborted));
  registration.cleanup();
  assert.ok(signals.every((signal) => signal.aborted));
  registration.cleanup();
  if (artifactDir !== null) {
    const exported = join(artifactDir, packed.filename);
    writeFileSync(exported, tarballBytes, { flag: 'wx' });
    assert.deepEqual(readFileSync(exported), tarballBytes);
  }
  console.log(
    `Packed WebMCP artifact passed: ${packed.filename}, ${registration.registered.length} tools.`
  );
} finally {
  delete globalThis.document;
  rmSync(temp, { recursive: true, force: true });
}
