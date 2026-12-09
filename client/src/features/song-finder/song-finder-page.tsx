import { useEffect, useRef } from 'react';
import { useNavigate } from 'react-router';

import { BatchInput } from '@/features/song-finder/components/batch-input';
import { JobList } from '@/features/song-finder/components/job-list';
import { PrepareGate } from '@/features/song-finder/components/prepare-gate';
import { SaveFolder } from '@/features/song-finder/components/save-folder';
import { SingleSearch } from '@/features/song-finder/components/single-search';
import { useSongFinderNav } from '@/features/song-finder/hooks/use-song-finder-nav';
import { usePrepareSongFinder } from '@/features/song-finder/queries/use-song-finder-actions';
import { useSongFinderStatus } from '@/features/song-finder/queries/use-song-finder-status';
import { t, useTranslation } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import { Spinner } from '@/shared/components/ui/spinner';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/shared/components/ui/tabs';

export const SongFinderPage = () => {
  useTranslation();
  const { data: status } = useSongFinderStatus();
  const { mutate: prepare } = usePrepareSongFinder();
  const navigate = useNavigate();
  const rootRef = useRef<HTMLDivElement>(null);
  const envState = status?.env.state;
  const queuedIds = new Set(
    (status?.jobs ?? []).flatMap((job) =>
      job.chosen !== null && job.status !== 'failed' && job.status !== 'skipped'
        ? [job.chosen.id]
        : [],
    ),
  );

  const close = (): void => {
    void navigate('/');
  };
  useSongFinderNav(rootRef, close);

  useEffect(() => {
    if (envState === undefined || envState === 'not_prepared') {
      prepare();
    }
  }, [envState, prepare]);

  return (
    <div
      ref={rootRef}
      data-nav-passthrough
      className="h-full overflow-y-auto px-4 pb-5 pt-14 sm:px-6 md:pt-5 lg:px-8"
    >
      <div className="mx-auto flex max-w-4xl flex-col gap-5">
        <div className="flex items-center justify-between gap-3">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">
            {t('songFinder.title')}
          </h1>
          <Button variant="outline" onClick={close}>
            {t('common.actions.close')}
          </Button>
        </div>

        {status === undefined ? (
          <Spinner />
        ) : (
          <PrepareGate env={status.env} onRetry={() => prepare()}>
            <div className="flex flex-col gap-6">
              <Tabs defaultValue="single">
                <TabsList>
                  <TabsTrigger value="single">{t('songFinder.tabs.single')}</TabsTrigger>
                  <TabsTrigger value="batch">{t('songFinder.tabs.batch')}</TabsTrigger>
                </TabsList>
                <TabsContent value="single">
                  <SingleSearch settings={status.settings} queuedIds={queuedIds} />
                </TabsContent>
                <TabsContent value="batch">
                  <BatchInput settings={status.settings} />
                </TabsContent>
              </Tabs>
              <JobList jobs={status.jobs} />
              <SaveFolder folder={status.folder} />
            </div>
          </PrepareGate>
        )}
      </div>
    </div>
  );
};
