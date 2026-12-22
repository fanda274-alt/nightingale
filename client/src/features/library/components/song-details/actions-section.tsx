import { TrophyIcon } from 'lucide-react';
import { Fragment } from 'react';
import { toast } from 'sonner';

import { exportSongNge } from '@/bridge/playback';
import { useAnalysis } from '@/features/library/hooks/use-analysis';
import { useDialog } from '@/features/menu/hooks/use-dialog';
import { useMenuFocus } from '@/features/menu/providers/menu-focus-context';
import { useProfiles } from '@/features/profiles/queries/use-profiles';
import { t } from '@/i18n';
import { Separator } from '@/shared/components/ui/separator';
import { useConfig } from '@/shared/config/use-config';
import type { Song } from '@/types/Song';

import { songKey } from '../song/song-key';
import type { SongStatusInfo } from '../song/song-status';
import { ActionItem } from './action-item';
import { buildActionGroups } from './song-actions';

type ActionsSectionProps = {
  song: Song;
  status: SongStatusInfo;
  analysisBusy: boolean;
  supportsAnalysisActions: boolean;
};

const run =
  (
    message: string,
    action: () => void | boolean | undefined | Promise<void | boolean | undefined>,
    onFalse?: string,
  ) =>
  async (): Promise<void> => {
    const result = await action();
    toast.info(
      result === false && typeof onFalse === 'string' && onFalse !== '' ? onFalse : message,
    );
  };

export const ActionsSection = ({
  song,
  status,
  analysisBusy,
  supportsAnalysisActions,
}: ActionsSectionProps) => {
  const { setMode } = useDialog();
  const { setSelectedSong } = useMenuFocus();
  const analysis = useAnalysis();
  const { data: profiles } = useProfiles();
  const { data: config } = useConfig();
  const hasScores = profiles?.scores.some((score) => score.song_hash === song.file_hash) ?? false;

  const onExport = async (): Promise<void> => {
    try {
      const result = await exportSongNge(song.file_hash);
      if (result?.delivery === 'filesystem') {
        toast.success(t('library.songActions.exported', { title: song.title }), {
          description: result.path,
        });
      } else if (result !== undefined) {
        toast.success(t('library.songActions.exported', { title: song.title }));
      }
    } catch (error) {
      toast.error(
        t('library.songActions.exportFailed', {
          error: error instanceof Error ? error.message : String(error),
        }),
      );
    }
  };

  const onSwapNames = async (): Promise<void> => {
    const { title: artist, artist: title } = song;
    const swapped = !song.names_swapped;
    if ((await analysis.setNamesSwapped(song.file_hash, swapped)) !== true) {
      return;
    }
    // Under its new names the song can be outside the loaded or filtered list,
    // which then no longer updates the panel.
    setSelectedSong((selected) =>
      selected && songKey(selected) === songKey(song)
        ? { ...song, title, artist, names_swapped: swapped }
        : selected,
    );
    toast.success(t('library.songActions.namesSwapped', { title, artist }));
  };

  const groups = buildActionGroups({
    song,
    status,
    analysisBusy,
    supportsAnalysisActions,
    tjTiming: config?.tj_timing !== false,
    analysis,
    onEditLyrics: () => setMode({ mode: 'edit-lyrics', song }),
    onChangeLanguage: () => setMode({ mode: 'language', song }),
    onSwapNames,
    onExport,
    onViewLyrics: () => setMode({ mode: 'view-lyrics', song }),
    confirmReset: (kind, action) => () =>
      setMode({
        mode: 'reset-analysis',
        reset: { kind, songTitle: song.title, run: () => void action() },
      }),
    run,
  });

  if (hasScores) {
    groups.unshift([
      {
        icon: TrophyIcon,
        title: 'library.songDetails.actionsSection.leaderboard',
        description: 'library.songDetails.actionsSection.viewTheBestScoreFromEachProfile',
        onClick: () => setMode({ mode: 'song-leaderboard', song }),
      },
    ]);
  }

  return (
    <section className="px-2 py-4" aria-labelledby="song-actions-heading">
      <h3 id="song-actions-heading" className="mb-2 px-2 text-xs font-semibold">
        {t('common.actions.label')}
      </h3>
      <div className="flex flex-col gap-1">
        {groups.map((group, groupIndex) => (
          <Fragment key={group.map((item) => item.title).join('|')}>
            {groupIndex > 0 ? <Separator className="my-1" /> : null}
            {group.map((item) => (
              <ActionItem key={item.title} {...item} />
            ))}
          </Fragment>
        ))}
      </div>
    </section>
  );
};
