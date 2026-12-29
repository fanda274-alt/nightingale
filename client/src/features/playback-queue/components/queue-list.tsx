import {
  DndContext,
  MouseSensor,
  PointerSensor,
  TouchSensor,
  closestCenter,
  useSensor,
  useSensors,
  type DragEndEvent,
  type DraggableAttributes,
  type DraggableSyntheticListeners,
} from '@dnd-kit/core';
import { SortableContext, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { GripVerticalIcon, Trash2Icon } from 'lucide-react';
import { useState, type KeyboardEvent } from 'react';
import { flushSync } from 'react-dom';

import type { PlaybackQueueEntry } from '@/bridge/playback-queue';
import { AlbumArt } from '@/features/library/components/song/album-art';
import { t } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import { cn } from '@/shared/utils/cn';
import { tagName } from '@/shared/utils/tag-name';

type QueueListProps = {
  entries: PlaybackQueueEntry[];
  disabled: boolean;
  onMove: (input: { id: string; targetIndex: number }, options?: { onSettled: () => void }) => void;
  onRemove: (id: string) => void;
  /**
   * Phones have no room for a grip and no cursor, so the whole row drags. The
   * desktop sidebar keeps a dedicated handle instead.
   */
  dragFromRow?: boolean;
  /** Called with the handle of a song moved with the arrow keys each time it lands in a new place. */
  onFocusHandle?: (handle: HTMLElement) => void;
};

/**
 * A song picked up from its handle with Enter: the arrows move it to `index`
 * and Enter drops it there. Once dropped, `picked` is false until the move is
 * saved.
 */
type KeyboardMove = { id: string; index: number; picked: boolean };

const placeMoved = (
  entries: PlaybackQueueEntry[],
  move: KeyboardMove | null,
): PlaybackQueueEntry[] => {
  const from = move === null ? -1 : entries.findIndex((entry) => entry.id === move.id);
  if (move === null || from < 0) {
    return entries;
  }
  const shown = [...entries];
  const [entry] = shown.splice(from, 1);
  shown.splice(move.index, 0, entry);
  return shown;
};

type MoveHandleProps = {
  title: string;
  disabled: boolean;
  picked: boolean;
  attributes: DraggableAttributes;
  listeners: DraggableSyntheticListeners;
  onPick: () => void;
  onStep: (delta: number) => void;
  onDrop: (keep: boolean) => void;
  onFocusHandle?: (handle: HTMLElement) => void;
};

function MoveHandle({
  title,
  disabled,
  picked,
  attributes,
  listeners,
  onPick,
  onStep,
  onDrop,
  onFocusHandle,
}: MoveHandleProps) {
  // The row's node moves to its new place, and a moved node loses focus.
  const moveWith = (handle: HTMLButtonElement, change: () => void) => {
    flushSync(change);
    handle.focus({ preventScroll: true });
    onFocusHandle?.(handle);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (!picked) {
      return;
    }
    const handle = event.currentTarget;
    if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      event.preventDefault();
      const delta = event.key === 'ArrowUp' ? -1 : 1;
      moveWith(handle, () => onStep(delta));
    } else if (event.key === 'Enter') {
      event.preventDefault();
      onDrop(true);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      moveWith(handle, () => onDrop(false));
    }
  };

  return (
    <button
      type="button"
      disabled={disabled}
      className={cn(
        '-ml-1 grid size-6 shrink-0 touch-none cursor-grab place-items-center rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary active:cursor-grabbing disabled:cursor-not-allowed disabled:opacity-50',
        picked && 'bg-primary text-primary-foreground hover:text-primary-foreground',
      )}
      aria-label={title}
      title={t('playbackQueue.queueList.dragToReorder')}
      {...attributes}
      {...listeners}
      aria-pressed={picked}
      data-nav-passthrough={picked ? '' : undefined}
      onClick={(event) => {
        if (event.detail !== 0) {
          return;
        }
        if (picked) {
          onDrop(true);
        } else {
          event.currentTarget.focus();
          onPick();
        }
      }}
      onKeyDown={onKeyDown}
      onBlur={(event) => {
        if (picked && event.relatedTarget !== null) {
          onDrop(false);
        }
      }}
    >
      <GripVerticalIcon className="size-4" />
    </button>
  );
}

type QueueItemProps = {
  entry: PlaybackQueueEntry;
  index: number;
  disabled: boolean;
  onRemove: (id: string) => void;
  dragFromRow: boolean;
  picked: boolean;
  onPick: (id: string) => void;
  onStep: (delta: number) => void;
  onDrop: (keep: boolean) => void;
  onFocusHandle?: (handle: HTMLElement) => void;
};

function QueueItem({
  entry,
  index,
  disabled,
  onRemove,
  dragFromRow,
  picked,
  onPick,
  onStep,
  onDrop,
  onFocusHandle,
}: QueueItemProps) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({
    id: entry.id,
    disabled,
  });
  const rowDrag = dragFromRow
    ? {
        ...listeners,
        tabIndex: disabled ? undefined : 0,
        'aria-label': t('playbackQueue.reorderLabel', { title: entry.song.title }),
        title: t('playbackQueue.queueList.dragToReorder'),
      }
    : {};

  return (
    <li
      ref={setNodeRef}
      style={{ transform: CSS.Transform.toString(transform), transition }}
      className={cn(
        'flex items-center gap-2 bg-background py-2 first:pt-0 last:pb-0',
        isDragging && 'relative z-10 opacity-60',
        dragFromRow && 'focus-visible:ring-2 focus-visible:ring-primary focus-visible:outline-none',
        dragFromRow && (disabled ? 'cursor-default' : 'cursor-grab active:cursor-grabbing'),
      )}
      {...rowDrag}
    >
      {dragFromRow ? null : (
        <MoveHandle
          title={t('playbackQueue.reorderLabel', { title: entry.song.title })}
          disabled={disabled}
          picked={picked}
          attributes={attributes}
          listeners={listeners}
          onPick={() => onPick(entry.id)}
          onStep={onStep}
          onDrop={onDrop}
          onFocusHandle={onFocusHandle}
        />
      )}
      <AlbumArt song={entry.song} className="size-10 rounded-sm" displaySize={40} />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center text-sm font-medium">
          <p className="truncate">{entry.song.title}</p>
          {index === 0 ? (
            <span className="shrink-0 text-xs font-medium text-primary">
              {t('playbackQueue.queueList.nextUp')}
            </span>
          ) : null}
        </div>
        <p className="truncate text-xs text-muted-foreground">
          {tagName(entry.song.artist) || '—'}
        </p>
      </div>
      <Button
        variant="ghost"
        size="icon-lg"
        disabled={disabled}
        onClick={() => onRemove(entry.id)}
        aria-label={t('playbackQueue.removeLabel', { title: entry.song.title })}
      >
        <Trash2Icon />
      </Button>
    </li>
  );
}

export function QueueList({
  entries,
  disabled,
  onMove,
  onRemove,
  dragFromRow = false,
  onFocusHandle,
}: QueueListProps) {
  const [move, setMove] = useState<KeyboardMove | null>(null);
  const shown = placeMoved(entries, move);

  const pickMove = (id: string) => {
    setMove({ id, index: entries.findIndex((entry) => entry.id === id), picked: true });
  };

  const stepMove = (delta: number) => {
    setMove(
      (current) =>
        current && {
          ...current,
          index: Math.min(Math.max(0, current.index + delta), entries.length - 1),
        },
    );
  };

  const dropMove = (keep: boolean) => {
    if (move === null) {
      return;
    }
    const from = entries.findIndex((entry) => entry.id === move.id);
    if (!keep || from < 0 || from === move.index) {
      setMove(null);
      return;
    }
    setMove({ ...move, picked: false });
    onMove(
      { id: move.id, targetIndex: move.index },
      { onSettled: () => setMove((current) => (current?.picked === true ? current : null)) },
    );
  };

  const pointerSensor = useSensor(PointerSensor, { activationConstraint: { distance: 6 } });
  const mouseSensor = useSensor(MouseSensor, { activationConstraint: { distance: 6 } });
  // A short hold keeps a row drag from fighting the page scroll on touch.
  const touchSensor = useSensor(TouchSensor, {
    activationConstraint: { delay: 200, tolerance: 8 },
  });
  const sensors = useSensors(...(dragFromRow ? [mouseSensor, touchSensor] : [pointerSensor]));
  const finishDrag = ({ active, over }: DragEndEvent) => {
    if (over === null || active.id === over.id) {
      return;
    }
    const targetIndex = entries.findIndex((entry) => entry.id === over.id);
    if (targetIndex >= 0) {
      onMove({ id: String(active.id), targetIndex });
    }
  };

  if (entries.length === 0) {
    return (
      <p className="py-8 text-center text-sm text-muted-foreground">
        {t('playbackQueue.queueList.queueIsEmpty')}
      </p>
    );
  }

  return (
    <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={finishDrag}>
      <SortableContext
        items={shown.map((entry) => entry.id)}
        strategy={verticalListSortingStrategy}
      >
        <ol className="divide-y">
          {shown.map((entry, index) => (
            <QueueItem
              key={entry.id}
              entry={entry}
              index={index}
              disabled={disabled}
              onRemove={onRemove}
              dragFromRow={dragFromRow}
              picked={move?.id === entry.id && move.picked}
              onPick={pickMove}
              onStep={stepMove}
              onDrop={dropMove}
              onFocusHandle={onFocusHandle}
            />
          ))}
        </ol>
      </SortableContext>
    </DndContext>
  );
}
