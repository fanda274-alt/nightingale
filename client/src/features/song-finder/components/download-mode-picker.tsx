import { t, type TranslationKey } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import { ButtonGroup } from '@/shared/components/ui/button-group';
import type { DownloadMode } from '@/types/DownloadMode';

const OPTIONS: { value: DownloadMode; label: TranslationKey }[] = [
  { value: 'audio', label: 'songFinder.mode.audio' },
  { value: 'video', label: 'songFinder.mode.video' },
];

type DownloadModePickerProps = {
  mode: DownloadMode;
  onChange: (mode: DownloadMode) => void;
};

export const DownloadModePicker = ({ mode, onChange }: DownloadModePickerProps) => (
  <ButtonGroup aria-label={t('songFinder.mode.label')}>
    {OPTIONS.map((option) => (
      <Button
        key={option.value}
        type="button"
        size="sm"
        variant={option.value === mode ? 'default' : 'outline'}
        aria-pressed={option.value === mode}
        onClick={() => onChange(option.value)}
      >
        {t(option.label)}
      </Button>
    ))}
  </ButtonGroup>
);
