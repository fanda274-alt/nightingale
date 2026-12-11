import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { toast } from 'sonner';

import { answerLightAnalysisSettings, lightAnalysisSettingsSuggested } from '@/bridge/config';
import { isAppReady } from '@/bridge/setup';
import { useDialog } from '@/features/menu/hooks/use-dialog';
import { useDialogNav } from '@/features/menu/hooks/use-dialog-nav';
import { useShouldRunSetup } from '@/features/setup/hooks/use-should-run-setup';
import { t, type TranslationKey } from '@/i18n';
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
import { Checkbox } from '@/shared/components/ui/checkbox';
import { CONFIG, LIGHT_ANALYSIS_SETTINGS } from '@/shared/query-keys';
import { cn } from '@/shared/utils/cn';
import type { LightAnalysisSuggestion } from '@/types/LightAnalysisSuggestion';

const RING = 'ring-2 ring-primary';
const NO_FOCUS_RING = 'focus-visible:ring-0 focus-visible:border-transparent';

/** Not before setup has run: setup's own screen comes first. */
const suggestedAfterSetup = async (): Promise<LightAnalysisSuggestion | null> =>
  (await isAppReady()) ? await lightAnalysisSettingsSuggested() : null;

/** What the buttons (and the optional checkbox) of the dialog do. */
type Answer = { apply: boolean; fastSeparator: boolean };

const KEEP: Answer = { apply: false, fastSeparator: false };

type DialogView = {
  heavyTranscription: boolean;
  slowSeparator: boolean;
  /** Whisper and separator both: the separator is an opt-in checkbox, off at first. */
  withCheckbox: boolean;
  title: TranslationKey;
  acceptLabel: TranslationKey;
};

const dialogView = (suggestion: LightAnalysisSuggestion | null | undefined): DialogView => {
  const heavyTranscription = suggestion?.heavy_transcription === true;
  const slowSeparator = suggestion?.slow_separator === true;
  return {
    heavyTranscription,
    slowSeparator,
    withCheckbox: heavyTranscription && slowSeparator,
    title: heavyTranscription
      ? 'menu.lightAnalysisSettings.title'
      : 'menu.lightAnalysisSettings.separatorTitle',
    acceptLabel: heavyTranscription
      ? 'menu.lightAnalysisSettings.apply'
      : 'menu.lightAnalysisSettings.switchSeparator',
  };
};

/**
 * The second button: lighter Whisper settings, with the separator only if its
 * checkbox is ticked; with only the separator suggested, just the separator.
 */
const acceptAnswer = (heavyTranscription: boolean, fastSeparatorTicked: boolean): Answer =>
  heavyTranscription
    ? { apply: true, fastSeparator: fastSeparatorTicked }
    : { apply: false, fastSeparator: true };

type FocusState = { keep: boolean; accept: boolean; checkbox: boolean };

/**
 * Focus order: Keep and Apply in one row, the checkbox row (when shown) as a
 * second row reached with up/down, so the first press still lands on Keep.
 */
const focusState = (
  open: boolean,
  withCheckbox: boolean,
  isFocused: (segment: number, slot?: number) => boolean,
): FocusState => {
  if (!open) {
    return { keep: false, accept: false, checkbox: false };
  }
  if (!withCheckbox) {
    return { keep: isFocused(0), accept: isFocused(1), checkbox: false };
  }
  return { keep: isFocused(0, 0), accept: isFocused(0, 1), checkbox: isFocused(1) };
};

const ring = (focused: boolean): string => cn(NO_FOCUS_RING, focused && RING);

const DialogText = ({ view }: { view: DialogView }) => (
  <AlertDialogDescription className="flex flex-col gap-2">
    {view.heavyTranscription && <span>{t('menu.lightAnalysisSettings.description')}</span>}
    {view.slowSeparator && <span>{t('menu.lightAnalysisSettings.separatorNote')}</span>}
    {!view.heavyTranscription && <span>{t('menu.lightAnalysisSettings.separatorKeep')}</span>}
  </AlertDialogDescription>
);

type FastSeparatorOptionProps = {
  checked: boolean;
  focused: boolean;
  disabled: boolean;
  onCheckedChange: (checked: boolean) => void;
};

const FastSeparatorOption = ({
  checked,
  focused,
  disabled,
  onCheckedChange,
}: FastSeparatorOptionProps) => (
  <label
    htmlFor="light-analysis-fast-separator"
    className={cn(
      'flex cursor-pointer items-center gap-3 rounded-md px-2 py-2 text-sm',
      focused && RING,
    )}
  >
    <Checkbox
      id="light-analysis-fast-separator"
      checked={checked}
      disabled={disabled}
      onCheckedChange={(next) => onCheckedChange(next === true)}
      className={NO_FOCUS_RING}
    />
    {t('menu.lightAnalysisSettings.fastSeparator')}
  </label>
);

/**
 * Asks once, on a CPU-only PC with little memory, whether to switch saved
 * analysis settings that are too heavy for it (usually kept from an older
 * install) to the light ones a fresh install picks there. The vocal separator
 * is the user's choice: the dialog only says how long the Roformer one takes
 * here and switches it to Demucs only when they tick (or, when nothing else
 * is suggested, press) that option. Either answer is remembered; closing the
 * dialog asks again on the next start.
 */
export const LightAnalysisSettingsDialog = () => {
  const queryClient = useQueryClient();
  const { mode, setMode, close } = useDialog();
  const { shouldRunSetup } = useShouldRunSetup();
  const location = useLocation();
  const [answering, setAnswering] = useState(false);
  const [fastSeparator, setFastSeparator] = useState(false);
  const shown = useRef(false);

  const { data: suggestion } = useQuery({
    queryKey: LIGHT_ANALYSIS_SETTINGS,
    queryFn: suggestedAfterSetup,
    staleTime: Infinity,
    retry: false,
  });

  const open = mode === 'light-analysis-settings';
  const view = dialogView(suggestion);
  const hasSuggestion = suggestion !== undefined && suggestion !== null;

  useEffect(() => {
    if (
      hasSuggestion &&
      !shown.current &&
      !shouldRunSetup &&
      mode === null &&
      location.pathname === '/'
    ) {
      shown.current = true;
      setFastSeparator(false);
      setMode('light-analysis-settings');
    }
  }, [hasSuggestion, location.pathname, mode, setMode, shouldRunSetup]);

  const answer = useCallback(
    ({ apply, fastSeparator: switchSeparator }: Answer) => {
      if (answering) {
        return;
      }
      setAnswering(true);
      const run = async (): Promise<void> => {
        try {
          const saved = await answerLightAnalysisSettings(apply, switchSeparator);
          queryClient.setQueryData(CONFIG, saved);
          queryClient.setQueryData(LIGHT_ANALYSIS_SETTINGS, null);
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

  const accept = useMemo(
    () => acceptAnswer(view.heavyTranscription, view.withCheckbox && fastSeparator),
    [fastSeparator, view.heavyTranscription, view.withCheckbox],
  );

  const onConfirm = useCallback(
    (index: number) => {
      if (index === 2) {
        setFastSeparator((checked) => !checked);
      } else {
        answer(index === 1 ? accept : KEEP);
      }
    },
    [accept, answer],
  );

  const { isFocused } = useDialogNav({
    open,
    itemCount: 2,
    stops: view.withCheckbox ? [2, 1] : undefined,
    onConfirm,
    onBack: close,
  });
  const focus = focusState(open, view.withCheckbox, isFocused);

  return (
    <AlertDialog open={open} onOpenChange={(next) => !next && close()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t(view.title)}</AlertDialogTitle>
          <DialogText view={view} />
        </AlertDialogHeader>
        {view.withCheckbox && (
          <FastSeparatorOption
            checked={fastSeparator}
            focused={focus.checkbox}
            disabled={answering}
            onCheckedChange={setFastSeparator}
          />
        )}
        <AlertDialogFooter>
          <AlertDialogCancel
            disabled={answering}
            onClick={(event) => {
              event.preventDefault();
              answer(KEEP);
            }}
            className={ring(focus.keep)}
          >
            {t('menu.lightAnalysisSettings.keep')}
          </AlertDialogCancel>
          <AlertDialogAction
            disabled={answering}
            onClick={(event) => {
              event.preventDefault();
              answer(accept);
            }}
            className={ring(focus.accept)}
          >
            {t(view.acceptLabel)}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
};
