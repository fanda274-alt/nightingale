import { useId, useState } from 'react';

import {
  DownloadModePicker,
  KaraokeModeNote,
} from '@/features/song-finder/components/download-mode-picker';
import {
  useAddSongBatch,
  useSetSongFinderPreferences,
} from '@/features/song-finder/queries/use-song-finder-actions';
import { t, tp } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import { Textarea } from '@/shared/components/ui/textarea';
import type { SongFinderSettings } from '@/types/SongFinderSettings';

const countLines = (text: string): number =>
  text.split('\n').filter((line) => line.trim() !== '').length;

type BatchInputProps = {
  settings: SongFinderSettings;
};

export const BatchInput = ({ settings }: BatchInputProps) => {
  const hintId = useId();
  const [text, setText] = useState('');
  const [addedCount, setAddedCount] = useState<number | null>(null);
  const { mutate: setPreferences } = useSetSongFinderPreferences();
  const { mutate: addBatch, isPending } = useAddSongBatch();
  const lineCount = countLines(text);

  const submit = () => {
    addBatch(
      { text, mode: settings.mode },
      {
        onSuccess: (ids) => {
          setText('');
          setAddedCount(ids.length);
        },
      },
    );
  };

  return (
    <div className="flex flex-col gap-3">
      <p id={hintId} className="text-sm text-muted-foreground">
        {t('songFinder.batch.hint')}
      </p>
      <Textarea
        value={text}
        rows={8}
        aria-label={t('songFinder.batch.label')}
        aria-describedby={hintId}
        onChange={(event) => {
          setText(event.target.value);
          setAddedCount(null);
        }}
      />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <DownloadModePicker
          mode={settings.mode}
          onChange={(mode) => setPreferences({ mode, autoDownload: settings.autoDownload })}
        />
        <Button disabled={lineCount === 0 || isPending} onClick={submit}>
          {tp('songFinder.batch.submit', lineCount)}
        </Button>
      </div>
      <KaraokeModeNote mode={settings.mode} />
      {addedCount !== null && (
        <output className="text-sm text-muted-foreground">
          {tp('songFinder.batch.added', addedCount)}
        </output>
      )}
    </div>
  );
};
