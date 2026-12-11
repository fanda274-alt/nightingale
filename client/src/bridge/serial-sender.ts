/**
 * Sends values one at a time, in the order they were given: each send starts
 * once the one before it has settled (a failed send does not stop the next).
 *
 * The backend runs every command on its own task, so two commands sent back
 * to back can be applied in either order. For a snapshot where only the last
 * value counts, that could leave the older one in place.
 */
export function createSerialSender<T>(
  send: (value: T) => Promise<void>,
): (value: T) => Promise<void> {
  let tail: Promise<unknown> = Promise.resolve();
  return (value) => {
    const sent = tail.then(() => send(value));
    tail = sent.catch(() => undefined);
    return sent;
  };
}
