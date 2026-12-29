import { formatBytes } from '@/features/library/utils/stats';
import type { AiModels } from '@/features/settings/hooks/use-ai-models';
import { aiModelButtons, aiModelRows, type AiModelButton } from '@/features/settings/lib/ai-models';
import { t, useTranslation, type TranslationKey } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import { Field, FieldGroup } from '@/shared/components/ui/field';
import { Label } from '@/shared/components/ui/label';
import { Progress } from '@/shared/components/ui/progress';
import type { AiModel } from '@/types/AiModel';
import type { AiModelError } from '@/types/AiModelError';
import type { AiRole } from '@/types/AiRole';

import { Hint } from './settings-controls';

const ROLE_LABELS: Record<AiRole, TranslationKey> = {
  karaoke_separator: 'settings.ai.karaokeSeparator',
  qwen_aligner: 'settings.ai.qwenAligner',
  korean_aligner: 'settings.ai.koreanAligner',
  whisper_large: 'settings.ai.whisperLarge',
  whisper_turbo: 'settings.ai.whisperTurbo',
};

const ERROR_LABELS: Record<AiModelError, TranslationKey> = {
  no_space: 'settings.ai.noSpace',
  failed: 'settings.ai.failed',
};

const stateLine = ({ used, update }: AiModel): string => {
  if (!used) {
    return t('settings.ai.notUsed');
  }
  if (!update) {
    return t('settings.ai.upToDate');
  }
  const { name, released, bytes } = update;
  return bytes === 0
    ? t('settings.ai.newVersionDownloaded', { name, released })
    : t('settings.ai.newVersion', { name, released, size: formatBytes(bytes) });
};

const DownloadProgress = ({ done, total }: { done: number; total: number }) => (
  <>
    <Progress value={done} max={total} />
    <Hint>
      {done < total
        ? t('settings.ai.downloading', { done: formatBytes(done), total: formatBytes(total) })
        : t('settings.ai.verifying')}
    </Hint>
  </>
);

type AiModelsTabProps = {
  ai: AiModels;
  getFocusClassName: (segment: number, slot?: number) => string;
};

export function AiModelsTab({ ai, getFocusClassName }: AiModelsTabProps) {
  useTranslation();
  const { models = [] } = ai;
  const rows = aiModelRows(models);
  const updating = models.some(({ progress }) => progress);
  const segment = (name: string) => rows.findIndex((row) => row.name === name) + 1;

  const button = (model: AiModel, kind: AiModelButton, slot: number) => {
    const { label, onClick } = {
      update: { label: t('settings.ai.update'), onClick: () => ai.update(model.role) },
      stop: { label: t('settings.ai.stop'), onClick: ai.stop },
      goBack: {
        label: t('settings.ai.goBack', { name: model.previous ?? '' }),
        onClick: () => ai.goBack(model.role),
      },
    }[kind];
    return (
      <Button
        key={kind}
        variant={kind === 'update' ? 'default' : 'outline'}
        disabled={updating && kind !== 'stop'}
        onClick={onClick}
        className={getFocusClassName(segment(`ai.${model.role}`), slot)}
      >
        {label}
      </Button>
    );
  };

  return (
    <FieldGroup>
      <Hint>{t('settings.ai.intro')}</Hint>

      {models.map((model) => {
        const buttons = aiModelButtons(model);
        return (
          <Field key={model.role}>
            <Label>{t(ROLE_LABELS[model.role])}</Label>
            <Hint>
              {model.used
                ? t('settings.ai.inUse', { name: model.name, released: model.released })
                : `${model.name} (${model.released})`}
            </Hint>
            {model.progress ? (
              <DownloadProgress {...model.progress} />
            ) : (
              <Hint>{stateLine(model)}</Hint>
            )}
            {model.error && !model.progress && (
              <p role="alert" className="text-sm text-destructive">
                {t(ERROR_LABELS[model.error])}
              </p>
            )}
            {buttons.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {buttons.map((kind, slot) => button(model, kind, slot))}
              </div>
            )}
          </Field>
        );
      })}

      <Field>
        <Hint>{ai.offline && !ai.checking ? t('settings.ai.offline') : '\u00a0'}</Hint>
        <div>
          <Button
            variant="outline"
            disabled={ai.checking}
            onClick={ai.checkAgain}
            className={getFocusClassName(segment('ai.check'))}
          >
            {t(ai.checking ? 'settings.ai.checking' : 'settings.ai.checkAgain')}
          </Button>
        </div>
      </Field>
    </FieldGroup>
  );
}
