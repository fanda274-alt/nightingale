import type { MicCaptureOptions } from '@/types/MicCaptureOptions';
import type { MicrophoneInfo } from '@/types/MicrophoneInfo';
import type { MicSampleFrame } from '@/types/MicSampleFrame';

import type { MicrophoneAdapter } from './microphone';
import { dispatchMicFrame, subscribeMicSamples } from './microphone-samples';
import { createChannel, invoke } from './runtime';

/**
 * Serializes start/stop so React's stop-then-start on song change can't race
 * at the Tauri IPC layer (commands run on a worker pool and would otherwise
 * be free to reorder).
 */
let opChain: Promise<unknown> = Promise.resolve();

const enqueue = <T>(op: () => Promise<T>): Promise<T> => {
  const next = opChain.catch(() => undefined).then(op);
  opChain = next;
  return next;
};

/**
 * Captures this webview started and has not stopped. A session playback window
 * is destroyed without unmounting React, so the hooks' stop never runs there;
 * the window stops these on its way out instead of leaving the device open
 * (and Rust sending frames to a dead channel) until the next song.
 */
const openCaptures = new Set<string>();

const listDevices = (combineChannels: boolean): Promise<MicrophoneInfo[]> =>
  invoke<MicrophoneInfo[]>('list_microphones', { combineChannels });

const startCapture = (
  captureId: string,
  preferred: string | null,
  options: MicCaptureOptions,
): Promise<string> =>
  enqueue(async () => {
    /**
     * Always allocate a fresh Channel: when Rust drops the previous one in
     * `stop_mic_capture` it sends an `end` message that unregisters the JS
     * callback id. Reusing the cached Channel would hand Rust a dead id and
     * spam "Couldn't find callback id ..." for every frame.
     */
    const channel = createChannel<MicSampleFrame>();
    channel.onmessage = (frame) => dispatchMicFrame(captureId, frame);
    const name = await invoke<string>('start_mic_capture', {
      captureId,
      preferred,
      options,
      onSamples: channel,
    });
    openCaptures.add(captureId);
    return name;
  });

const stopCapture = (captureId: string): Promise<void> =>
  enqueue(async () => {
    openCaptures.delete(captureId);
    await invoke('stop_mic_capture', { captureId });
  });

export const stopAllTauriCaptures = (): Promise<void> =>
  enqueue(async () => {
    const ids = [...openCaptures];
    openCaptures.clear();
    await Promise.allSettled(ids.map((captureId) => invoke('stop_mic_capture', { captureId })));
  });

const setMonitoring = (captureId: string, enabled: boolean): Promise<void> =>
  enqueue(async () => {
    await invoke('set_mic_monitoring', { captureId, enabled });
  });

export const tauriMicrophoneAdapter: MicrophoneAdapter = {
  listDevices,
  startCapture,
  stopCapture,
  setMonitoring,
  subscribe: async (captureId, callback) => subscribeMicSamples(captureId, callback),
};
