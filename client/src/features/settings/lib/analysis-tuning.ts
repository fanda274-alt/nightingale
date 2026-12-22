import { t } from '@/i18n';
import type { AnalysisTuning } from '@/types/AnalysisTuning';

const gigabytes = (gib: number): string => `${Math.round(gib)} GB`;

/** The hardware the beam and batch size were picked for, without what could not be read. */
export const hardwareSummary = (tuning: AnalysisTuning): string => {
  const cpu =
    tuning.cpu_name?.replaceAll(/\((?:R|TM)\)/g, '') ??
    t('settings.autoTuneCpuThreads', { threads: tuning.cpu_threads });
  const memory = tuning.memory_gib === null ? null : gigabytes(tuning.memory_gib);
  const gpu = tuning.gpu_name ?? t('settings.autoTuneNoGpu');
  const gpuMemory = tuning.gpu_memory_gib === null ? '' : ` (${gigabytes(tuning.gpu_memory_gib)})`;

  return [cpu, memory, `${gpu}${gpuMemory}`].filter((part) => part !== null).join(' · ');
};

/** What the batch size does here: without a GPU the analyzer may run a smaller one. */
export const batchSizeHint = (cpuOnly: boolean): string =>
  cpuOnly ? t('settings.batchSizeCpuLimit') : t('settings.higherValuesUseMoreMemoryDescription');
