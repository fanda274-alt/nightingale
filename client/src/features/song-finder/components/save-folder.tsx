import { FOLDER_ACTIONS_SUPPORTED, pickFolder, revealFolder } from '@/bridge/song-finder';
import {
  showSongFinderError,
  useSetSongFinderFolder,
} from '@/features/song-finder/queries/use-song-finder-actions';
import { t } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import type { SongFinderFolder } from '@/types/SongFinderFolder';

type SaveFolderProps = {
  folder: SongFinderFolder | null;
};

export const SaveFolder = ({ folder }: SaveFolderProps) => {
  const { mutate: setFolder, isPending } = useSetSongFinderFolder();

  if (folder === null) {
    return <p className="text-sm text-destructive">{t('songFinder.errors.folder')}</p>;
  }

  const changeFolder = async (): Promise<void> => {
    try {
      const picked = await pickFolder(folder.path);
      if (picked !== undefined) {
        setFolder(picked);
      }
    } catch (error) {
      showSongFinderError(error);
    }
  };

  const openFolder = async (): Promise<void> => {
    try {
      await revealFolder(folder.path);
    } catch (error) {
      showSongFinderError(error);
    }
  };

  return (
    <div className="flex flex-col gap-1 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 break-all">
          {t('songFinder.folder.label', { path: folder.path })}
        </span>
        {FOLDER_ACTIONS_SUPPORTED && (
          <>
            <Button
              size="sm"
              variant="outline"
              disabled={isPending}
              onClick={() => void changeFolder()}
            >
              {t('songFinder.folder.change')}
            </Button>
            <Button size="sm" variant="outline" onClick={() => void openFolder()}>
              {t('songFinder.folder.open')}
            </Button>
          </>
        )}
      </div>
      {folder.createdDefault && (
        <p className="text-xs text-muted-foreground">{t('songFinder.folder.createdDefault')}</p>
      )}
    </div>
  );
};
