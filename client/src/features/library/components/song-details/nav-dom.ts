import { DIALOG_FOCUSABLE_SELECTOR } from '@/features/menu/hooks/use-dialog-nav';

const NAV_GROUP_SELECTOR = '[data-song-details-nav-group]';
const MODAL_SELECTOR = '[data-slot="dialog-content"], [data-slot="alert-dialog-content"]';

/**
 * True while a modal opened from the panel (multiplayer setup, clear queue)
 * is up. Those keep their own open state, so the panel must check the DOM to
 * leave the controller to them.
 */
export function isModalOpen(): boolean {
  return document.querySelector(MODAL_SELECTOR) !== null;
}

export type NavigationRow = {
  size: number;
  horizontal: boolean;
};

export function getDetailsFocusables(container: HTMLElement | null): HTMLElement[] {
  if (!container) {
    return [];
  }
  return Array.from(container.querySelectorAll<HTMLElement>(DIALOG_FOCUSABLE_SELECTOR)).filter(
    (element) => element.offsetWidth > 0 || element.offsetHeight > 0,
  );
}

export function getNavigationRows(focusables: HTMLElement[]): NavigationRow[] {
  const rows: NavigationRow[] = [];
  let previousGroup: Element | null = null;

  focusables.forEach((element) => {
    const group = element.closest(NAV_GROUP_SELECTOR);
    if (group && group === previousGroup) {
      rows[rows.length - 1].size += 1;
    } else {
      rows.push({ size: 1, horizontal: group !== null });
    }
    previousGroup = group;
  });

  return rows.length > 0 ? rows : [{ size: 1, horizontal: false }];
}

/** The row and the place in it of the panel's `index`th control. */
export function navigationPosition(
  rows: readonly NavigationRow[],
  index: number,
): { segment: number; slot: number } | null {
  let slot = index;
  for (const [segment, row] of rows.entries()) {
    if (slot >= 0 && slot < row.size) {
      return { segment, slot };
    }
    slot -= row.size;
  }
  return null;
}
