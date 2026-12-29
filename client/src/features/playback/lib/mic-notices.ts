import type { TranslationKey } from '@/i18n';

// `find_device` in client/src-tauri/src/microphones.rs, and Chromium's getUserMedia.
const NO_MICROPHONE = /^(No default microphone found|Requested device not found)$/;
const CHOSEN_MICROPHONE_MISSING = /^Microphone '.*' not found$/;

/** The text for a microphone that is not there; null for any other error. */
export function micNoticeKey(error: string): TranslationKey | null {
  if (NO_MICROPHONE.test(error)) {
    return 'playback.playbackMicContext.noMicrophone';
  }
  if (CHOSEN_MICROPHONE_MISSING.test(error)) {
    return 'playback.playbackMicContext.chosenMicrophoneMissing';
  }
  return null;
}

type MicStatus = { id: string; error: string | null; micReady: boolean };

const toldThisRun = new Set<string>();

/**
 * Decides which microphone errors are worth a message. The microphone is
 * opened anew at every resume, so the same error comes back each time, and a
 * computer without any microphone gives it for every song.
 */
export class MicNotices {
  private readonly shown = new Map<string, string>();
  private readonly told: Set<string>;

  /** `told` outlives the song: errors about having no microphone at all. */
  constructor(told: Set<string> = toldThisRun) {
    this.told = told;
  }

  /** The error to show for this player now, or null. */
  next({ id, error, micReady }: MicStatus): string | null {
    if (micReady) {
      this.shown.delete(id);
      this.told.clear();
      return null;
    }
    if (error === null || this.shown.get(id) === error || this.told.has(error)) {
      return null;
    }
    this.shown.set(id, error);
    if (NO_MICROPHONE.test(error)) {
      this.told.add(error);
    }
    return error;
  }

  /** The singer switched the microphone on: say again why it does not work. */
  forget(): void {
    this.shown.clear();
    this.told.clear();
  }
}
