import { t, tp } from '@/i18n';
import type { SongPackImportResult } from '@/types/SongPackImportResult';

const MAX_LISTED_FAILURES = 5;

export const ImportDetails = ({ result }: { result: SongPackImportResult }) => (
  <span className="flex flex-col">
    {result.existing.length > 0 ? (
      <span>{tp('library.songPack.existing', result.existing.length)}</span>
    ) : null}
    {result.imported.length > 0 && result.failed.length > 0 ? (
      <span>{tp('library.songPack.failed', result.failed.length)}</span>
    ) : null}
    {result.failed.slice(0, MAX_LISTED_FAILURES).map((failure) => (
      <span key={failure.fileHash} className="truncate">
        {t('library.songPack.skippedItem', { title: failure.title, reason: failure.message })}
      </span>
    ))}
  </span>
);
