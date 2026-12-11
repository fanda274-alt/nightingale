import { useState, type FormEvent } from 'react';

import { CandidateTable } from '@/features/song-finder/components/candidate-table';
import {
  DownloadModePicker,
  KaraokeModeNote,
} from '@/features/song-finder/components/download-mode-picker';
import { VoiceButton, VoiceStatus } from '@/features/song-finder/components/voice-button';
import { useVoiceSearch } from '@/features/song-finder/hooks/use-voice-search';
import { errorLabelKey } from '@/features/song-finder/lib/labels';
import {
  useAddSong,
  useSearchSongs,
  useSetSongFinderPreferences,
} from '@/features/song-finder/queries/use-song-finder-actions';
import { t } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import { Checkbox } from '@/shared/components/ui/checkbox';
import { Input } from '@/shared/components/ui/input';
import { Label } from '@/shared/components/ui/label';
import type { DownloadMode } from '@/types/DownloadMode';
import type { SearchResponse } from '@/types/SearchResponse';
import type { SongFinderSettings } from '@/types/SongFinderSettings';

type SearchResult = {
  query: string;
  mode: DownloadMode;
  response: SearchResponse;
};

type SingleSearchProps = {
  settings: SongFinderSettings;
  queuedIds: ReadonlySet<string>;
};

export const SingleSearch = ({ settings, queuedIds }: SingleSearchProps) => {
  const [query, setQuery] = useState('');
  const [result, setResult] = useState<SearchResult | null>(null);
  const { mutate: search, isPending: searching } = useSearchSongs();
  const { mutate: addSong, isPending: adding } = useAddSong();
  const { mutate: setPreferences } = useSetSongFinderPreferences();

  const runSearch = (text: string) => {
    const trimmed = text.trim();
    if (trimmed === '') {
      return;
    }
    const mode = settings.mode;
    search(
      { query: trimmed, mode },
      {
        onSuccess: (response) => {
          setResult({ query: trimmed, mode, response });
          const top = response.candidates.at(0);
          if (
            settings.autoDownload &&
            top !== undefined &&
            !top.alreadyHave &&
            !queuedIds.has(top.id)
          ) {
            addSong({ query: trimmed, mode, candidate: top });
          }
        },
      },
    );
  };

  const voice = useVoiceSearch((text) => {
    setQuery(text);
    runSearch(text);
  });

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    runSearch(query);
  };

  return (
    <div className="flex flex-col gap-3">
      <form className="flex gap-2" onSubmit={submit}>
        <Input
          value={query}
          aria-label={t('songFinder.search.label')}
          placeholder={t('songFinder.search.placeholder')}
          onChange={(event) => setQuery(event.target.value)}
        />
        <Button type="submit" disabled={searching || query.trim() === ''}>
          {searching ? t('songFinder.search.searching') : t('songFinder.search.button')}
        </Button>
        <VoiceButton state={voice.state} disabled={searching} onStart={() => void voice.start()} />
      </form>
      <VoiceStatus state={voice.state} error={voice.error} />

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <DownloadModePicker
          mode={settings.mode}
          onChange={(mode) => setPreferences({ mode, autoDownload: settings.autoDownload })}
        />
        <Label className="gap-1.5 font-normal">
          <Checkbox
            checked={settings.autoDownload}
            onCheckedChange={(checked) =>
              setPreferences({ mode: settings.mode, autoDownload: checked === true })
            }
          />
          {t('songFinder.autoDownload')}
        </Label>
      </div>
      <KaraokeModeNote mode={settings.mode} />

      {result !== null && result.mode === 'video' && result.response.mode === 'audio' && (
        <p className="text-sm text-muted-foreground">{t('songFinder.search.noMusicVideo')}</p>
      )}
      {result !== null && result.response.error !== null && (
        <p className="text-sm text-destructive">{t(errorLabelKey(result.response.error.code))}</p>
      )}
      {result !== null && result.response.candidates.length > 0 && (
        <CandidateTable
          candidates={result.response.candidates}
          actionLabel="songFinder.results.download"
          disabled={adding}
          queuedIds={queuedIds}
          onPick={(candidate) => addSong({ query: result.query, mode: result.mode, candidate })}
        />
      )}
    </div>
  );
};
