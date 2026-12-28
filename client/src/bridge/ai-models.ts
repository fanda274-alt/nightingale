import { z } from 'zod';

import type { AiModelsStatus } from '@/types/AiModelsStatus';
import type { AiRole } from '@/types/AiRole';

import { invoke } from './runtime';

const statusSchema = z.object({
  offline: z.boolean(),
  models: z.array(
    z.object({
      role: z.enum([
        'karaoke_separator',
        'qwen_aligner',
        'korean_aligner',
        'whisper_large',
        'whisper_turbo',
      ]),
      name: z.string(),
      released: z.string(),
      used: z.boolean(),
      update: z.object({ name: z.string(), released: z.string(), bytes: z.number() }).nullable(),
      previous: z.string().nullable(),
      progress: z.object({ done: z.number(), total: z.number() }).nullable(),
      error: z.enum(['no_space', 'failed']).nullable(),
    }),
  ),
}) satisfies z.ZodType<AiModelsStatus>;

export const loadAiModels = async (): Promise<AiModelsStatus> =>
  statusSchema.parse(await invoke('ai_models_status'));

/** Looks for newer versions on the internet. */
export const checkAiModels = async (): Promise<AiModelsStatus> =>
  statusSchema.parse(await invoke('check_ai_models'));

/** Starts the download and returns; the status tells how far it is. */
export const updateAiModel = async (role: AiRole): Promise<AiModelsStatus> =>
  statusSchema.parse(await invoke('update_ai_model', { role }));

export const stopAiModelUpdate = async (): Promise<void> => {
  await invoke('stop_ai_model_update');
};

export const goBackToPreviousAiModel = async (role: AiRole): Promise<AiModelsStatus> =>
  statusSchema.parse(await invoke('go_back_to_previous_ai_model', { role }));
