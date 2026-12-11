/**
 * Averages the channels into `out`, sample by sample. `out` may be one of the
 * inputs. Each input must be at least as long as `out`.
 */
export function mixToMono(channels: readonly Float32Array[], out: Float32Array): void {
  const count = channels.length;
  if (count === 0) {
    out.fill(0);
    return;
  }
  const scale = 1 / count;
  for (let i = 0; i < out.length; i++) {
    let sum = 0;
    for (let c = 0; c < count; c++) {
      sum += channels[c][i];
    }
    out[i] = sum * scale;
  }
}
