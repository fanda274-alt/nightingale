import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

import { useDialog } from '@/features/menu/hooks/use-dialog';
import { useDialogNav } from '@/features/menu/hooks/use-dialog-nav';
import type { NavAction } from '@/features/menu/hooks/use-nav-input';
import { useMenuFocus } from '@/features/menu/providers/menu-focus-context';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';

import {
  getDetailsFocusables,
  getNavigationRows,
  isModalOpen,
  navigationPosition,
} from './nav-dom';
import { drawRing, placeRing, sameElements, type Ring } from './ring';

export function useSongDetailsNav(onClose: () => void) {
  const { focus, setFocus, actionsRef } = useMenuFocus();
  const { mode } = useDialog();
  const detailsRef = useRef<HTMLElement>(null);
  const [focusables, setFocusables] = useState<HTMLElement[]>([]);
  const ringRef = useRef<Ring | null>(null);

  const closeDetails = () => {
    setFocus((previous) => ({
      ...previous,
      active: true,
      panel: 'songList',
      source: 'nav',
    }));
    onClose();
  };
  const closeDetailsRef = useLatestRef(closeDetails);

  const detailsPanelOpen = mode === null && focus.panel === 'songDetails';
  const navigationRows = useMemo(() => getNavigationRows(focusables), [focusables]);
  const navigationStops = useMemo(() => navigationRows.map((row) => row.size), [navigationRows]);
  const focusableCount = useMemo(
    () => navigationRows.reduce((total, row) => total + row.size, 0),
    [navigationRows],
  );

  const { focusedIndex, focusSegment } = useDialogNav({
    open: detailsPanelOpen,
    itemCount: focusableCount,
    stops: navigationStops,
    containerRef: detailsRef,
    resetOnOpen: false,
    onBack: closeDetails,
    // The modal's own navigation handles the press; acting here as well
    // re-clicked the button that opened it (Cancel reopened "clear queue")
    // and back closed the whole panel behind the modal.
    onAction: (segment, slot, action) => {
      if (isModalOpen()) {
        return true;
      }
      if (ringRef.current) {
        ringRef.current.home = ringRef.current.control;
      }
      return panelAction(segment, slot, action);
    },
  });

  function panelAction(segment: number, slot: number, action: NavAction): boolean {
    setFocus((previous) => ({ ...previous, active: true, source: 'nav' }));

    const horizontalRow = navigationRows[segment]?.horizontal ?? false;
    if (horizontalRow && action.right) {
      return false;
    }
    if (horizontalRow && action.left && slot > 0) {
      return false;
    }

    if (action.left) {
      setFocus((previous) => ({
        ...previous,
        active: true,
        panel: 'songList',
        source: 'nav',
      }));
      if (!window.matchMedia('(min-width: 1280px)').matches) {
        onClose();
      }
      return true;
    }

    return action.right;
  }

  useEffect(() => {
    const actions = actionsRef.current;
    actions.hasSongDetails = true;
    actions.onDetailsBack = () => closeDetailsRef.current();

    return () => {
      actions.hasSongDetails = false;
      actions.onDetailsBack = null;
      setFocus((previous) => {
        if (previous.panel !== 'songDetails') {
          return previous;
        }
        return { ...previous, panel: 'songList', active: true, source: 'nav' };
      });
    };
  }, [actionsRef, closeDetailsRef, setFocus]);

  // Buttons appear or get enabled after mount (analysis finishing, the key
  // landing, playback preparing), so keep the gamepad rows in step with the DOM;
  // buttons measured once at mount left new ones unreachable.
  useLayoutEffect(() => {
    const container = detailsRef.current;
    const measure = () => {
      const next = getDetailsFocusables(container);
      setFocusables((current) => (sameElements(current, next) ? current : next));
    };

    measure();
    if (!container) {
      return undefined;
    }
    const observer = new MutationObserver(measure);
    observer.observe(container, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['disabled', 'hidden', 'style', 'class', 'data-disabled'],
    });
    return () => observer.disconnect();
  }, []);

  /** Moves the panel's focus ring to `element` where it sits in the rows now. */
  const focusElement = useCallback(
    (element: HTMLElement) => {
      const index = getDetailsFocusables(detailsRef.current).indexOf(element);
      const position = navigationPosition(navigationRows, index);
      if (position) {
        focusSegment(position.segment, position.slot);
      }
    },
    [focusSegment, navigationRows],
  );

  useEffect(() => {
    const last = ringRef.current;
    if (last) {
      delete last.control.dataset.songDetailsFocused;
    }
    if (!focus.active || !detailsPanelOpen) {
      ringRef.current = last && { ...last, shown: false };
      return;
    }

    // Read anew: a queued song moved with the keys lands before the rows follow.
    const controls = getDetailsFocusables(detailsRef.current);
    const ring = placeRing(last, controls, focusedIndex);
    if (!ring) {
      return;
    }
    ringRef.current = ring;
    if (ring.control !== controls.at(focusedIndex)) {
      focusElement(ring.control);
    }
    drawRing(ring, last, detailsRef.current);
  }, [detailsPanelOpen, focus.active, focusedIndex, focusElement]);

  return { detailsRef, closeDetails, focusElement };
}
