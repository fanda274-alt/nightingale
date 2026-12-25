import { useEffect, useRef, type RefObject } from 'react';

import {
  DIALOG_FOCUSABLE_SELECTOR,
  isSingleLineTextField,
} from '@/features/menu/hooks/use-dialog-nav';
import { useNavInput, type NavAction } from '@/features/menu/hooks/use-nav-input';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';

const TEXT_FIELDS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);

const isInactiveTab = (el: HTMLElement): boolean =>
  el.getAttribute('role') === 'tab' && el.getAttribute('aria-selected') !== 'true';

function visibleFocusables(scope: HTMLElement): HTMLElement[] {
  return Array.from(scope.querySelectorAll<HTMLElement>(DIALOG_FOCUSABLE_SELECTOR)).filter(
    (el) => (el.offsetWidth > 0 || el.offsetHeight > 0) && !isInactiveTab(el),
  );
}

function openDialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[role="alertdialog"], [role="dialog"]');
}

function focusAt(items: HTMLElement[], index: number) {
  const target = items.at(Math.min(items.length - 1, Math.max(0, index)));
  if (target) {
    target.focus();
    target.scrollIntoView({ block: 'nearest' });
  }
}

function moveFocus(scope: HTMLElement, active: Element | null, delta: number) {
  const items = visibleFocusables(scope);
  const index = active instanceof HTMLElement ? items.indexOf(active) : -1;
  let next = index + delta;
  if (index < 0) {
    next = delta > 0 ? 0 : items.length - 1;
  }
  focusAt(items, next);
}

/** The control used last, and its place among the page's controls. */
type FocusPlace = { element: HTMLElement; index: number };

/** Goes back to the control used last, or to the one now in its place. */
function restoreFocus(root: HTMLElement, place: FocusPlace) {
  const items = visibleFocusables(root);
  const index = items.indexOf(place.element);
  focusAt(items, index < 0 ? place.index : index);
}

function pressKey(target: HTMLElement, key: string) {
  target.dispatchEvent(new window.KeyboardEvent('keydown', { key, bubbles: true }));
}

function isTab(el: Element | null): el is HTMLElement {
  return el instanceof HTMLElement && el.getAttribute('role') === 'tab';
}

function handleBack(dialog: HTMLElement | null, onBack: () => void) {
  if (dialog) {
    pressKey(dialog, 'Escape');
  } else {
    onBack();
  }
}

function handleMove(action: NavAction, scope: HTMLElement, active: Element | null) {
  if ((action.left || action.right) && isTab(active)) {
    pressKey(active, action.left ? 'ArrowLeft' : 'ArrowRight');
  } else if (action.up || action.left) {
    moveFocus(scope, active, -1);
  } else if (action.down || action.right) {
    moveFocus(scope, active, 1);
  }
}

function arrowAction(key: string): NavAction | null {
  const up = key === 'ArrowUp';
  const down = key === 'ArrowDown';
  const left = key === 'ArrowLeft';
  const right = key === 'ArrowRight';
  return up || down || left || right
    ? { up, down, left, right, confirm: false, back: false }
    : null;
}

function keepsArrowKey(target: HTMLElement, action: NavAction): boolean {
  if (isSingleLineTextField(target)) {
    return action.left || action.right;
  }
  if (target instanceof HTMLTextAreaElement) {
    if (action.up) {
      return target.value.slice(0, target.selectionStart).includes('\n');
    }
    if (action.down) {
      return target.value.slice(target.selectionEnd).includes('\n');
    }
    return true;
  }
  return TEXT_FIELDS.has(target.tagName);
}

function handleNav(action: NavAction, root: HTMLElement, onBack: () => void) {
  const dialog = openDialog();
  const scope = dialog ?? root;
  const active = document.activeElement;

  if (action.back) {
    handleBack(dialog, onBack);
  } else if (action.confirm) {
    if (active instanceof HTMLElement && scope.contains(active)) {
      active.click();
    }
  } else {
    handleMove(action, scope, active);
  }
}

export function useSongFinderNav(rootRef: RefObject<HTMLElement | null>, onBack: () => void) {
  const onBackRef = useLatestRef(onBack);
  const lastPlaceRef = useRef<FocusPlace | null>(null);

  useNavInput((action) => {
    const root = rootRef.current;
    if (!root) {
      return;
    }
    // A closed dialog, or a pressed button that went away or was disabled,
    // leaves nothing focused: the next arrow started over at the Close button
    // and Back left the page.
    const lastPlace = lastPlaceRef.current;
    const focusLost = document.activeElement === document.body && openDialog() === null;
    if (focusLost && lastPlace !== null && !action.confirm) {
      restoreFocus(root, lastPlace);
      return;
    }
    handleNav(action, root, onBackRef.current);
  });

  useEffect(() => {
    const root = rootRef.current;
    if (!root) {
      return undefined;
    }
    const onFocusIn = ({ target }: FocusEvent) => {
      if (target instanceof HTMLElement) {
        lastPlaceRef.current = {
          element: target,
          index: visibleFocusables(root).indexOf(target),
        };
      }
    };
    root.addEventListener('focusin', onFocusIn);
    return () => root.removeEventListener('focusin', onFocusIn);
  }, [rootRef]);

  useEffect(() => {
    const root = rootRef.current;
    if (!root) {
      return undefined;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target;
      if (
        event.key !== 'Escape' ||
        event.defaultPrevented ||
        event.isComposing ||
        !(target instanceof Element) ||
        target.tagName === 'SELECT'
      ) {
        return;
      }
      event.preventDefault();
      if (TEXT_FIELDS.has(target.tagName)) {
        // Leave the field first, for the Close button at the top: typed text is
        // lost with the page.
        moveFocus(root, null, 1);
      } else {
        onBackRef.current();
      }
    };
    root.addEventListener('keydown', onKeyDown);
    return () => root.removeEventListener('keydown', onKeyDown);
  }, [rootRef, onBackRef]);

  useEffect(() => {
    const onArrowKey = (event: KeyboardEvent) => {
      const root = rootRef.current;
      const action = arrowAction(event.key);
      const target = event.target;
      if (!root || action === null || event.defaultPrevented || !(target instanceof HTMLElement)) {
        return;
      }
      const scope = openDialog() ?? root;
      if (!scope.contains(target) || keepsArrowKey(target, action)) {
        return;
      }
      event.preventDefault();
      handleMove(action, scope, target);
    };
    document.addEventListener('keydown', onArrowKey);
    return () => document.removeEventListener('keydown', onArrowKey);
  }, [rootRef]);
}
