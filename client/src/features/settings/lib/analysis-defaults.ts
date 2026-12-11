import { DEFAULTS, SEPARATORS } from '@/features/settings/components/constants';
import { t, translateText, type TranslationKey } from '@/i18n';
import type { AnalysisDefaults } from '@/types/AnalysisDefaults';

/**
 * What "Restore defaults" saves: the app defaults with this PC's analysis
 * defaults, the light ones a fresh install picks without a GPU. Without them
 * (the backend could not be asked) the plain defaults.
 */
export const restoredDefaults = (machine: AnalysisDefaults | undefined): typeof DEFAULTS =>
  machine === undefined
    ? DEFAULTS
    : {
        ...DEFAULTS,
        separator: machine.separator,
        whisper_model: machine.whisper_model,
        beam_size: machine.beam_size,
        batch_size: machine.batch_size,
      };

const CPU_SEPARATOR_TIME: Partial<Record<string, TranslationKey>> = {
  karaoke: 'settings.separatorCpuTime.karaoke',
  demucs: 'settings.separatorCpuTime.demucs',
};

/**
 * The estimated time a song takes with `separator` on a PC without a GPU,
 * measured on a 4-thread car PC; nothing where a GPU does the work.
 */
export const separatorCpuTime = (
  separator: string,
  cpuOnly: boolean,
): TranslationKey | undefined => (cpuOnly ? CPU_SEPARATOR_TIME[separator] : undefined);

/** The separator choices, each with its estimated time per song when this PC has no GPU. */
export const separatorOptions = (
  cpuOnly: boolean,
): { value: string; label: string; description?: string }[] =>
  SEPARATORS.map((option) => {
    const time = separatorCpuTime(option.value, cpuOnly);
    const description =
      option.description === undefined ? undefined : translateText(option.description);
    return {
      value: option.value,
      label: option.label,
      description: time === undefined ? description : [description, t(time)].join(' ').trim(),
    };
  });
