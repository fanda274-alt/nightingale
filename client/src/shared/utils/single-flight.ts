/**
 * Wraps a click handler so a second press while the first one's work is still
 * running is ignored. A double click, or a gamepad button pressed twice before
 * the list refreshed, otherwise started the same work twice: a second full
 * re-analysis of a song only waited for the first, then ran again.
 */
export function singleFlight(action: () => void | Promise<void>): () => Promise<void> {
  let running = false;
  return async () => {
    if (running) {
      return;
    }
    running = true;
    try {
      await action();
    } finally {
      running = false;
    }
  };
}
