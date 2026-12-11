/// <reference types="node" />

import { existsSync, statSync } from 'node:fs';
import type { LoadHook, ResolveHook } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

const srcDir = fileURLToPath(new URL('../', import.meta.url));
const EXTENSIONS = ['.ts', '.tsx', '/index.ts', '/index.tsx'];

const isFile = (path: string) => existsSync(path) && statSync(path).isFile();

function withExtension(path: string): string | null {
  if (isFile(path)) {
    return path;
  }
  const ext = EXTENSIONS.find((candidate) => isFile(path + candidate));
  return ext === undefined ? null : path + ext;
}

function localPath(specifier: string, parentURL: string | undefined): string | null {
  if (specifier.startsWith('@/')) {
    return srcDir + specifier.slice(2);
  }
  const relative = specifier.startsWith('./') || specifier.startsWith('../');
  if (relative && parentURL?.startsWith('file:') === true) {
    return fileURLToPath(new URL(specifier, parentURL));
  }
  return null;
}

export const resolve: ResolveHook = (specifier, context, nextResolve) => {
  const base = localPath(specifier, context.parentURL);
  const found = base === null ? null : withExtension(base);
  return nextResolve(found === null ? specifier : pathToFileURL(found).href, context);
};

export const load: LoadHook = (url, context, nextLoad) =>
  nextLoad(
    url,
    url.endsWith('.json') ? { ...context, importAttributes: { type: 'json' } } : context,
  );
