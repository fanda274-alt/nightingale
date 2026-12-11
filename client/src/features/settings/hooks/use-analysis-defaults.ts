import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';

import { analysisDefaults } from '@/bridge/config';
import { restoredDefaults } from '@/features/settings/lib/analysis-defaults';
import { ANALYSIS_DEFAULTS } from '@/shared/query-keys';

const ANALYSIS_DEFAULTS_QUERY = {
  queryKey: ANALYSIS_DEFAULTS,
  queryFn: analysisDefaults,
  staleTime: Infinity,
  retry: false,
} as const;

/**
 * This PC's analysis defaults: whether it has no GPU (for the separator's time
 * notes) and what "Restore defaults" should save, the light settings a fresh
 * install picks on a CPU-only PC.
 */
export const useAnalysisDefaults = () => {
  const queryClient = useQueryClient();
  const { data } = useQuery(ANALYSIS_DEFAULTS_QUERY);

  const fetchRestoredDefaults = useCallback(async () => {
    const machine = await queryClient.fetchQuery(ANALYSIS_DEFAULTS_QUERY).catch(() => undefined);
    return restoredDefaults(machine);
  }, [queryClient]);

  return { cpuOnly: data?.cpu_only === true, fetchRestoredDefaults };
};
