import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { saveConfig } from '@/bridge/config';
import { t } from '@/i18n';
import { useConfig } from '@/shared/config/use-config';
import { AI_MODELS, CONFIG } from '@/shared/query-keys';
import type { AppConfig } from '@/types/AppConfig';

export const useConfigMutation = (enabled = true) => {
  const queryClient = useQueryClient();
  // Keeps the config query mounted (and fetched) where `enabled`.
  useConfig(enabled);

  return useMutation({
    // Only the changed fields go out: the backend merges them into the stored
    // config, so a stale copy here can't revert anything else.
    mutationFn: async (partialConfig: Partial<AppConfig>) => saveConfig(partialConfig),
    onSuccess: (savedConfig) => {
      queryClient.setQueryData(CONFIG, savedConfig);
      void queryClient.invalidateQueries({ queryKey: CONFIG });
      // Which AI models count as used follows from the analysis settings.
      void queryClient.invalidateQueries({ queryKey: AI_MODELS });
    },
    onError: (error: Error) => {
      toast.error(
        t('shared.config.useConfigMutation.errorUpdatingTheLocalConfig', { value1: error.message }),
      );
    },
  });
};
