import type { SongItemProps } from './types';

type HighlightState = Pick<SongItemProps, 'isFocused' | 'isSelected' | 'picking' | 'picked'>;

/** Rows and cards stand out when focused, open in the details panel, or picked. */
export const isHighlighted = ({ isFocused, isSelected, picking, picked }: HighlightState) =>
  isFocused || isSelected || (picking && picked);
