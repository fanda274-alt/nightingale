import type { SetupStep } from '@/types/SetupStep';

export type SetupViewStep = SetupStep | 'init' | 'error' | 'changedatafolder';

export type SetupLeave = 'close' | 'exit' | 'stay';

const NOT_RUNNING: ReadonlySet<SetupViewStep> = new Set(['init', 'changedatafolder', 'error']);

/**
 * What Escape and the leave button do. Where no setup ever finished the app is
 * of no use. Where one did, a later one that failed (no internet in the car)
 * must not keep the songs prepared before from being sung.
 */
export const leaveSetup = (
  step: SetupViewStep,
  everSetUp: boolean,
  exitSupported: boolean,
): SetupLeave => {
  if (step === 'finish' || (everSetUp && NOT_RUNNING.has(step))) {
    return 'close';
  }
  return exitSupported ? 'exit' : 'stay';
};
