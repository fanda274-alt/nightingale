let launchCount = 0;

/**
 * The playback surface is keyed by `playbackId` (falling back to the song), so
 * a launch without one that names the song already open in the session window
 * changed nothing there: playing it again left the results screen up, and a
 * new key or tempo picked for it kept playing the old stems. Every launch gets
 * its own id; queued entries keep theirs.
 */
export function withPlaybackId<T extends { playbackId?: string }>(session: T): T {
  if (session.playbackId !== undefined) {
    return session;
  }
  launchCount += 1;
  return { ...session, playbackId: `launch-${Date.now()}-${launchCount}` };
}
