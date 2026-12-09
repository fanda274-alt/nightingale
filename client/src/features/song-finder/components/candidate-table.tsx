import { StarIcon } from 'lucide-react';

import { noteLabelKey } from '@/features/song-finder/lib/labels';
import { t, type TranslationKey } from '@/i18n';
import { Badge } from '@/shared/components/ui/badge';
import { Button } from '@/shared/components/ui/button';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/shared/components/ui/table';
import { formatSeconds } from '@/shared/utils/format-duration';
import type { SongFinderCandidate } from '@/types/SongFinderCandidate';

const candidateNotes = (candidate: SongFinderCandidate): TranslationKey[] => {
  const keys = candidate.notes.flatMap((code) => noteLabelKey(code) ?? []);
  return candidate.alreadyHave ? [...keys, 'songFinder.results.alreadyHave'] : keys;
};

const NoteBadges = ({ candidate }: { candidate: SongFinderCandidate }) => (
  <span className="flex flex-wrap gap-1">
    {candidateNotes(candidate).map((key) => (
      <Badge key={key} variant="secondary">
        {t(key)}
      </Badge>
    ))}
  </span>
);

const WIDE = 'hidden @2xl:table-cell';

type CandidateTableProps = {
  candidates: readonly SongFinderCandidate[];
  actionLabel: TranslationKey;
  disabled?: boolean;
  queuedIds?: ReadonlySet<string>;
  onPick: (candidate: SongFinderCandidate) => void;
};

export const CandidateTable = ({
  candidates,
  actionLabel,
  disabled = false,
  queuedIds,
  onPick,
}: CandidateTableProps) => (
  <div className="@container">
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead className="w-12">{t('songFinder.results.recommended')}</TableHead>
          <TableHead>{t('songFinder.results.title')}</TableHead>
          <TableHead className={WIDE}>{t('songFinder.results.channel')}</TableHead>
          <TableHead className={`w-14 ${WIDE}`}>{t('songFinder.results.duration')}</TableHead>
          <TableHead className={WIDE}>{t('songFinder.results.notes')}</TableHead>
          <TableHead className="w-20">
            <span className="sr-only">{t(actionLabel)}</span>
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {candidates.map((candidate, index) => (
          <TableRow key={candidate.id}>
            <TableCell>
              {index === 0 && (
                <>
                  <StarIcon aria-hidden className="size-4 fill-current text-chart-3" />
                  <span className="sr-only">{t('songFinder.results.topPick')}</span>
                </>
              )}
            </TableCell>
            <TableCell className="max-w-32 @md:max-w-64">
              <p className="truncate" title={candidate.title}>
                {candidate.title}
              </p>
              <div className="mt-1 flex flex-col gap-1 @2xl:hidden">
                <p className="truncate text-muted-foreground" title={candidate.channel}>
                  {candidate.duration === null
                    ? candidate.channel
                    : `${candidate.channel} · ${formatSeconds(candidate.duration)}`}
                </p>
                <NoteBadges candidate={candidate} />
              </div>
            </TableCell>
            <TableCell
              className={`max-w-40 truncate text-muted-foreground ${WIDE}`}
              title={candidate.channel}
            >
              {candidate.channel}
            </TableCell>
            <TableCell className={`tabular-nums ${WIDE}`}>
              {candidate.duration === null ? '' : formatSeconds(candidate.duration)}
            </TableCell>
            <TableCell className={WIDE}>
              <NoteBadges candidate={candidate} />
            </TableCell>
            <TableCell className="text-end">
              {queuedIds?.has(candidate.id) === true ? (
                <Button size="sm" variant="secondary" disabled>
                  {t('songFinder.results.queued')}
                </Button>
              ) : (
                <Button size="sm" disabled={disabled} onClick={() => onPick(candidate)}>
                  {t(actionLabel)}
                </Button>
              )}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  </div>
);
