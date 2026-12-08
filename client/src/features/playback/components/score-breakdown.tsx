import type { ScoreBreakdown } from '@/features/playback/lib/pitch/rhythm';
import { t } from '@/i18n';
import { cn } from '@/shared/utils/cn';

type Props = {
  scores: ScoreBreakdown | null;
  className?: string;
};

export function ScoreBreakdownLine({ scores, className }: Props) {
  return (
    <dl className={cn('flex items-baseline gap-3 whitespace-nowrap tabular-nums', className)}>
      <div className="flex items-baseline gap-1">
        <dt>{t('playback.scores.pitch')}</dt>
        <dd className="font-semibold">{scores?.pitch ?? '--'}</dd>
      </div>
      <div className="flex items-baseline gap-1">
        <dt>{t('playback.scores.rhythm')}</dt>
        <dd className="font-semibold">{scores?.rhythm ?? '--'}</dd>
      </div>
    </dl>
  );
}
