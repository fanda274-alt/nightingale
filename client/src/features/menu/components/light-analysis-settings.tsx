import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { toast } from 'sonner';

import { answerLightAnalysisSettings, lightAnalysisSettingsSuggested } from '@/bridge/config';
import { isAppReady } from '@/bridge/setup';
import { useDialog } from '@/features/menu/hooks/use-dialog';
import { useDialogNav } from '@/features/menu/hooks/use-dialog-nav';
import { useShouldRunSetup } from '@/features/setup/hooks/use-should-run-setup';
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
import { CONFIG, LIGHT_ANALYSIS_SETTINGS } from '@/shared/query-keys';
import { cn } from '@/shared/utils/cn';

const RING = 'ring-2 ring-primary';
const NO_FOCUS_RING = 'focus-visible:ring-0 focus-visible:border-transparent';

const focusClass = (open: boolean, focusedIndex: number, index: number): string =>
  cn(NO_FOCUS_RING, open && focusedIndex === index && RING);

/** Not before setup has run: setup's own screen comes first. */
const suggestedAfterSetup = async (): Promise<boolean> =>
  (await isAppReady()) && (await lightAnalysisSettingsSuggested());

/**
 * Asks once, on a CPU-only PC with little memory, whether to switch saved
 * analysis settings that are too heavy for it (usually kept from an older
 * install) to the light ones a fresh install picks there. Either answer is
 * remembered; closing the dialog asks again on the next start.
 */
export const LightAnalysisSettingsDialog = () => {
  const queryClient = useQueryClient();
  const { mode, setMode, close } = useDialog();
  const { shouldRunSetup } = useShouldRunSetup();
  const location = useLocation();
  const [answering, setAnswering] = useState(false);
  const shown = useRef(false);

  const { data: suggested } = useQuery({
    queryKey: LIGHT_ANALYSIS_SETTINGS,
    queryFn: suggestedAfterSetup,
    staleTime: Infinity,
    retry: false,
  });

  const open = mode === 'light-analysis-settings';

  useEffect(() => {
    if (
      suggested === true &&
      !shown.current &&
      !shouldRunSetup &&
      mode === null &&
      location.pathname === '/'
    ) {
      shown.current = true;
      setMode('light-analysis-settings');
    }
  }, [location.pathname, mode, setMode, shouldRunSetup, suggested]);

  const answer = useCallback(
    (apply: boolean) => {
      if (answering) {
        return;
      }
      setAnswering(true);
      const run = async (): Promise<void> => {
        try {
          const saved = await answerLightAnalysisSettings(apply);
          queryClient.setQueryData(CONFIG, saved);
          queryClient.setQueryData(LIGHT_ANALYSIS_SETTINGS, false);
          close();
        } catch (error: unknown) {
          toast.error(
            t('shared.config.useConfigMutation.errorUpdatingTheLocalConfig', {
              value1: error instanceof Error ? error.message : String(error),
            }),
          );
        } finally {
          setAnswering(false);
        }
      };
      void run();
    },
    [answering, close, queryClient],
  );

  const onConfirm = useCallback((index: number) => answer(index === 1), [answer]);

  const { focusedIndex } = useDialogNav({
    open,
    itemCount: 2,
    onConfirm,
    onBack: close,
  });

  return (
    <AlertDialog open={open} onOpenChange={(next) => !next && close()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('menu.lightAnalysisSettings.title')}</AlertDialogTitle>
          <AlertDialogDescription>
            {t('menu.lightAnalysisSettings.description')}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel
            disabled={answering}
            onClick={(event) => {
              event.preventDefault();
              answer(false);
            }}
            className={focusClass(open, focusedIndex, 0)}
          >
            {t('menu.lightAnalysisSettings.keep')}
          </AlertDialogCancel>
          <AlertDialogAction
            disabled={answering}
            onClick={(event) => {
              event.preventDefault();
              answer(true);
            }}
            className={focusClass(open, focusedIndex, 1)}
          >
            {t('menu.lightAnalysisSettings.apply')}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
};
