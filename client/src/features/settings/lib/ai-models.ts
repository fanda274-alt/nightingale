import type { AiModelRow } from '@/features/settings/components/constants';
import type { AiModel } from '@/types/AiModel';

export type AiModelButton = 'update' | 'stop' | 'goBack';

/** What the user can do with a model now, in the order the buttons are shown. */
export const aiModelButtons = ({ used, update, previous, progress }: AiModel): AiModelButton[] => {
  if (progress) {
    return ['stop'];
  }
  return [
    ...(used && update ? (['update'] as const) : []),
    ...(previous === null ? [] : (['goBack'] as const)),
  ];
};

/** Whether to mark the tab. A version the user went back from is still on the
 * disk and does not count. */
export const offersUpdate = (models: readonly AiModel[] | undefined): boolean =>
  models?.some(({ used, update }) => used && update !== null && update.bytes > 0) ?? false;

/** The rows of the AI tab the remote can stop at: "check again" is the last. */
export const aiModelRows = (models: readonly AiModel[] | undefined): AiModelRow[] => [
  ...(models ?? [])
    .map((model) => ({ name: `ai.${model.role}`, stops: aiModelButtons(model).length }))
    .filter(({ stops }) => stops > 0),
  { name: 'ai.check', stops: 1 },
];
