/**
 * Sends config saves one at a time, in the order they were made.
 *
 * The backend runs each save on its own thread, so two saves of the same
 * field sent back to back (a slider dragged twice, F11 pressed twice) could
 * be applied out of order and leave the older value on disk. Here only one
 * save is in flight; changes made meanwhile are merged (later values win)
 * and go out together once it returns.
 */

/** Merges `later` over `earlier`: a field changed twice keeps its latest value. */
export function mergeChanges<C extends object>(
  earlier: Partial<C> | null,
  later: Partial<C>,
): Partial<C> {
  return { ...earlier, ...later };
}

type Waiter<C> = {
  resolve: (saved: C) => void;
  reject: (error: unknown) => void;
};

export type ConfigSaveQueue<C extends object> = {
  /**
   * Queues `changes`. Resolves with the saved config, with the changes still
   * waiting to go out laid over it, so a reply never shows an older value
   * than one already asked for.
   */
  save: (changes: Partial<C>) => Promise<C>;
  /** Changes sent but not answered yet, and those waiting: lay them over a loaded config. */
  unsettled: () => Partial<C>;
};

export function createConfigSaveQueue<C extends object>(
  send: (changes: Partial<C>) => Promise<C>,
): ConfigSaveQueue<C> {
  let inFlight: Partial<C> | null = null;
  let pending: Partial<C> | null = null;
  let waiters: Waiter<C>[] = [];
  const unsettled = (): Partial<C> => ({ ...inFlight, ...pending });

  const pump = async (): Promise<void> => {
    if (inFlight !== null || pending === null) {
      return;
    }
    const batch = pending;
    const batchWaiters = waiters;
    inFlight = batch;
    pending = null;
    waiters = [];
    try {
      const saved = await send(batch);
      inFlight = null;
      const view: C = { ...saved, ...unsettled() };
      for (const waiter of batchWaiters) {
        waiter.resolve(view);
      }
    } catch (error) {
      inFlight = null;
      for (const waiter of batchWaiters) {
        waiter.reject(error);
      }
    }
    void pump();
  };

  return {
    save: (changes) =>
      new Promise<C>((resolve, reject) => {
        pending = mergeChanges(pending, changes);
        waiters.push({ resolve, reject });
        void pump();
      }),
    unsettled,
  };
}
