/// <reference types="node" />

import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

// A label, heading or hint is tied to its control only through matching ids.
// An earlier key rename turned some control ids into i18n-style names, so the
// `<Label htmlFor>` pointed at nothing: clicking the label did not focus the
// control and screen readers announced the field without its name.
const srcDir = fileURLToPath(new URL('../', import.meta.url));
const REFERENCE = /\b(htmlFor|aria-labelledby|aria-describedby|aria-controls)=("[^"]*"|\{[^}]*\})/g;
const ID = /\bid=("[^"]*"|\{[^}]*\})/g;

const tsxFiles = (dir: string): string[] =>
  readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) {
      return tsxFiles(path);
    }
    return entry.name.endsWith('.tsx') ? [path] : [];
  });

void test('every htmlFor and aria id reference names an id in the same component file', () => {
  const broken: string[] = [];
  for (const file of tsxFiles(srcDir)) {
    const source = readFileSync(file, 'utf8');
    const ids = new Set(
      [...source.matchAll(ID)].flatMap(([, value]) =>
        value.startsWith('"') ? value.slice(1, -1).split(/\s+/) : [value],
      ),
    );
    for (const [, attribute, value] of source.matchAll(REFERENCE)) {
      const wanted = value.startsWith('"') ? value.slice(1, -1).split(/\s+/) : [value];
      for (const id of wanted.filter((candidate) => !ids.has(candidate))) {
        broken.push(`${relative(srcDir, file)}: ${attribute} ${id}`);
      }
    }
  }
  assert.deepEqual(broken, []);
});
