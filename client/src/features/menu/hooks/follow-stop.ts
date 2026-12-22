/**
 * Where the focus ring belongs once the rows changed from `previous` to `next`:
 * on the same row, or on the nearest one above it that is still there.
 */
export function followStop(
  previous: readonly string[],
  next: readonly string[],
  index: number,
): number {
  for (let row = index; row > 0; row--) {
    const at = next.indexOf(previous[row]);
    if (at !== -1) {
      return at;
    }
  }
  return 0;
}
