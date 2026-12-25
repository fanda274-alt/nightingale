import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';

import logoSrc from '@/assets/images/logo_square.png';
import { exit, EXIT_SUPPORTED } from '@/bridge/exit';
import { getServerFlags } from '@/bridge/server-flags';
import { onSetupError, onSetupProgress, triggerSetup } from '@/bridge/setup';
import { selectFolderPath } from '@/bridge/source';
import { useNavInput } from '@/features/menu/hooks/use-nav-input';
import { useShouldRunSetup } from '@/features/setup/hooks/use-should-run-setup';
import { asciiCacheFolderSuggestion, asciiFolderSuggestion } from '@/features/setup/lib/ascii-path';
import { leaveSetup, type SetupLeave, type SetupViewStep } from '@/features/setup/lib/leave-setup';
import { t, type TranslationKey } from '@/i18n';
import { Trans } from '@/i18n/trans';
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
import { Button } from '@/shared/components/ui/button';
import { Checkbox } from '@/shared/components/ui/checkbox';
import { Input } from '@/shared/components/ui/input';
import { Label } from '@/shared/components/ui/label';
import { Progress } from '@/shared/components/ui/progress';
import { useConfig } from '@/shared/config/use-config';
import {
  ANALYSIS_QUEUE,
  ANALYZER_SETUP_REFRESH,
  CONFIG,
  MENU,
  SONGS,
  SONGS_META,
} from '@/shared/query-keys';
import type { AppConfig } from '@/types/AppConfig';
import type { CachePaths } from '@/types/CachePaths';
import type { SetupProgress } from '@/types/SetupProgress';

type LoadingStep = Exclude<SetupViewStep, 'init' | 'error' | 'changedatafolder' | 'finish'>;

type ExtendedSetupProgress = {
  step: SetupViewStep;
} & Omit<SetupProgress, 'step'>;

const LOADING_STEPS: ReadonlySet<SetupViewStep> = new Set([
  'clearvendor',
  'ffmpeg',
  'migratedata',
  'uv',
  'python',
  'venv',
  'dependencies',
  'extractscripts',
  'videos',
]);

const isLoadingStep = (step: SetupViewStep): step is LoadingStep => LOADING_STEPS.has(step);

type LeaveButtonProps = {
  leave: SetupLeave;
  onLeave: () => void;
};

const LeaveButton = ({ leave, onLeave }: LeaveButtonProps) =>
  leave === 'stay' ? null : (
    <AlertDialogCancel onClick={onLeave}>
      {t(leave === 'close' ? 'common.actions.cancel' : 'setup.exit')}
    </AlertDialogCancel>
  );

type InitialStepProps = LeaveButtonProps & {
  toNextStep: () => void;
};

const InitialStep = ({ toNextStep, leave, onLeave }: InitialStepProps) => {
  return (
    <>
      <AlertDialogHeader>
        <AlertDialogTitle>{t('setup.welcomeToNightingale')}</AlertDialogTitle>
        <AlertDialogDescription>
          <Trans
            id="setup.beforeYouGetStartedWeDescription"
            values={{
              ffmpeg: <code>ffmpeg</code>,
              uv: <code>uv</code>,
              python: <code>python 3.10</code>,
              cuda: <code>CUDA</code>,
            }}
          />
        </AlertDialogDescription>
        <AlertDialogDescription>
          {t('setup.thisMayTakeAFewMinutes')}
          {EXIT_SUPPORTED && ` ${t('setup.youCanExitAtAnyDescription')}`}
        </AlertDialogDescription>
        <AlertDialogDescription>{t('setup.thisOnlyHappensOnce')}</AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <LeaveButton leave={leave} onLeave={onLeave} />
        <AlertDialogAction onClick={toNextStep}>{t('common.actions.continue')}</AlertDialogAction>
      </AlertDialogFooter>
    </>
  );
};

type CachePathKey = keyof CachePaths;

type ChangeDataStepProps = LeaveButtonProps & {
  onStart: () => Promise<void>;
  folder?: string;
  setFolder: (folder?: string) => void;
  separateCacheFolders: boolean;
  setSeparateCacheFolders: (enabled: boolean) => void;
  cacheFolders: CachePaths;
  setCacheFolder: (key: CachePathKey, folder?: string) => void;
};

const cacheFolderLabels: Array<[CachePathKey, TranslationKey, TranslationKey]> = [
  ['songs', 'setup.cacheFolders.songs', 'setup.cacheFolders.songsDescription'],
  ['videos', 'setup.cacheFolders.videos', 'setup.cacheFolders.videosDescription'],
  ['models', 'setup.cacheFolders.models', 'setup.cacheFolders.modelsDescription'],
  ['vendor', 'setup.cacheFolders.vendor', 'setup.cacheFolders.vendorDescription'],
];

const FolderPicker = ({
  value,
  onChange,
  buttonLabel,
}: {
  value?: string | null;
  onChange: (folder?: string) => void;
  buttonLabel?: string;
}) => {
  const chooseFolder = async (): Promise<void> => {
    const folder = await selectFolderPath();
    if (typeof folder === 'string' && folder !== '') {
      onChange(folder);
    }
  };

  return (
    <div className="grid w-full justify-self-stretch grid-cols-[minmax(0,1fr)_auto] gap-2">
      <Input value={value ?? ''} disabled className="min-w-0 w-full" />
      <Button
        variant="outline"
        className="w-fit whitespace-nowrap"
        onClick={() => void chooseFolder()}
      >
        {typeof value === 'string' && value !== ''
          ? t('setup.changeFolder')
          : (buttonLabel ?? t('setup.chooseFolder'))}
      </Button>
    </div>
  );
};

const NonAsciiPathWarning = ({
  suggestedFolder,
  message,
  onUse,
}: {
  suggestedFolder?: string;
  message: string;
  onUse: (folder: string) => void;
}) =>
  suggestedFolder === undefined ? null : (
    <div className="mt-1 flex w-full flex-col gap-2">
      <AlertDialogDescription className="text-left">{message}</AlertDialogDescription>
      <Button variant="outline" className="w-fit" onClick={() => onUse(suggestedFolder)}>
        {t('setup.useSuggestedFolder', { folder: suggestedFolder })}
      </Button>
    </div>
  );

const ChangeDataFolderStep = ({
  onStart,
  folder,
  setFolder,
  separateCacheFolders,
  setSeparateCacheFolders,
  cacheFolders,
  setCacheFolder,
  leave,
  onLeave,
}: ChangeDataStepProps) => {
  const suggestedFolder = asciiFolderSuggestion([folder]);

  return (
    <>
      <AlertDialogHeader className="w-full place-items-stretch text-left">
        <AlertDialogTitle>{t('setup.dataFolder')}</AlertDialogTitle>
        <>
          <AlertDialogDescription className="mb-2">
            <Trans
              id="setup.chooseWhereNightingaleStoresAppDescription"
              values={{
                config: <code>config.json</code>,
                log: <code>nightingale.log</code>,
                path: <code>~/.nightingale</code>,
              }}
            />
          </AlertDialogDescription>
          {!separateCacheFolders && <FolderPicker value={folder} onChange={setFolder} />}
          {!separateCacheFolders && (
            <NonAsciiPathWarning
              suggestedFolder={suggestedFolder}
              message={t('setup.nonAsciiPathWarning')}
              onUse={setFolder}
            />
          )}
          <Label className="mt-1 gap-1.5 text-xs/relaxed font-normal text-muted-foreground">
            <Checkbox
              checked={separateCacheFolders}
              onCheckedChange={(checked) => setSeparateCacheFolders(checked === true)}
            />
            {t('setup.useDifferentFoldersPerCacheType')}
          </Label>
          {separateCacheFolders && (
            <div className="mt-2 flex w-full flex-col gap-3">
              {cacheFolderLabels.map(([key, label, description]) => (
                <div key={key} className="flex w-full flex-col gap-1">
                  <div className="text-sm font-medium">{t(label)}</div>
                  <div className="text-xs text-muted-foreground">{t(description)}</div>
                  <FolderPicker
                    value={cacheFolders[key]}
                    onChange={(cachePath) => setCacheFolder(key, cachePath)}
                    buttonLabel={t('setup.chooseFolder')}
                  />
                  <NonAsciiPathWarning
                    suggestedFolder={asciiCacheFolderSuggestion(key, cacheFolders[key])}
                    message={t('setup.cacheFolders.nonAsciiPathWarning')}
                    onUse={(suggested) => setCacheFolder(key, suggested)}
                  />
                </div>
              ))}
            </div>
          )}
        </>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <LeaveButton leave={leave} onLeave={onLeave} />
        <AlertDialogAction onClick={() => void onStart()}>
          {t('common.actions.continue')}
        </AlertDialogAction>
      </AlertDialogFooter>
    </>
  );
};

type LoadStepProps = LeaveButtonProps & {
  action: string;
  percent: number;
};

const LoadStep = ({ action, percent, leave, onLeave }: LoadStepProps) => (
  <>
    <AlertDialogHeader>
      <AlertDialogTitle>{t('setup.settingUpNightingale')}</AlertDialogTitle>
      <div className="flex flex-col gap-2 w-full">
        <AlertDialogDescription className="w-full">{action}</AlertDialogDescription>
        <Progress value={percent} />
      </div>
    </AlertDialogHeader>
    {leave !== 'stay' && (
      <AlertDialogFooter>
        <LeaveButton leave={leave} onLeave={onLeave} />
      </AlertDialogFooter>
    )}
  </>
);

type ErrorStepProps = LeaveButtonProps & {
  error: string;
  onRetry: () => void;
};

type ErrorHintKey = Extract<TranslationKey, `setup.errorHint.${string}`>;

// Setup errors come from ffmpeg/uv/pip in English; on the car PC the likely
// causes are few, so name the cause and the next step in the user's language
// above the raw log.
const errorHints: Array<[RegExp, ErrorHintKey]> = [
  [/Not enough disk space|os error 112|No space left/i, 'setup.errorHint.diskSpace'],
  [
    /vc_redist|Visual C\+\+|WinError 126|WinError 1114|DLL load failed/i,
    'setup.errorHint.vcRuntime',
  ],
  [/os error 32|being used by another process/i, 'setup.errorHint.fileInUse'],
  [
    /Download failed|timed out|timeout|connection|dns error|failed to resolve|network|error sending request|os error 1005[0-9]|os error 11001|HTTP 5\d\d/i,
    'setup.errorHint.network',
  ],
];

const errorHint = (error: string): ErrorHintKey | undefined =>
  errorHints.find(([pattern]) => pattern.test(error))?.[1];

const ErrorStep = ({ error, onRetry, leave, onLeave }: ErrorStepProps) => {
  const hint = errorHint(error);

  return (
    <>
      <AlertDialogHeader className="min-w-0 w-full">
        <AlertDialogTitle>{t('setup.somethingWentWrong')}</AlertDialogTitle>
        {hint && <AlertDialogDescription className="text-left">{t(hint)}</AlertDialogDescription>}
        <AlertDialogDescription className="text-left">
          {t('setup.errorHint.retryKeepsProgress')}
        </AlertDialogDescription>
        <AlertDialogDescription className="max-h-[50svh] min-w-0 w-full overflow-y-auto text-left">
          <code className="block whitespace-pre-wrap [overflow-wrap:anywhere]">{error}</code>
        </AlertDialogDescription>
      </AlertDialogHeader>
      <AlertDialogFooter>
        <LeaveButton leave={leave} onLeave={onLeave} />
        <AlertDialogAction onClick={onRetry}>{t('setup.retry')}</AlertDialogAction>
      </AlertDialogFooter>
    </>
  );
};

type FinalStepProps = {
  onFinish: () => void;
  folder?: string;
  vendorFolder?: string | null;
};

const defaultCachePaths = (base?: string | null): CachePaths => ({
  songs: typeof base === 'string' && base !== '' ? `${base}/cache` : null,
  videos: typeof base === 'string' && base !== '' ? `${base}/videos` : null,
  models: typeof base === 'string' && base !== '' ? `${base}/models` : null,
  vendor: typeof base === 'string' && base !== '' ? `${base}/vendor` : null,
});

const optionalCachePath = (path?: string | null): string | null => {
  const trimmed = path?.trim();
  return trimmed === undefined || trimmed === '' ? null : trimmed;
};

const selectedCachePaths = (enabled: boolean, paths: CachePaths): CachePaths | undefined => {
  if (!enabled) {
    return undefined;
  }

  return {
    songs: optionalCachePath(paths.songs),
    videos: optionalCachePath(paths.videos),
    models: optionalCachePath(paths.models),
    vendor: optionalCachePath(paths.vendor),
  };
};

const FinalStep = ({ onFinish, folder, vendorFolder }: FinalStepProps) => (
  <>
    <AlertDialogHeader>
      <AlertDialogTitle>{t('setup.youReAllSet')}</AlertDialogTitle>
      <AlertDialogDescription>
        <Trans
          id="setup.allDependenciesHaveBeenInstalledDescription"
          values={{ folder: <code>{vendorFolder ?? `${folder}/vendor`}</code> }}
        />
      </AlertDialogDescription>
    </AlertDialogHeader>
    <AlertDialogFooter>
      <AlertDialogAction onClick={onFinish}>{t('setup.getStarted')}</AlertDialogAction>
    </AlertDialogFooter>
  </>
);

const defaultProgress = {
  step: 'init' as const,
  percent: 0,
  action: '',
};

// A gamepad or remote has no Tab key: its arrows step through the dialog's
// buttons (folder choice, the C:\Nightingale fix, Exit, Continue/Try again)
// and confirm presses the highlighted one.
const dialogButtons = (container: HTMLElement | null): HTMLButtonElement[] =>
  Array.from(container?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') ?? []).filter(
    (button) => button.offsetWidth > 0 || button.offsetHeight > 0,
  );

const arrowStep = (key: string): number | null => {
  switch (key) {
    case 'ArrowUp':
    case 'ArrowLeft':
      return -1;
    case 'ArrowDown':
    case 'ArrowRight':
      return 1;
    default:
      return null;
  }
};

/** The version is saved when a setup finishes, and stays if a later one fails. */
const setUpBefore = (config: AppConfig | undefined): boolean =>
  typeof config?.analyzer_setup_version === 'number';

export const Setup = () => {
  const { data: config } = useConfig();
  const { shouldRunSetup, setShouldRunSetup, alreadySetUp, setAlreadySetUp } = useShouldRunSetup();
  const queryClient = useQueryClient();

  // In self-hosted deployments the operator fixes the data folder via
  // NIGHTINGALE_DATA_PATH (e.g. the /data volume in Docker), so there's nothing
  // for the browser user to choose — skip the data-folder step entirely.
  const { dataPathPinned } = getServerFlags();

  const [overrideFolderInput, setOverrideFolderInput] = useState<string | null>(null);
  const overrideFolder = overrideFolderInput ?? config?.data_path;
  const setOverrideFolder = useCallback(
    (folder?: string) => setOverrideFolderInput(folder ?? null),
    [],
  );
  const [separateCacheFoldersInput, setSeparateCacheFoldersInput] = useState<boolean | null>(null);
  const setSeparateCacheFolders = useCallback(
    (enabled: boolean) => setSeparateCacheFoldersInput(enabled),
    [],
  );
  const separateCacheFolders = separateCacheFoldersInput ?? Boolean(config?.cache_paths);
  const [cacheFolderOverrides, setCacheFolderOverrides] = useState<Partial<CachePaths>>({});
  const cacheFolders = useMemo(
    () => ({
      ...(config?.cache_paths ?? defaultCachePaths(overrideFolder)),
      ...cacheFolderOverrides,
    }),
    [cacheFolderOverrides, config?.cache_paths, overrideFolder],
  );
  const [setupProgress, setSetupProgress] = useState<ExtendedSetupProgress>(defaultProgress);

  const setCacheFolder = useCallback((key: CachePathKey, folder?: string) => {
    setCacheFolderOverrides((current) => ({ ...current, [key]: folder ?? null }));
  }, []);

  const startSetup = useCallback(
    () =>
      triggerSetup(
        dataPathPinned ? undefined : (overrideFolder ?? undefined),
        dataPathPinned ? undefined : selectedCachePaths(separateCacheFolders, cacheFolders),
      ),
    [cacheFolders, dataPathPinned, overrideFolder, separateCacheFolders],
  );

  const retrySetup = useCallback(() => {
    setSetupProgress({ step: 'clearvendor', percent: 0, action: '' });
    void startSetup();
  }, [startSetup]);

  const invalidatePostSetupState = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: CONFIG }),
      queryClient.invalidateQueries({ queryKey: ANALYZER_SETUP_REFRESH }),
      queryClient.invalidateQueries({ queryKey: SONGS_META }),
      queryClient.invalidateQueries({ queryKey: SONGS }),
      queryClient.invalidateQueries({ queryKey: MENU }),
      queryClient.invalidateQueries({ queryKey: ANALYSIS_QUEUE }),
    ]);
  }, [queryClient]);

  useEffect(() => {
    let unlistenProgress: (() => void) | undefined;
    let unlistenError: (() => void) | undefined;

    void onSetupProgress((progress) => {
      setSetupProgress(progress);
      if (progress.step === 'finish') {
        setAlreadySetUp(true);
        void invalidatePostSetupState();
      }
    }).then((fn) => {
      unlistenProgress = fn;
      return undefined;
    });

    void onSetupError((error) => {
      setSetupProgress({ step: 'error', percent: 0, action: error });
    }).then((fn) => {
      unlistenError = fn;
      return undefined;
    });

    return () => {
      unlistenProgress?.();
      unlistenError?.();
    };
  }, [invalidatePostSetupState, setAlreadySetUp]);

  const { step, percent, action } = setupProgress;
  const leave = leaveSetup(step, alreadySetUp || setUpBefore(config), EXIT_SUPPORTED);

  const closeDialog = useCallback(() => {
    setSetupProgress(defaultProgress);
    setShouldRunSetup(false);
  }, [setShouldRunSetup]);

  const leaveStep = useCallback(() => {
    if (leave === 'close') {
      closeDialog();
    } else if (leave === 'exit') {
      void exit();
    }
  }, [closeDialog, leave]);

  // Opened from the menu, the dialog starts on its way out: two presses of a
  // remote's OK button must not begin another setup.
  const startsOnLeave = step === 'init' && alreadySetUp;

  const contentRef = useRef<HTMLDivElement>(null);
  // Which button the gamepad highlights; tied to the step so a new step starts
  // with nothing highlighted and confirm keeps its default.
  const [navFocus, setNavFocus] = useState<{ step: SetupViewStep; index: number } | null>(null);
  const navIndex = navFocus?.step === step ? navFocus.index : null;

  const toDataFolderStep = useCallback(() => {
    if (dataPathPinned) {
      void startSetup();
      return;
    }
    setSetupProgress((current) => ({ ...current, step: 'changedatafolder' }));
  }, [dataPathPinned, startSetup]);

  const moveNavFocus = useCallback(
    (delta: number) => {
      const buttons = dialogButtons(contentRef.current);
      if (buttons.length === 0) {
        return;
      }
      // The first press lands on the main action, the dialog's last button.
      const next =
        navIndex === null
          ? buttons.length - 1
          : Math.min(buttons.length - 1, Math.max(0, navIndex + delta));
      setNavFocus({ step, index: next });
      buttons[next]?.focus();
    },
    [navIndex, step],
  );

  useEffect(() => {
    const buttons = dialogButtons(contentRef.current);
    buttons.forEach((button) => delete button.dataset.setupFocused);
    const target = navIndex === null ? undefined : buttons[navIndex];
    if (target !== undefined) {
      target.dataset.setupFocused = 'true';
    }
  });

  // Confirm presses the highlighted button, or else the step's main action.
  const confirmStep = useCallback(() => {
    const highlighted = navIndex === null ? undefined : dialogButtons(contentRef.current)[navIndex];
    if (highlighted !== undefined) {
      highlighted.click();
    } else if (startsOnLeave) {
      leaveStep();
    } else if (step === 'init') {
      toDataFolderStep();
    } else if (step === 'changedatafolder') {
      void startSetup();
    } else if (step === 'finish') {
      void invalidatePostSetupState();
      closeDialog();
    } else if (step === 'error') {
      retrySetup();
    }
  }, [
    closeDialog,
    invalidatePostSetupState,
    leaveStep,
    navIndex,
    retrySetup,
    startSetup,
    startsOnLeave,
    step,
    toDataFolderStep,
  ]);

  // App-wide navigation skips keys pressed inside this dialog, so arrows on a
  // focused button move the highlight here.
  const onContentKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      const delta = arrowStep(event.key);
      if (delta === null || isLoadingStep(step)) {
        return;
      }
      event.preventDefault();
      moveNavFocus(delta);
    },
    [moveNavFocus, step],
  );

  // Otherwise start on the main action, not Exit: Enter right away must not
  // quit the app.
  const focusFirstButton = useCallback(
    (event: Event) => {
      event.preventDefault();
      const buttons = dialogButtons(contentRef.current);
      (buttons.at(startsOnLeave ? 0 : -1) ?? contentRef.current)?.focus();
    },
    [startsOnLeave],
  );

  useNavInput(
    useCallback(
      (navAction) => {
        if (!shouldRunSetup) {
          return;
        }

        if (navAction.back) {
          leaveStep();
          return;
        }

        // While setup runs the only button is Exit, which back already covers.
        if (isLoadingStep(step)) {
          return;
        }
        if (navAction.up || navAction.left) {
          moveNavFocus(-1);
        } else if (navAction.down || navAction.right) {
          moveNavFocus(1);
        } else if (navAction.confirm) {
          confirmStep();
        }
      },
      [confirmStep, leaveStep, moveNavFocus, shouldRunSetup, step],
    ),
  );

  const stepContent = useMemo(() => {
    if (isLoadingStep(step)) {
      return <LoadStep action={action} percent={percent} leave={leave} onLeave={leaveStep} />;
    }

    switch (step) {
      case 'init':
        return <InitialStep toNextStep={toDataFolderStep} leave={leave} onLeave={leaveStep} />;
      case 'changedatafolder':
        return (
          <ChangeDataFolderStep
            folder={overrideFolder ?? undefined}
            setFolder={setOverrideFolder}
            separateCacheFolders={separateCacheFolders}
            setSeparateCacheFolders={setSeparateCacheFolders}
            cacheFolders={cacheFolders}
            setCacheFolder={setCacheFolder}
            onStart={startSetup}
            leave={leave}
            onLeave={leaveStep}
          />
        );
      case 'finish':
        return (
          <FinalStep
            folder={overrideFolder ?? undefined}
            vendorFolder={separateCacheFolders ? cacheFolders.vendor : undefined}
            onFinish={() => {
              void invalidatePostSetupState();
              closeDialog();
            }}
          />
        );
      case 'error':
        return <ErrorStep error={action} onRetry={retrySetup} leave={leave} onLeave={leaveStep} />;
    }

    step satisfies never;
    return null;
  }, [
    step,
    action,
    percent,
    overrideFolder,
    separateCacheFolders,
    cacheFolders,
    setCacheFolder,
    setOverrideFolder,
    setSeparateCacheFolders,
    startSetup,
    toDataFolderStep,
    invalidatePostSetupState,
    retrySetup,
    closeDialog,
    leave,
    leaveStep,
  ]);

  return (
    <AlertDialog open={shouldRunSetup}>
      <AlertDialogContent
        ref={contentRef}
        data-nav-passthrough
        className="max-h-[calc(100svh-var(--titlebar-offset)-2rem)] overflow-y-auto [&_[data-setup-focused=true]]:ring-2 [&_[data-setup-focused=true]]:ring-primary"
        onEscapeKeyDown={(e) => {
          e.preventDefault();
          if (leave === 'close') {
            closeDialog();
          }
        }}
        onOpenAutoFocus={focusFirstButton}
        onKeyDown={onContentKeyDown}
      >
        <img src={logoSrc} width={80} height={80} alt="Nightingale" />
        {stepContent}
      </AlertDialogContent>
    </AlertDialog>
  );
};
