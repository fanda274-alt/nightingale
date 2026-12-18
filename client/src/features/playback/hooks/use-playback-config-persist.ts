/**
 * Keeps a ref to the latest app config so partial updates can be persisted
 * without listing `config` in callback dependency arrays.
 */

import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import { toast } from 'sonner';

import { saveConfig } from '@/bridge/config';
import { optimisticConfig } from '@/features/playback/lib/optimistic-config';
import { t } from '@/i18n';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';
import { CONFIG } from '@/shared/query-keys';
import type { AppConfig } from '@/types/AppConfig';

/**
 * The change shown at once was not kept: says so, and reloads the stored
 * config so the setting on screen goes back to the saved value.
 */
function reportFailedSave(queryClient: QueryClient, error: unknown): void {
  toast.error(
    t('shared.config.useConfigMutation.errorUpdatingTheLocalConfig', {
      value1: error instanceof Error ? error.message : String(error),
    }),
  );
  void queryClient.invalidateQueries({ queryKey: CONFIG });
}

export function usePlaybackConfigPersist(config: AppConfig | null) {
  const queryClient = useQueryClient();
  const configRef = useLatestRef(config);

  const persistConfig = useCallback(
    (patch: Partial<AppConfig>) => {
      // The cache, not the rendered config: a second call in the same handler
      // must build on the first one's change, not undo it until the save returns.
      const next = optimisticConfig(
        queryClient.getQueryData<AppConfig>(CONFIG),
        configRef.current,
        patch,
      );
      if (!next) {
        return;
      }

      queryClient.setQueryData(CONFIG, next);
      void saveConfig(patch).then(
        (savedConfig) => queryClient.setQueryData(CONFIG, savedConfig),
        (error: unknown) => reportFailedSave(queryClient, error),
      );
    },
    [configRef, queryClient],
  );

  return persistConfig;
}
