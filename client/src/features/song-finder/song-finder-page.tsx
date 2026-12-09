import { useEffect } from 'react';

import { PrepareGate } from '@/features/song-finder/components/prepare-gate';
import { usePrepareSongFinder } from '@/features/song-finder/queries/use-song-finder-actions';
import { useSongFinderStatus } from '@/features/song-finder/queries/use-song-finder-status';
import { t, useTranslation } from '@/i18n';
import { Spinner } from '@/shared/components/ui/spinner';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/shared/components/ui/tabs';

export const SongFinderPage = () => {
  useTranslation();
  const { data: status } = useSongFinderStatus();
  const { mutate: prepare } = usePrepareSongFinder();

  useEffect(() => {
    prepare();
  }, [prepare]);

  return (
    <div className="h-full overflow-y-auto px-4 pb-5 pt-14 sm:px-6 md:pt-5 lg:px-8">
      <div className="mx-auto flex max-w-4xl flex-col gap-5">
        <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">
          {t('songFinder.title')}
        </h1>

        {status === undefined ? (
          <Spinner />
        ) : (
          <PrepareGate env={status.env} onRetry={() => prepare()}>
            <Tabs defaultValue="single">
              <TabsList>
                <TabsTrigger value="single">{t('songFinder.tabs.single')}</TabsTrigger>
                <TabsTrigger value="batch">{t('songFinder.tabs.batch')}</TabsTrigger>
              </TabsList>
              <TabsContent value="single" />
              <TabsContent value="batch" />
            </Tabs>
          </PrepareGate>
        )}
      </div>
    </div>
  );
};
