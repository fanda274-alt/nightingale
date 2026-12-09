import { useEffect, useRef, useState } from 'react';

import { microphoneAdapter, type StopListening } from '@/bridge/microphone';
import { errorCodeOf, errorLabelKey } from '@/features/song-finder/lib/labels';
import { VoiceRecorder, type VoiceResult } from '@/features/song-finder/lib/voice-recorder';
import { useRecognizeVoice } from '@/features/song-finder/queries/use-song-finder-actions';
import type { TranslationKey } from '@/i18n';
import { useConfig } from '@/shared/config/use-config';

const CAPTURE_ID = 'song-finder';
const SAFETY_STOP_MS = 11_000;

export type VoiceState = 'idle' | 'listening' | 'recognizing';

/** `message` fills the `{{message}}` placeholder of keys that have one. */
export type VoiceError = { key: TranslationKey; message: string };

type Session = {
  recorder: VoiceRecorder | null;
  stopListening: StopListening | null;
  timer: number | null;
  closed: boolean;
  cancelled: boolean;
};

const RESULT_ERROR_KEYS = {
  mic_silent: 'songFinder.voice.micSilent',
  no_voice: 'songFinder.voice.noVoice',
} satisfies Record<Exclude<VoiceResult['kind'], 'audio'>, TranslationKey>;

const RECOGNIZE_ERROR_KEYS = new Map<string, TranslationKey>([
  ['not_understood', 'songFinder.voice.notUnderstood'],
  ['network', 'songFinder.voice.network'],
]);

const recognizeErrorKey = (code: string): TranslationKey =>
  RECOGNIZE_ERROR_KEYS.get(code) ?? errorLabelKey(code);

/** Stopping a capture we are discarding has nothing to report, as in the settings mic test. */
const closeSession = async (session: Session): Promise<void> => {
  session.closed = true;
  if (session.timer !== null) {
    window.clearTimeout(session.timer);
  }
  session.stopListening?.();
  await microphoneAdapter.stopCapture(CAPTURE_ID).catch(() => {});
};

/** Listens for one spoken song title and hands the recognized text to `onText`. */
export const useVoiceSearch = (onText: (text: string) => void) => {
  const { data: config } = useConfig();
  const { mutateAsync: recognize } = useRecognizeVoice();
  const [state, setState] = useState<VoiceState>('idle');
  const [error, setError] = useState<VoiceError | null>(null);
  const sessionRef = useRef<Session | null>(null);
  const onTextRef = useRef(onText);

  useEffect(() => {
    onTextRef.current = onText;
  }, [onText]);

  useEffect(
    () => () => {
      const session = sessionRef.current;
      if (session === null) {
        return;
      }
      session.cancelled = true;
      if (!session.closed) {
        void closeSession(session);
      }
    },
    [],
  );

  const fail = (key: TranslationKey, message = '') => {
    sessionRef.current = null;
    setError({ key, message });
    setState('idle');
  };

  const recognizeAudio = async (session: Session, pcm16k: Int16Array) => {
    setState('recognizing');
    try {
      const response = await recognize(pcm16k);
      if (session.cancelled) {
        return;
      }
      if (response.text === null) {
        fail(recognizeErrorKey(response.error?.code ?? ''));
        return;
      }
      sessionRef.current = null;
      setState('idle');
      onTextRef.current(response.text);
    } catch (cause) {
      if (!session.cancelled) {
        fail(recognizeErrorKey(errorCodeOf(cause)));
      }
    }
  };

  const finish = async (session: Session) => {
    if (session.closed) {
      return;
    }
    await closeSession(session);
    if (session.cancelled) {
      return;
    }
    const result = session.recorder?.finish() ?? { kind: 'mic_silent' };
    if (result.kind === 'audio') {
      await recognizeAudio(session, result.pcm16k);
      return;
    }
    fail(RESULT_ERROR_KEYS[result.kind]);
  };

  const start = async () => {
    if (sessionRef.current !== null) {
      return;
    }
    const session: Session = {
      recorder: null,
      stopListening: null,
      timer: null,
      closed: false,
      cancelled: false,
    };
    sessionRef.current = session;
    setError(null);
    setState('listening');
    try {
      session.stopListening = await microphoneAdapter.subscribe(CAPTURE_ID, (frame) => {
        if (session.closed) {
          return;
        }
        session.recorder ??= new VoiceRecorder(frame.sample_rate);
        if (session.recorder.push(frame.samples)) {
          void finish(session);
        }
      });
      await microphoneAdapter.startCapture(CAPTURE_ID, config?.preferred_mic ?? null, {
        emit_audio: false,
      });
      session.timer = window.setTimeout(() => void finish(session), SAFETY_STOP_MS);
    } catch (cause) {
      await closeSession(session);
      if (!session.cancelled) {
        fail('songFinder.voice.micFailed', errorCodeOf(cause));
      }
    }
  };

  return { start, state, error };
};
