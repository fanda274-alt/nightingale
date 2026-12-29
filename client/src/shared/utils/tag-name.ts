/** What the library stores for a song without an artist or album tag. */
const UNTAGGED: ReadonlySet<string> = new Set(['Unknown Artist', 'Unknown Album']);

/** An artist or album to show; empty for an untagged song, so the caller can say it in the interface language. */
export const tagName = (name: string): string => (UNTAGGED.has(name) ? '' : name);
