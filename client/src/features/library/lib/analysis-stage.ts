export type AnalysisStage = 'preparing' | 'separating' | 'lyrics' | 'finishing';

/**
 * The analyzer's step, read from its percent: stem separation reports 1–51
 * (51 while the stems are encoded to MP3), lyrics (transcription or alignment,
 * from the TJ video or by AI) start at 55 and run to 94, and
 * writing the result 95 and up. At 0 the analyzer is still starting, or the
 * app is looking for the song's TJ karaoke video first.
 */
export function analysisStage(percent: number): AnalysisStage {
  if (percent <= 0) {
    return 'preparing';
  }
  if (percent < 55) {
    return 'separating';
  }
  if (percent < 95) {
    return 'lyrics';
  }
  return 'finishing';
}
