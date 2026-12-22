import type { SetupStep } from '@/types/SetupStep';

export type SetupViewStep = SetupStep | 'init' | 'error' | 'changedatafolder';

export type SetupLeave = 'close' | 'exit' | 'stay';

const NOTHING_CHANGED: ReadonlySet<SetupViewStep> = new Set(['init', 'changedatafolder']);

/** What Escape and the leave button do. Without a finished setup the app is of no use. */
export const leaveSetup = (
  step: SetupViewStep,
  alreadySetUp: boolean,
  exitSupported: boolean,
): SetupLeave => {
  if (step === 'finish' || (alreadySetUp && NOTHING_CHANGED.has(step))) {
    return 'close';
  }
  return exitSupported ? 'exit' : 'stay';
};
