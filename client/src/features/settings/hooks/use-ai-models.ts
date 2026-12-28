import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import {
  checkAiModels,
  goBackToPreviousAiModel,
  loadAiModels,
  stopAiModelUpdate,
  updateAiModel,
} from '@/bridge/ai-models';
import { t } from '@/i18n';
import { AI_MODELS, AI_MODELS_CHECK } from '@/shared/query-keys';
import type { AiModelsStatus } from '@/types/AiModelsStatus';

const CHECK_AGAIN_AFTER_MS = 10 * 60 * 1000;

const onError = () => toast.error(t('settings.ai.actionFailed'));

/** The AI models in use. Looks for newer versions when Settings is opened. */
export const useAiModels = () => {
  const queryClient = useQueryClient();
  const show = (status: AiModelsStatus) => queryClient.setQueryData(AI_MODELS, status);

  const { data } = useQuery({
    queryKey: AI_MODELS,
    queryFn: loadAiModels,
    refetchInterval: (status) =>
      status?.models.some(({ progress }) => progress !== null) === true ? 1000 : false,
  });
  const check = useQuery({
    queryKey: AI_MODELS_CHECK,
    queryFn: async () => {
      show(await checkAiModels());
      return true;
    },
    staleTime: CHECK_AGAIN_AFTER_MS,
    retry: false,
  });

  const update = useMutation({ mutationFn: updateAiModel, onSuccess: show, onError });
  const stop = useMutation({
    mutationFn: stopAiModelUpdate,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: AI_MODELS }),
    onError,
  });
  const goBack = useMutation({ mutationFn: goBackToPreviousAiModel, onSuccess: show, onError });

  return {
    models: data?.models,
    offline: data?.offline ?? false,
    checking: check.isFetching,
    checkAgain: () => void check.refetch(),
    update: update.mutate,
    stop: () => stop.mutate(),
    goBack: goBack.mutate,
  };
};

export type AiModels = ReturnType<typeof useAiModels>;
