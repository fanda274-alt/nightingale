/// <reference types="node" />

// Lets `node --test` run the client's plain TypeScript modules: maps the `@/`
// alias to src/, resolves extensionless imports to .ts files and loads JSON.
// Node strips the types itself; modules that need JSX or a real DOM are not covered.
import { register } from 'node:module';

register('./resolve-hooks.ts', import.meta.url);

// i18n touches `window` and `document` on import and on language changes.
Object.assign(globalThis, {
  window: new EventTarget(),
  document: { documentElement: { lang: 'en', dir: 'ltr' } },
});
