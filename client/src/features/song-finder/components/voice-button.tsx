import { MicIcon } from 'lucide-react';

import type { VoiceError, VoiceState } from '@/features/song-finder/hooks/use-voice-search';
import { t, type TranslationKey } from '@/i18n';
import { Button } from '@/shared/components/ui/button';

const LABEL_KEYS = {
  idle: 'songFinder.voice.button',
  listening: 'songFinder.voice.listening',
  recognizing: 'songFinder.voice.recognizing',
} satisfies Record<VoiceState, TranslationKey>;

type VoiceButtonProps = {
  state: VoiceState;
  disabled: boolean;
  onStart: () => void;
};

export const VoiceButton = ({ state, disabled, onStart }: VoiceButtonProps) => (
  <Button type="button" variant="outline" disabled={disabled || state !== 'idle'} onClick={onStart}>
    <MicIcon aria-hidden="true" />
    {t(LABEL_KEYS[state])}
  </Button>
);

type VoiceStatusProps = {
  state: VoiceState;
  error: VoiceError | null;
};

export const VoiceStatus = ({ state, error }: VoiceStatusProps) => {
  if (state === 'listening') {
    return (
      <output className="text-sm text-muted-foreground">{t('songFinder.voice.prompt')}</output>
    );
  }
  if (state === 'idle' && error !== null) {
    return (
      <output className="text-sm text-destructive">
        {t(error.key, { message: error.message })}
      </output>
    );
  }
  return null;
};
