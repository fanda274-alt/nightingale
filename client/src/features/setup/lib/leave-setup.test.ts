import assert from 'node:assert/strict';
import { test } from 'node:test';

import { leaveSetup } from './leave-setup';

void test('an app that is already set up is not closed by leaving the setup dialog', () => {
  for (const exitSupported of [true, false]) {
    assert.equal(leaveSetup('init', true, exitSupported), 'close');
    assert.equal(leaveSetup('changedatafolder', true, exitSupported), 'close');
    assert.equal(leaveSetup('finish', true, exitSupported), 'close');
  }
});

void test('without a finished setup, leaving quits the app where it can', () => {
  for (const step of ['init', 'changedatafolder', 'dependencies', 'error'] as const) {
    assert.equal(leaveSetup(step, false, true), 'exit');
    assert.equal(leaveSetup(step, false, false), 'stay');
  }
});

void test('a setup that runs again or failed is not left half done', () => {
  assert.equal(leaveSetup('dependencies', true, true), 'exit');
  assert.equal(leaveSetup('error', true, false), 'stay');
});
