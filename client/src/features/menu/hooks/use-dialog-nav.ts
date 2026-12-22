import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react';

import type { NavAction } from '@/app/providers/nav-input-context';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';

import { followStop } from './follow-stop';
import { dispatchMenuKeyFromNav, isInsideMenuOrListbox } from './menu-nav/dom';
import { useNavInput } from './use-nav-input';

/**
 * Focusables that confirm/back can target. Must stay in sync with how dialogs
 * lay out controls; scope `containerRef` so order matches your `stops` / counts.
 */
export const DIALOG_FOCUSABLE_SELECTOR = [
  'button:not([disabled])',
  'input:not([disabled])',
  // Radix mounts a hidden native select beside its trigger for a moment.
  'select:not([disabled]):not([aria-hidden="true"])',
  'textarea:not([disabled])',
  'a[href]',
  '[role="combobox"]:not([disabled])',
  '[role="slider"]:not([data-disabled])',
].join(', ');

/** Ignore confirm on the first frames after open (avoids acting on the same press that opened the dialog). */
const CONFIRM_DEBOUNCE_MS = 150;

const SINGLE_LINE_TEXT_TYPES = new Set(['text', 'search', 'url', 'email', 'tel', 'password']);

/** Text fields where up/down have no editing role, so they can move between rows. */
export const isSingleLineTextField = (el: EventTarget | null | undefined): el is HTMLInputElement =>
  el instanceof HTMLInputElement && SINGLE_LINE_TEXT_TYPES.has(el.type);

function getVisibleFocusables(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(DIALOG_FOCUSABLE_SELECTOR)).filter(
    (el) => el.offsetWidth > 0 || el.offsetHeight > 0,
  );
}

/**
 * Maps (segment, slot) to a single index into `getVisibleFocusables` order.
 * `segmentSizes[i]` = number of focusables in vertical segment (row) `i`.
 */
function flatIndexFromSegmentLayout(
  segmentSizes: readonly number[],
  segmentIndex: number,
  slotWithinSegment: number,
): number {
  let flat = 0;
  for (let s = 0; s < segmentIndex; s++) {
    flat += segmentSizes[s] ?? 0;
  }
  return flat + slotWithinSegment;
}

/** Inverse of {@link flatIndexFromSegmentLayout}; `null` when the index is outside the layout. */
function segmentPositionFromFlatIndex(
  segmentSizes: readonly number[],
  flatIndex: number,
): { segment: number; slot: number } | null {
  let start = 0;
  for (const [segment, size] of segmentSizes.entries()) {
    if (flatIndex >= start && flatIndex < start + size) {
      return { segment, slot: flatIndex - start };
    }
    start += size;
  }
  return null;
}

const stepSegment = (segment: number, segmentCount: number, up: boolean): number => {
  if (up) {
    return segment <= 0 ? segmentCount - 1 : segment - 1;
  }
  return segment >= segmentCount - 1 ? 0 : segment + 1;
};

export type UseDialogNavOptions = {
  open: boolean;
  /**
   * When `stops` is omitted: number of single-focusable segments (typical
   * horizontal Cancel / OK strip). Each item is one focusable in order under
   * `containerRef`.
   */
  itemCount: number;
  /**
   * When set: each value is how many consecutive focusables form one vertical
   * “segment”. Up/down move between segments; left/right move within a segment
   * when its size is greater than 1. Sum of entries must match focusables
   * under `containerRef` in DOM order.
   */
  stops?: number[];
  /**
   * Names of the `stops`, for a surface whose rows come and go while it is
   * open: the ring then stays on its row instead of on its number. Keep the
   * array stable between renders.
   */
  stopNames?: readonly string[];
  onBack: () => void;
  /** If set, called on confirm instead of clicking the focused element. */
  onConfirm?: (flatIndex: number) => void;
  /**
   * Optional per-segment hook fired before default navigation handling. Return
   * `true` to mark the action as consumed and skip default segment movement
   * / confirm / click. Use for segments that need custom value adjustment
   * (sliders, steppers) where left/right shouldn't traverse focusables.
   */
  onAction?: (segment: number, slot: number, action: NavAction) => boolean | void;
  /** Root used to resolve focusables and optional `.click()` on confirm. */
  containerRef?: RefObject<HTMLElement | null>;
  /** Keep the previous virtual focus when an existing surface is temporarily covered. */
  resetOnOpen?: boolean;
};

type OpenTransitionSetters = {
  setSegment: (value: number) => void;
  setSlot: (value: number) => void;
};

function useOpenTransition(
  open: boolean,
  resetOnOpen: boolean,
  setters: OpenTransitionSetters,
): boolean {
  const [wasOpen, setWasOpen] = useState(open);
  const justOpened = open && !wasOpen;

  if (open !== wasOpen) {
    setWasOpen(open);
    if (open && resetOnOpen) {
      setters.setSegment(0);
      setters.setSlot(0);
    }
  }

  return justOpened;
}

function useStopNames(
  stopNames: readonly string[] | undefined,
  segmentIndex: number,
  { setSegment, setSlot }: OpenTransitionSetters,
): void {
  const [knownNames, setKnownNames] = useState(stopNames);

  if (stopNames === knownNames) {
    return;
  }
  setKnownNames(stopNames);
  if (!stopNames || !knownNames) {
    return;
  }
  const row = Math.min(segmentIndex, knownNames.length - 1);
  const next = followStop(knownNames, stopNames, row);
  setSegment(next);
  if (stopNames[next] !== knownNames[row]) {
    setSlot(0);
  }
}

const shouldResetDialog = (value: boolean | undefined): boolean => value !== false;

const visibleFocusIndex = (open: boolean, index: number): number => (open ? index : 0);

const dialogSegments = (stops: number[] | undefined, itemCount: number): number[] =>
  stops ?? Array.from({ length: itemCount }, () => 1);

type DialogPositionInput = {
  justOpened: boolean;
  resetOnOpen: boolean;
  segmentIndex: number;
  slotInSegment: number;
  segmentSizes: readonly number[];
};

function clampDialogPosition(input: DialogPositionInput) {
  const segmentCount = input.segmentSizes.length;
  const segment =
    input.justOpened && input.resetOnOpen
      ? 0
      : Math.min(Math.max(0, input.segmentIndex), Math.max(0, segmentCount - 1));
  const slotCount = input.segmentSizes[segment] ?? 1;
  const slot =
    input.justOpened && input.resetOnOpen
      ? 0
      : Math.min(Math.max(0, input.slotInSegment), slotCount - 1);

  return { segment, slot, slotCount };
}

/**
 * Gamepad / keyboard-style navigation for modal dialogs subscribed to
 * {@link NavInputContext}. Drives a virtual focus ring via `focusedIndex` or
 * `isFocused`, and performs confirm/back by clicking the matching element or
 * calling `onConfirm`.
 *
 * **Two layouts**
 *
 * 1. **Uniform strip** — only `itemCount` (no `stops`). Behaves like a single
 *    row: left/right wrap between items; up/down also move between items.
 *    Use when you have N buttons in one row.
 *
 * 2. **Segmented rows** — pass `stops: [2, 1, 1, …]`. Each number is the
 *    width of one row. Up/down change row; left/right move inside a row when
 *    width > 1.
 */
export function useDialogNav({
  open,
  itemCount,
  onConfirm,
  onBack,
  onAction,
  stops,
  stopNames,
  containerRef,
  resetOnOpen,
}: UseDialogNavOptions) {
  const shouldResetOnOpen = shouldResetDialog(resetOnOpen);
  const segmentSizes = useMemo(() => dialogSegments(stops, itemCount), [stops, itemCount]);

  const segmentCount = segmentSizes.length;

  const [segmentIndex, setSegmentIndex] = useState(0);
  const [slotInSegment, setSlotInSegment] = useState(0);

  const onBackRef = useLatestRef(onBack);
  const onConfirmRef = useLatestRef(onConfirm);
  const onActionRef = useLatestRef(onAction);

  const justOpened = useOpenTransition(open, shouldResetOnOpen, {
    setSegment: setSegmentIndex,
    setSlot: setSlotInSegment,
  });
  useStopNames(stopNames, segmentIndex, {
    setSegment: setSegmentIndex,
    setSlot: setSlotInSegment,
  });

  const openedAtMsRef = useRef(0);

  useEffect(() => {
    if (open) {
      openedAtMsRef.current = performance.now();
    }
  }, [open]);

  const {
    segment: clampedSegmentIndex,
    slot: clampedSlot,
    slotCount: slotsThisSegment,
  } = clampDialogPosition({
    justOpened,
    resetOnOpen: shouldResetOnOpen,
    segmentIndex,
    slotInSegment,
    segmentSizes,
  });

  const flatFocusedIndex = flatIndexFromSegmentLayout(
    segmentSizes,
    clampedSegmentIndex,
    clampedSlot,
  );

  const useSegmentedHorizontalNav = Boolean(stops);

  useEffect(() => {
    if (!open || !containerRef?.current) {
      return;
    }
    const target = getVisibleFocusables(containerRef.current).at(flatFocusedIndex);
    target?.scrollIntoView({ block: 'nearest' });
    if (isSingleLineTextField(target)) {
      target.focus();
    }
  }, [open, flatFocusedIndex, containerRef]);

  const segmentSizesRef = useLatestRef(segmentSizes);

  useEffect(() => {
    if (!open) {
      return undefined;
    }

    const fieldPosition = (target: EventTarget | null) => {
      const container = containerRef?.current;
      if (!container || !isSingleLineTextField(target) || !container.contains(target)) {
        return null;
      }
      const index = getVisibleFocusables(container).indexOf(target);
      const position = segmentPositionFromFlatIndex(segmentSizesRef.current, index);
      return position === null ? null : { field: target, ...position };
    };

    const onFocusIn = (event: FocusEvent) => {
      const position = fieldPosition(event.target);
      if (position !== null) {
        setSegmentIndex(position.segment);
        setSlotInSegment(position.slot);
      }
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') {
        return;
      }
      const position = fieldPosition(event.target);
      if (position === null) {
        return;
      }
      event.preventDefault();
      position.field.blur();
      setSegmentIndex(
        stepSegment(position.segment, segmentSizesRef.current.length, event.key === 'ArrowUp'),
      );
      setSlotInSegment(0);
    };

    document.addEventListener('focusin', onFocusIn);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('focusin', onFocusIn);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open, containerRef, segmentSizesRef]);

  const handleNav = useCallback(
    (action: NavAction) => {
      if (!open || segmentCount === 0) {
        return;
      }

      const active = document.activeElement;
      if (isInsideMenuOrListbox(active)) {
        if (active instanceof HTMLElement) {
          dispatchMenuKeyFromNav(active, action);
        }
        return;
      }

      if (onActionRef.current?.(clampedSegmentIndex, clampedSlot, action) === true) {
        return;
      }

      const handleConfirmOrBack = (): boolean => {
        if (action.back) {
          onBackRef.current();
          return true;
        }
        if (!action.confirm) {
          return false;
        }
        if (performance.now() - openedAtMsRef.current < CONFIRM_DEBOUNCE_MS) {
          return true;
        }
        if (onConfirmRef.current) {
          onConfirmRef.current(flatFocusedIndex);
        } else if (containerRef?.current) {
          getVisibleFocusables(containerRef.current)[flatFocusedIndex]?.click();
        }
        return true;
      };

      const handleHorizontal = (): boolean => {
        if (!action.left && !action.right) {
          return false;
        }
        const delta = action.left ? -1 : 1;
        if (useSegmentedHorizontalNav && slotsThisSegment > 1) {
          setSlotInSegment((prev) => Math.min(slotsThisSegment - 1, Math.max(0, prev + delta)));
        } else if (!useSegmentedHorizontalNav) {
          setSegmentIndex((prev) => (prev + delta + segmentCount) % segmentCount);
        }
        return true;
      };

      const handleVertical = (): void => {
        if (action.up || action.down) {
          setSegmentIndex((prev) =>
            stepSegment(Math.min(prev, segmentCount - 1), segmentCount, action.up),
          );
          setSlotInSegment(0);
        }
      };

      if (handleConfirmOrBack() || handleHorizontal()) {
        return;
      }
      handleVertical();
    },
    [
      open,
      segmentCount,
      clampedSegmentIndex,
      clampedSlot,
      flatFocusedIndex,
      slotsThisSegment,
      useSegmentedHorizontalNav,
      containerRef,
      onActionRef,
      onBackRef,
      onConfirmRef,
    ],
  );

  useNavInput(handleNav);

  const focusSegment = useCallback(
    (segment: number, slot: number = 0) => {
      if (!open) {
        return;
      }
      const nextSegment = Math.min(Math.max(0, segment), Math.max(0, segmentCount - 1));
      const nextSlots = segmentSizes[nextSegment] ?? 1;
      setSegmentIndex(nextSegment);
      setSlotInSegment(Math.min(Math.max(0, slot), nextSlots - 1));
    },
    [open, segmentCount, segmentSizes],
  );

  return {
    /** Index into the in-order list of focusables under `containerRef`. */
    focusedIndex: visibleFocusIndex(open, flatFocusedIndex),
    /** For segmented layouts: `isFocused(row, column)` with `stops`-shaped coordinates. */
    isFocused: (segment: number, slot: number = 0): boolean =>
      open && clampedSegmentIndex === segment && clampedSlot === slot,
    /** Move the virtual focus ring from pointer/focus interactions. */
    focusSegment,
  };
}
