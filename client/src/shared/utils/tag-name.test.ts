/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { tagName } from './tag-name';

void test('the placeholder of an untagged song is no name', () => {
  assert.equal(tagName('Unknown Album'), '');
  assert.equal(tagName('Unknown Artist'), '');
  assert.equal(tagName('아이유'), '아이유');
});
