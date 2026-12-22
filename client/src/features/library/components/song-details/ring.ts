const PLAY_SELECTOR = '[data-song-details-play]';

export const sameElements = <T>(a: readonly T[], b: readonly T[]): boolean =>
  a.length === b.length && a.every((element, index) => element === b[index]);

type Control = { isConnected: boolean; matches: (selector: string) => boolean };

/** Where the ring was last drawn, and among which of the panel's controls. */
export type Ring<T extends Control = HTMLElement> = {
  control: T;
  /** Where the ring goes back to, once that control is enabled again. */
  home: T;
  focusables: readonly T[];
  shown: boolean;
};

/**
 * Where the ring belongs: on the `index`th control, unless the panel's buttons
 * changed since it was drawn. Then it stays on its control, and moves to Play
 * when that one is gone ("Cancel analysis" once a song is ready).
 */
export function placeRing<T extends Control>(
  last: Ring<T> | null,
  focusables: readonly T[],
  index: number,
): Ring<T> | null {
  const at = (control: T | undefined, home = control): Ring<T> | null =>
    control && home ? { control, home, focusables, shown: true } : null;

  const numbered = focusables.at(index);
  if (last === null || sameElements(last.focusables, focusables)) {
    return at(numbered);
  }
  if (focusables.includes(last.home)) {
    return at(last.home);
  }
  return last.home.isConnected
    ? at(numbered, last.home)
    : at(focusables.find((element) => element.matches(PLAY_SELECTOR)) ?? numbered);
}

/**
 * Marks the ringed control and focuses it. Buttons that changed under the ring
 * don't pull the focus out of the search field or a dialog over the panel.
 */
export function drawRing(ring: Ring, last: Ring | null, container: HTMLElement | null): void {
  ring.control.dataset.songDetailsFocused = 'true';

  const movedByKeys =
    last?.shown !== true ||
    (last.control !== ring.control && sameElements(last.focusables, ring.focusables));
  const active = document.activeElement;
  const focusOutside = active !== document.body && container?.contains(active) !== true;
  if (!movedByKeys && focusOutside) {
    return;
  }
  ring.control.focus({ preventScroll: true });
  ring.control.scrollIntoView({ block: 'nearest' });
}
