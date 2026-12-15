/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

// Checks what `npm pack` would publish: the built client and nothing else,
// every file the client imports inside the tarball, and no import of a
// package (the client has no dependency). Run after `npm run build:lib`.

import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join, normalize } from 'node:path';

const report = JSON.parse(
  execFileSync('npm', ['pack', '--dry-run', '--json', '--ignore-scripts'], {
    encoding: 'utf8',
  }),
)[0];
const files = new Set(report.files.map(file => normalize(file.path)));
const problems = [];

for (const needed of [
  'package.json',
  'README.md',
  'LICENSE',
  'lib/client/index.js',
  'lib/client/index.d.ts',
]) {
  if (!files.has(needed)) problems.push(`missing from the tarball: ${needed}`);
}

for (const file of files) {
  const allowed =
    file.startsWith('lib/') || ['package.json', 'README.md', 'LICENSE'].includes(file);
  if (!allowed) problems.push(`not meant to be published: ${file}`);
  if (file.includes('__tests__')) problems.push(`a test in the tarball: ${file}`);
}

const manifest = JSON.parse(readFileSync('package.json', 'utf8'));
if (manifest.private) problems.push('package.json is private');
if (Object.keys(manifest.dependencies ?? {}).length) {
  problems.push('the client has no dependency: package.json lists some');
}
for (const [subpath, target] of Object.entries(manifest.exports)) {
  for (const path of typeof target === 'string' ? [target] : Object.values(target)) {
    if (!files.has(normalize(path))) {
      problems.push(`exports["${subpath}"] names ${path}, which is not in the tarball`);
    }
  }
}

const specifier = /(?:from\s+|import\s*\(\s*|^\s*import\s+)['"]([^'"]+)['"]/gm;
for (const file of files) {
  if (!file.startsWith('lib/') || !/\.(js|d\.ts)$/.test(file)) continue;
  // Comments quote import lines as examples: only code is read.
  const code = readFileSync(file, 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  for (const [, name] of code.matchAll(specifier)) {
    if (!name.startsWith('.')) {
      problems.push(`${file} imports the package ${name}`);
      continue;
    }
    const target = normalize(join(dirname(file), name));
    const found = file.endsWith('.d.ts')
      ? files.has(target) || files.has(target.replace(/\.js$/, '.d.ts'))
      : files.has(target);
    if (!found) problems.push(`${file} imports ${name}, which is not in the tarball`);
  }
}

if (problems.length) {
  console.error(problems.join('\n'));
  process.exit(1);
}
console.log(
  `${report.name}@${report.version}: ${files.size} files, ${report.size} bytes packed, nothing missing`,
);
