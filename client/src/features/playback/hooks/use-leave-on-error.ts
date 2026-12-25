import { useEffect } from 'react';
import { useNavigate } from 'react-router';
import { toast } from 'sonner';

import { isSessionPlayback } from '@/bridge/playback-session';
import { closePlaybackWindow } from '@/bridge/window';

/** Time to read the message before the separate playback window closes. */
const WINDOW_CLOSE_DELAY_MS = 5000;

/**
 * Shows why the song cannot be played, then leaves playback. The separate
 * playback window closes as it does after a song: sent to the library instead,
 * it stayed there and no later song started in it.
 */
export function useLeaveOnError(error: string | null) {
  const navigate = useNavigate();

  useEffect(() => {
    if (error === null || error === '') {
      return undefined;
    }
    toast.error(error);
    if (!isSessionPlayback()) {
      void navigate('/', { replace: true });
      return undefined;
    }
    const timer = setTimeout(() => void closePlaybackWindow(), WINDOW_CLOSE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [error, navigate]);
}
