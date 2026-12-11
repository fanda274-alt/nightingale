/**
 * The config to show at once for a partial change: laid over the cached
 * config, which already holds earlier changes made in the same handler, or
 * over the rendered one while nothing is cached. `null` before any config.
 */
export function optimisticConfig<C extends object>(
  cached: C | undefined,
  rendered: C | null,
  patch: Partial<C>,
): C | null {
  const base = cached ?? rendered;
  return base ? { ...base, ...patch } : null;
}
