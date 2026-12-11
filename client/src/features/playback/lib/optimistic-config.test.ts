/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { optimisticConfig } from './optimistic-config';

type Config = { mic_active: boolean; mic_monitoring: boolean };

void test('a second change in one handler keeps the first', () => {
  const rendered: Config = { mic_active: false, mic_monitoring: false };
  let cache: Config | undefined = rendered;
  // Both calls happen before React renders again: `rendered` stays the old config.
  cache = optimisticConfig(cache, rendered, { mic_monitoring: true }) ?? undefined;
  cache = optimisticConfig(cache, rendered, { mic_active: true }) ?? undefined;
  assert.deepEqual(cache, { mic_active: true, mic_monitoring: true });
});

void test('falls back to the rendered config, and to nothing before one is loaded', () => {
  const rendered: Config = { mic_active: false, mic_monitoring: true };
  assert.deepEqual(optimisticConfig(undefined, rendered, { mic_active: true }), {
    mic_active: true,
    mic_monitoring: true,
  });
  assert.equal(optimisticConfig<Config>(undefined, null, { mic_active: true }), null);
});
