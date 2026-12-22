import { useQuery } from '@tanstack/react-query';

import { analysisTuning } from '@/bridge/config';
import { hardwareSummary } from '@/features/settings/lib/analysis-tuning';
import { t, useTranslation } from '@/i18n';
import { Field } from '@/shared/components/ui/field';
import { Label } from '@/shared/components/ui/label';
import { ANALYSIS_TUNING } from '@/shared/query-keys';

import { ON_OFF_OPTIONS } from './constants';
import { Hint, SettingsButtonGroup } from './settings-controls';

type AutoTuneFieldProps = {
  value: boolean;
  /** Parakeet has no beam size. */
  isParakeet: boolean;
  segment: number;
  getFocusClassName: (segment: number, slot?: number) => string;
  onChange: (autoTune: boolean) => void;
};

/** Leaves the beam and batch size to the app, and shows what suits this PC either way. */
export function AutoTuneField({
  value,
  isParakeet,
  segment,
  getFocusClassName,
  onChange,
}: AutoTuneFieldProps) {
  useTranslation();
  const { data: tuning, isError } = useQuery({
    queryKey: ANALYSIS_TUNING,
    queryFn: analysisTuning,
    staleTime: Infinity,
    retry: false,
  });

  return (
    <Field>
      <Label>{t('settings.autoTune')}</Label>
      <Hint>{t('settings.autoTuneHint')}</Hint>
      <SettingsButtonGroup
        value={value}
        options={ON_OFF_OPTIONS}
        segment={segment}
        getFocusClassName={getFocusClassName}
        onChange={onChange}
      />
      {/* The line keeps its place while it loads, so nothing below moves away. */}
      {!isError && (
        <Hint>
          {tuning
            ? t(isParakeet ? 'settings.autoTunePickedBatch' : 'settings.autoTunePicked', {
                hardware: hardwareSummary(tuning),
                beam: tuning.beam_size,
                batch: tuning.batch_size,
              })
            : '\u00a0'}
        </Hint>
      )}
    </Field>
  );
}
