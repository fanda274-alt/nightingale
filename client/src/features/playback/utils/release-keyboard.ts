import type { SyntheticEvent } from 'react';

/**
 * Hands the keyboard back to the player after a slider was used with the mouse
 * or a finger. A focused slider keeps Escape, Enter and the arrows for itself.
 */
export const releaseKeyboard = (event: SyntheticEvent<HTMLInputElement>): void =>
  event.currentTarget.blur();
