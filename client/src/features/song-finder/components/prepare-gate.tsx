import type { ReactNode } from 'react';

import { useShouldRunSetup } from '@/features/setup/hooks/use-should-run-setup';
import { t } from '@/i18n';
import { Alert, AlertDescription } from '@/shared/components/ui/alert';
import { Button } from '@/shared/components/ui/button';
import { Spinner } from '@/shared/components/ui/spinner';
import type { SongFinderEnv } from '@/types/SongFinderEnv';

type PrepareGateProps = {
  env: SongFinderEnv;
  onRetry: () => void;
  children: ReactNode;
};

/** Shows the song finder only once its tools are installed. */
export const PrepareGate = ({ env, onRetry, children }: PrepareGateProps) => {
  const { setShouldRunSetup } = useShouldRunSetup();

  if (env.state === 'ready') {
    return children;
  }

  if (env.state === 'needs_setup') {
    return (
      <Alert>
        <AlertDescription className="flex flex-col items-start gap-3">
          {t('songFinder.prepare.needsSetup')}
          <Button onClick={() => setShouldRunSetup(true)}>
            {t('songFinder.prepare.goToSetup')}
          </Button>
        </AlertDescription>
      </Alert>
    );
  }

  if (env.state === 'failed') {
    return (
      <Alert variant="destructive">
        <AlertDescription className="flex flex-col items-start gap-3">
          {t('songFinder.prepare.failed', { message: env.message ?? '' })}
          <Button variant="outline" onClick={onRetry}>
            {t('songFinder.prepare.retry')}
          </Button>
        </AlertDescription>
      </Alert>
    );
  }

  return (
    <output className="flex items-center gap-2 text-sm text-muted-foreground">
      <Spinner />
      {t('songFinder.prepare.preparing')}
    </output>
  );
};
