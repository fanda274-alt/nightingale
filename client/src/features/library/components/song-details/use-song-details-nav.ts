import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

import { useDialog } from '@/features/menu/hooks/use-dialog';
import { useDialogNav } from '@/features/menu/hooks/use-dialog-nav';
import type { NavAction } from '@/features/menu/hooks/use-nav-input';
import { useMenuFocus } from '@/features/menu/providers/menu-focus-context';

import {
  getDetailsFocusables,
  getNavigationRows,
  isModalOpen,
  sameRows,
  type NavigationRow,
} from './nav-dom';

export function useSongDetailsNav(onClose: () => void) {
  const { focus, setFocus, actionsRef } = useMenuFocus();
  const { mode } = useDialog();
  const detailsRef = useRef<HTMLElement>(null);
  const [navigationRows, setNavigationRows] = useState<NavigationRow[]>([
    { size: 1, horizontal: false },
  ]);

  const closeDetails = () => {
    setFocus((previous) => ({
      ...previous,
      active: true,
      panel: 'songList',
      source: 'nav',
    }));
    onClose();
  };

  const detailsPanelOpen = mode === null && focus.panel === 'songDetails';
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
    onAction: (segment, slot, action) => isModalOpen() || panelAction(segment, slot, action),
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

    return () => {
      actions.hasSongDetails = false;
      setFocus((previous) => {
        if (previous.panel !== 'songDetails') {
          return previous;
        }
        return { ...previous, panel: 'songList', active: true, source: 'nav' };
      });
    };
  }, [actionsRef, setFocus]);

  // Buttons appear or get enabled after mount (analysis finishing, the key
  // landing, playback preparing), so keep the gamepad rows in step with the DOM;
  // rows measured once at mount left new buttons unreachable.
  useLayoutEffect(() => {
    const container = detailsRef.current;
    const measure = () => {
      const nextRows = getNavigationRows(getDetailsFocusables(container));
      setNavigationRows((currentRows) =>
        sameRows(currentRows, nextRows) ? currentRows : nextRows,
      );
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

  useEffect(() => {
    const focusables = getDetailsFocusables(detailsRef.current);
    focusables.forEach((element) => delete element.dataset.songDetailsFocused);
    if (!focus.active || !detailsPanelOpen) {
      return;
    }

    const target = focusables.at(focusedIndex);
    if (!target) {
      return;
    }
    target.dataset.songDetailsFocused = 'true';
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: 'nearest' });
  }, [detailsPanelOpen, focus.active, focusedIndex]);

  /** Moves the panel's focus ring to `element` where it sits in the rows now. */
  const focusElement = (element: HTMLElement) => {
    let index = getDetailsFocusables(detailsRef.current).indexOf(element);
    if (index < 0) {
      return;
    }
    for (const [segment, row] of navigationRows.entries()) {
      if (index < row.size) {
        focusSegment(segment, index);
        return;
      }
      index -= row.size;
    }
  };

  return { detailsRef, closeDetails, focusElement };
}
