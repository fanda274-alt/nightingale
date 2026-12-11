/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { MIN_SHADER_RENDER_SCALE, shaderRenderScale } from './shader-render-scale';

void test('small windows render shaders at full resolution', () => {
  assert.equal(shaderRenderScale(1280, 720), 1);
  assert.equal(shaderRenderScale(800, 600), 1);
  assert.equal(shaderRenderScale(0, 0), 1);
});

void test('1080p renders shaders at about 720p', () => {
  const scale = shaderRenderScale(1920, 1080);
  assert.equal(scale, 0.65);
  assert.ok(1920 * 1080 * scale * scale <= 1280 * 720);
});

void test('1440p and larger never go below half resolution', () => {
  assert.equal(shaderRenderScale(2560, 1440), 0.5);
  assert.equal(shaderRenderScale(3840, 2160), MIN_SHADER_RENDER_SCALE);
});

void test('render scale ignores invalid sizes', () => {
  assert.equal(shaderRenderScale(Number.NaN, 1080), 1);
});
