import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect } from 'react';
import { toast } from 'sonner';

import {
  addPlaybackQueueEntry,
  claimPlaybackQueueEntry,
  clearPlaybackQueue,
  loadPlaybackQueue,
  movePlaybackQueueEntry,
  onPlaybackQueueChanged,
  removePlaybackQueueEntry,
  type PlaybackQueueEntry,
} from '@/bridge/playback-queue';
import type { PlaybackPlayer, PlaybackTarget } from '@/bridge/playback-session';
import { usePlaybackLauncher } from '@/features/playback/hooks/use-playback-launcher';
import {
  loadPlayableSong,
  preparePlayback,
  type PreparePlaybackInput,
} from '@/features/playback/mutations/use-prepare-playback-mutation';
import { t } from '@/i18n';
import { PLAYBACK_QUEUE, SONGS } from '@/shared/query-keys';
import type { Song } from '@/types/Song';

export function usePlaybackQueueQuery() {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: PLAYBACK_QUEUE, queryFn: loadPlaybackQueue });

  useEffect(() => {
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    void onPlaybackQueueChanged((entries) => {
      queryClient.setQueryData(PLAYBACK_QUEUE, entries);
    }).then((stop) => {
      if (cancelled) {
        stop();
        return undefined;
      }
      unlisten = stop;
      void queryClient.invalidateQueries({ queryKey: PLAYBACK_QUEUE });
      return undefined;
    });

    return () => {
      cancelled = true;
      unlisten?.();
    };
  }, [queryClient]);

  return query;
}

type AddPlaybackQueueEntryInput = PreparePlaybackInput & {
  position?: 'top' | 'bottom';
};

export function useAddPlaybackQueueEntry() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ song, tempo, keyOffset, position }: AddPlaybackQueueEntryInput) =>
      addPlaybackQueueEntry({
        fileHash: song.file_hash,
        sourceId: song.source_id,
        tempo,
        keyOffset,
        addToFront: position === 'top',
      }),
    onSuccess: (entries) => queryClient.setQueryData(PLAYBACK_QUEUE, entries),
    onError: (error: Error) =>
      toast.error(
        t('playbackQueue.usePlaybackQueue.couldNotAddSongToQueue', { value1: error.message }),
      ),
  });
}

export function useMovePlaybackQueueEntry() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ id, targetIndex }: { id: string; targetIndex: number }) =>
      movePlaybackQueueEntry(id, targetIndex),
    onMutate: async ({ id, targetIndex }) => {
      await queryClient.cancelQueries({ queryKey: PLAYBACK_QUEUE });
      const previous = queryClient.getQueryData<PlaybackQueueEntry[]>(PLAYBACK_QUEUE);
      if (previous !== undefined) {
        const entries = [...previous];
        const sourceIndex = entries.findIndex((entry) => entry.id === id);
        if (sourceIndex >= 0) {
          const [entry] = entries.splice(sourceIndex, 1);
          entries.splice(targetIndex, 0, entry);
          queryClient.setQueryData(PLAYBACK_QUEUE, entries);
        }
      }
      return { previous };
    },
    onSuccess: (entries) => queryClient.setQueryData(PLAYBACK_QUEUE, entries),
    onError: (error: Error, _input, context) => {
      if (context?.previous !== undefined) {
        queryClient.setQueryData(PLAYBACK_QUEUE, context.previous);
      }
      toast.error(
        t('playbackQueue.usePlaybackQueue.couldNotReorderQueue', { value1: error.message }),
      );
    },
  });
}

export function useRemovePlaybackQueueEntry() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: removePlaybackQueueEntry,
    onSuccess: (entries) => queryClient.setQueryData(PLAYBACK_QUEUE, entries),
    onError: (error: Error) =>
      toast.error(
        t('playbackQueue.usePlaybackQueue.couldNotRemoveSongFromQueue', { value1: error.message }),
      ),
  });
}

export function useClearPlaybackQueue() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: clearPlaybackQueue,
    onSuccess: (entries) => queryClient.setQueryData(PLAYBACK_QUEUE, entries),
    onError: (error: Error) =>
      toast.error(
        t('playbackQueue.usePlaybackQueue.couldNotClearQueue', { value1: error.message }),
      ),
  });
}

type StartInput = {
  entries: PlaybackQueueEntry[];
  target: PlaybackTarget;
  players: PlaybackPlayer[];
};

type NextSong =
  | { kind: 'start'; id: string; song: Song; entries: PlaybackQueueEntry[] }
  | { kind: 'taken' }
  | { kind: 'empty' };

/** The router's key of the screen shown now: each song opened gets its own. */
const screenKey = (): unknown => {
  const state: unknown = window.history.state;
  return typeof state === 'object' && state !== null && 'key' in state ? state.key : undefined;
};

/** Tells whether a song was opened in this window since the call. */
const watchForOtherPlayback = (): (() => boolean) => {
  const before = screenKey();
  return () => window.location.pathname === '/playback' && screenKey() !== before;
};

/**
 * Takes the first entry that can still be played out of the queue. Entries
 * before it whose song was replaced, removed or lost its analysis are dropped;
 * left in place, the first of them would keep every song behind it waiting. So
 * would one whose key or tempo cannot be changed: it plays as it is.
 */
async function takeNextSong(
  entries: PlaybackQueueEntry[],
  onSkipped: (entry: PlaybackQueueEntry, rest: PlaybackQueueEntry[]) => void,
  onUnchanged: (song: Song) => void,
  startedElsewhere: () => boolean = watchForOtherPlayback(),
): Promise<NextSong> {
  const entry = entries.at(0);
  if (entry === undefined) {
    return { kind: 'empty' };
  }
  const current = await loadPlayableSong(entry.song);
  const adjusted =
    current &&
    (await preparePlayback({
      song: current,
      tempo: entry.tempo,
      keyOffset: entry.keyOffset,
    }).catch(() => null));
  const song = adjusted ?? current;
  // A key change takes a while, long enough to start another song by hand:
  // that one must not be cut off. The entry stays in the queue.
  if (startedElsewhere()) {
    return { kind: 'taken' };
  }
  // The phone and the host (or the end of the last song) can ask for the
  // next song at once, each from its own copy of this hook: only the start
  // that takes the entry plays it, or the song started over a second time.
  const rest = await claimPlaybackQueueEntry(entry.id);
  if (rest === null) {
    return { kind: 'taken' };
  }
  if (song === null) {
    onSkipped(entry, rest);
    return takeNextSong(rest, onSkipped, onUnchanged, startedElsewhere);
  }
  if (adjusted === null) {
    onUnchanged(song);
  }
  return { kind: 'start', id: entry.id, song, entries: rest };
}

export function useStartNextPlaybackQueueSong(entries: PlaybackQueueEntry[]) {
  const queryClient = useQueryClient();
  const { launch, reserveTarget } = usePlaybackLauncher();
  const { mutate, isLoading } = useMutation({
    mutationFn: ({ entries: waiting }: StartInput) =>
      takeNextSong(
        waiting,
        (entry, rest) => {
          queryClient.setQueryData(PLAYBACK_QUEUE, rest);
          toast.error(
            t('playbackQueue.usePlaybackQueue.skippedUnavailableSong', { title: entry.song.title }),
          );
        },
        ({ title }) =>
          toast.error(t('playbackQueue.usePlaybackQueue.keyTempoNotChanged', { title })),
      ),
    onSuccess: (next, { target, players }) => {
      // The reserved tab is not closed: both starts reserve the same named
      // tab, which the start that took the entry is playing in.
      if (next.kind === 'taken') {
        return;
      }
      if (next.kind === 'empty') {
        target?.close();
        return;
      }
      const { id, song, entries: rest } = next;
      queryClient.setQueryData(PLAYBACK_QUEUE, rest);
      void launch(
        {
          song,
          queuePlayback: true,
          playbackId: id,
          players: players.length > 0 ? players : undefined,
        },
        target,
      );
    },
    onError: (error: Error, { target }) => {
      target?.close();
      toast.error(
        t('playbackQueue.usePlaybackQueue.couldNotStartQueuedSong', { value1: error.message }),
      );
    },
    // The song's saved key and tempo may have changed.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: SONGS });
    },
  });

  const playNext = useCallback(
    (players: PlaybackPlayer[] = []) => {
      if (entries.length === 0 || isLoading) {
        return;
      }
      const target = reserveTarget();
      if (target === undefined) {
        return;
      }
      mutate({ entries, target, players });
    },
    [entries, isLoading, mutate, reserveTarget],
  );

  return { playNext, isPreparing: isLoading };
}
