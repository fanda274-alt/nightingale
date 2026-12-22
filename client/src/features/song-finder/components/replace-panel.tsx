import { useEffect, useState } from 'react';

import { CandidateTable } from '@/features/song-finder/components/candidate-table';
import { errorLabelKey } from '@/features/song-finder/lib/labels';
import {
  useReplaceSongJob,
  useSearchSongs,
} from '@/features/song-finder/queries/use-song-finder-actions';
import { t } from '@/i18n';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/shared/components/ui/alert-dialog';
import { Spinner } from '@/shared/components/ui/spinner';
import type { SongFinderCandidate } from '@/types/SongFinderCandidate';
import type { SongFinderJobView } from '@/types/SongFinderJobView';

type ReplacePanelProps = {
  job: SongFinderJobView;
  onReplaced: () => void;
};

/** The job's other search results; picking one downloads it instead. */
export const ReplacePanel = ({ job, onReplaced }: ReplacePanelProps) => {
  const { mutate: search, data: searched, isPending: searching } = useSearchSongs();
  const { mutate: replace, isPending: replacing } = useReplaceSongJob();
  const [confirming, setConfirming] = useState<SongFinderCandidate | null>(null);
  const needsSearch = job.candidates.length === 0;

  useEffect(() => {
    if (needsSearch) {
      search({ query: job.query, mode: job.mode });
    }
  }, [needsSearch, job.query, job.mode, search]);

  const candidates = needsSearch ? (searched?.candidates ?? []) : job.candidates;

  const replaceWith = (candidate: SongFinderCandidate) => {
    replace({ id: job.id, candidate }, { onSuccess: onReplaced });
  };

  const pick = (candidate: SongFinderCandidate) => {
    if (job.filePath === null && job.replaces === null) {
      replaceWith(candidate);
    } else {
      setConfirming(candidate);
    }
  };

  return (
    <div className="mt-2 rounded-md border p-2">
      {searching && (
        <output className="flex items-center gap-2 text-sm text-muted-foreground">
          <Spinner />
          {t('songFinder.search.searching')}
        </output>
      )}
      {searched !== undefined && searched.error !== null && (
        <p className="text-sm text-destructive">{t(errorLabelKey(searched.error.code))}</p>
      )}
      {candidates.length > 0 && (
        <CandidateTable
          candidates={candidates}
          actionLabel="songFinder.actions.choose"
          disabled={replacing}
          onPick={pick}
        />
      )}

      <AlertDialog
        open={confirming !== null}
        onOpenChange={(open) => {
          if (!open) {
            setConfirming(null);
          }
        }}
      >
        <AlertDialogContent data-nav-passthrough>
          <AlertDialogHeader>
            <AlertDialogTitle>{t('songFinder.replace.confirmTitle')}</AlertDialogTitle>
            <AlertDialogDescription>
              {t('songFinder.replace.confirmDescription', { title: confirming?.title ?? '' })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('common.actions.cancel')}</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              onClick={() => {
                if (confirming !== null) {
                  replaceWith(confirming);
                }
              }}
            >
              {t('songFinder.replace.confirm')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
};
