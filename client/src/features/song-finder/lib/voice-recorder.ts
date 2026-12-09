export type VoiceResult =
  | { kind: 'audio'; pcm16k: Int16Array }
  | { kind: 'mic_silent' }
  | { kind: 'no_voice' };

const TARGET_RATE = 16000;
const BLOCK_SECONDS = 0.1;
const MAX_BLOCKS = 100;
const EARLY_START_BLOCKS = 3;
const QUIET_BLOCKS_TO_STOP = 15;
const START_LEVEL = 0.01;
const EARLY_START_LEVEL = 0.02;
const MIN_QUIET_LEVEL = 0.008;
const NO_VOICE_PEAK = 0.005;

const rms = (block: Float32Array): number => {
  let sum = 0;
  for (const sample of block) {
    sum += sample * sample;
  }
  return Math.sqrt(sum / block.length);
};

/**
 * Records one spoken song title from microphone frames in 0.1 s blocks: it
 * starts once the level rises above the room's noise floor, stops after
 * 1.5 s of quiet or at 10 s, and keeps quiet microphones usable.
 */
export class VoiceRecorder {
  private readonly sampleRate: number;
  private readonly blocks: Float32Array[] = [];
  private current: Float32Array;
  private filled = 0;
  private floor = Number.POSITIVE_INFINITY;
  private peak = 0;
  private speechPeak = 0;
  private started = false;
  private quietBlocks = 0;
  private done = false;

  constructor(sampleRate: number) {
    this.sampleRate = sampleRate;
    this.current = new Float32Array(Math.max(1, Math.round(sampleRate * BLOCK_SECONDS)));
  }

  /** Adds microphone samples; returns true once recording should stop. */
  push(samples: ArrayLike<number>): boolean {
    for (let index = 0; index < samples.length && !this.done; index += 1) {
      this.current[this.filled] = samples[index];
      this.filled += 1;
      if (this.filled === this.current.length) {
        this.closeBlock();
      }
    }
    return this.done;
  }

  finish(): VoiceResult {
    if (this.peak === 0) {
      return { kind: 'mic_silent' };
    }
    if (!this.started && this.peak < NO_VOICE_PEAK) {
      return { kind: 'no_voice' };
    }
    const total = this.blocks.reduce((sum, block) => sum + block.length, 0) + this.filled;
    const recording = new Float32Array(total);
    let offset = 0;
    for (const block of this.blocks) {
      recording.set(block, offset);
      offset += block.length;
    }
    recording.set(this.current.subarray(0, this.filled), offset);
    return { kind: 'audio', pcm16k: resampleTo16k(recording, this.sampleRate) };
  }

  private closeBlock(): void {
    const block = this.current;
    this.blocks.push(block);
    this.current = new Float32Array(block.length);
    this.filled = 0;
    this.track(rms(block));
    if (this.blocks.length >= MAX_BLOCKS) {
      this.done = true;
    }
  }

  private track(level: number): void {
    this.peak = Math.max(this.peak, level);
    this.floor = Math.min(this.floor, level);
    if (!this.started) {
      const speakingRightAway =
        this.blocks.length <= EARLY_START_BLOCKS && level > EARLY_START_LEVEL;
      if (level > Math.max(START_LEVEL, this.floor * 3) || speakingRightAway) {
        this.started = true;
        this.speechPeak = level;
      }
      return;
    }
    this.speechPeak = Math.max(this.speechPeak, level);
    let quietLevel = Math.max(MIN_QUIET_LEVEL, this.speechPeak * 0.3);
    if (this.floor < quietLevel) {
      quietLevel = Math.max(quietLevel, this.floor * 1.5);
    }
    this.quietBlocks = level < quietLevel ? this.quietBlocks + 1 : 0;
    if (this.quietBlocks >= QUIET_BLOCKS_TO_STOP) {
      this.done = true;
    }
  }
}

/** Linear-interpolation resample to 16 kHz signed 16-bit PCM, clamped to [-1, 1]. */
export const resampleTo16k = (samples: Float32Array, rate: number): Int16Array => {
  const length = Math.floor((samples.length * TARGET_RATE) / rate);
  const output = new Int16Array(length);
  const step = rate / TARGET_RATE;
  const last = samples.length - 1;
  for (let index = 0; index < length; index += 1) {
    const position = index * step;
    const before = Math.floor(position);
    const after = Math.min(before + 1, last);
    const value = samples[before] + (samples[after] - samples[before]) * (position - before);
    output[index] = Math.round(Math.max(-1, Math.min(1, value)) * 32767);
  }
  return output;
};
