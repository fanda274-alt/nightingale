import { useCallback } from 'react';

import { useDialog, type AnalysisReset, type DialogMode } from '@/features/menu/hooks/use-dialog';
import { useDialogNav } from '@/features/menu/hooks/use-dialog-nav';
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
import { cn } from '@/shared/utils/cn';

const RING = 'ring-2 ring-primary';
const NO_FOCUS_RING = 'focus-visible:ring-0 focus-visible:border-transparent';

const analysisReset = (mode: DialogMode): AnalysisReset | null =>
  typeof mode === 'object' && mode !== null && mode.mode === 'reset-analysis' ? mode.reset : null;

const focusClass = (open: boolean, focusedIndex: number, index: number): string =>
  cn(NO_FOCUS_RING, open && focusedIndex === index && RING);

const resetDescription = ({ kind, songTitle }: AnalysisReset): string => {
  if (kind === 'full-reanalysis') {
    return songTitle === undefined
      ? t('library.resetAnalysis.fullReanalysisFiltered')
      : t('library.resetAnalysis.fullReanalysisSong', { title: songTitle });
  }
  return songTitle === undefined
    ? t('library.resetAnalysis.deleteCacheFiltered')
    : t('library.resetAnalysis.deleteCacheSong', { title: songTitle });
};

export const ResetAnalysisDialog = () => {
  const { close, mode } = useDialog();
  const reset = analysisReset(mode);
  const open = reset !== null;

  const confirm = useCallback(() => {
    reset?.run();
    close();
  }, [reset, close]);

  const { focusedIndex } = useDialogNav({
    open,
    itemCount: 2,
    onConfirm: (index) => (index === 0 ? close() : confirm()),
    onBack: close,
  });

  return (
    <AlertDialog open={open} onOpenChange={close}>
      <AlertDialogContent onEscapeKeyDown={(e) => e.preventDefault()}>
        <AlertDialogHeader>
          <AlertDialogTitle>
            {reset?.kind === 'full-reanalysis'
              ? t('library.resetAnalysis.fullReanalysisTitle')
              : t('library.resetAnalysis.deleteCacheTitle')}
          </AlertDialogTitle>
          <AlertDialogDescription>{reset ? resetDescription(reset) : ''}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel onClick={close} className={focusClass(open, focusedIndex, 0)}>
            {t('common.actions.cancel')}
          </AlertDialogCancel>
          <AlertDialogAction
            variant="destructive"
            onClick={confirm}
            className={focusClass(open, focusedIndex, 1)}
          >
            {reset?.kind === 'full-reanalysis'
              ? t('library.songDetails.songActions.fullReanalysis')
              : t('library.songDetails.songActions.deleteCache')}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
};
