import { memo, type KeyboardEvent } from 'react';

import { Checkbox } from '@/shared/components/ui/checkbox';
import { cn } from '@/shared/utils/cn';

import { isHighlighted } from '../item-state';
import type { SongColumn } from '../song-columns';
import type { SongItemProps, SongListActions } from '../types';

type SongTableRowProps = {
  bestScore?: number;
  actions: SongListActions;
  columns: SongColumn[];
} & SongItemProps;

export const SongTableRow = memo(
  ({
    song,
    queueStatus,
    index,
    isFocused,
    isSelected,
    picking,
    picked,
    onSelect,
    bestScore,
    actions,
    columns,
  }: SongTableRowProps) => {
    const onKeyDown = (event: KeyboardEvent<HTMLTableRowElement>) => {
      if (event.key !== 'Enter' && event.key !== ' ') {
        return;
      }
      event.preventDefault();
      onSelect(song);
    };

    return (
      <tr
        tabIndex={0}
        data-song-index={index}
        aria-selected={picking ? picked : isSelected}
        onClick={() => onSelect(song)}
        onKeyDown={onKeyDown}
        className={cn(
          'cursor-pointer border-b border-border/70 outline-none [&>td]:bg-background [&>td]:transition-colors hover:[&>td]:bg-accent focus-visible:[&>td]:bg-primary/15',
          isHighlighted({ isFocused, isSelected, picking, picked }) &&
            '[&>td]:bg-primary/15 hover:[&>td]:bg-primary/20',
        )}
      >
        {picking ? (
          <td className="w-9 py-1.5 pr-0 pl-2 align-middle">
            <Checkbox
              checked={picked}
              tabIndex={-1}
              aria-hidden="true"
              className="pointer-events-none"
            />
          </td>
        ) : null}
        {columns.map((column) => (
          <td key={column.id} className={column.tdClassName}>
            {column.cell(song, queueStatus, bestScore, actions)}
          </td>
        ))}
      </tr>
    );
  },
);
