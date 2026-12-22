/// <reference types="node" />
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { placeRing, type Ring } from './ring';

const button = (name: string, play = false) => ({
  name,
  isConnected: true,
  matches: () => play,
});
type Button = ReturnType<typeof button>;

const drawnOn = (control: Button, focusables: Button[]): Ring<Button> => ({
  control,
  home: control,
  focusables,
  shown: true,
});

const close = button('close');
const cancel = button('cancel analysis');
const slower = button('slower');
const faster = button('faster');
const play = button('play', true);

void test('the ring goes to Play, not to the tempo, when an analysis ends', () => {
  const last = drawnOn(cancel, [close, cancel]);
  cancel.isConnected = false;
  assert.equal(placeRing(last, [close, slower, faster, play], 1)?.control, play);
  // Nothing to play yet: the button that took its place gets the ring.
  assert.equal(placeRing(last, [close, slower], 1)?.control, slower);
});

void test('the ring stays on its control when others appear above it', () => {
  const last = drawnOn(play, [close, play]);
  assert.equal(placeRing(last, [close, slower, faster, play], 1)?.control, play);
});

void test('a control that is disabled for a moment gets the ring back', () => {
  const during = placeRing(drawnOn(play, [close, slower, play]), [close, slower], 1);
  assert.equal(during?.control, slower);
  assert.equal(placeRing(during, [close, slower, play], 1)?.control, play);
});

void test('without a change the ring follows the arrow keys', () => {
  const controls = [close, slower, play];
  assert.equal(placeRing(drawnOn(play, controls), controls, 0)?.control, close);
  assert.equal(placeRing(null, controls, 2)?.control, play);
});
