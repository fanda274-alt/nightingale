# CPU-only analysis timings (measured 2026-12-11)

Real runs of the analyzer's own code on a 4-minute song, CPU only, 4 threads.
Goal: how long a song takes on the car PC (i3-12100, 4C/8T, 8 GB, no GPU).

## Setup

- Machine: cloud VM, `Intel(R) Xeon(R) Processor @ 2.10GHz` (family 6 model 207,
  Emerald Rapids class, AVX-512/AMX), 4 vCPUs, 16 GB. Runs pinned with
  `taskset -c 0-3`, `OMP_NUM_THREADS=4` (= what `resources.configure_thread_env`
  picks on a 4-core i3). The host is shared, so repeated runs varied by up to ~2x.
- Python 3.11 (3.10 not installed on the box), packages exactly as
  `vendor.rs::step_install_packages` lists them: torch 2.8.0, demucs 4.1.0,
  audio-separator 0.49.1, onnxruntime 1.32.0, whisperx 3.8.7rc1,
  faster-whisper 1.2.1, transformers 5.27.1. torch came from PyPI (the CUDA build,
  run on CPU) because download.pytorch.org was blocked; CPU kernels are the same.
- Song: `tests/tj_synth.py` form score, 246 s (chords, bass, drums, sung
  melody), 44.1 kHz stereo for separation; its TJ-style video is 640x360, 30 fps,
  255 s. Scripts: `app-core/analyzer/tools/measure_{tj,sep,w2v}.py`.
- Separation used the app's low-tier profile (`demucs_shifts=0`, `mdxc_overlap=2`).

## Results (246 s song, 4 threads)

| Step | Model / settings | Wall time | Peak RSS |
|---|---|---|---|
| TJ timing (`tj_timing.time_lyrics`) | 640x360 video, 32 lines | 8-18 s (3 runs) | 160 MB (+107 MB ffmpeg) |
| Key detection (`detect_key`) | - | 3 s | - |
| Separation, `stems.separate_stems` | htdemucs, shifts=0, overlap 0.25 — **random weights** (41.5 M params) | 70-84 s (2 runs) | 2.0-2.1 GB |
| Separation, `stems.separate_stems_uvr` | Mel-Band Roformer karaoke (aufr33/viperx), overlap=2, 61 chunks | **25 min 47 s** (+~16 s model load) | 3.3 GB |
| wav2vec2 CTC emissions via `ChunkedEmissionModel` (30 s windows, whole song) | wav2vec2-large xlsr shape, **random weights** (317 M params) | 45 s | 2.9 GB |
| Stems to MP3 | ffmpeg | 3 s | - |

Random weights: the pretrained htdemucs (dl.fbaipublicfiles.com) and all Hugging
Face models were blocked by the network proxy. htdemucs and wav2vec2 do the
same arithmetic whatever the weights, so time and memory are representative;
output quality is not. The Roformer karaoke model downloaded from GitHub and ran
for real (46% of CPU time was kernel time during that run, possibly VM page-fault
overhead).

## Not measured

- Whisper (language detection, transcription without lyrics), Qwen3 forced
  aligner, Parakeet: weights only on Hugging Face (blocked).
- Video/audio download time.

## Estimate for the i3-12100 (4-minute song)

Per-core FP32 throughput of an i3-12100 (AVX2 at ~4.3 GHz) is in the same range
as this VM's vCPUs (AVX-512 at ~2-3 GHz); assume the measured times ±50%.
An 8 GB CPU PC gets the light defaults (`fill_light_analysis_defaults`:
htdemucs, large-v3-turbo, beam 2), so htdemucs is the default separator there.

- TJ path = key + htdemucs + TJ timing + MP3: measured parts sum to ~1.5-2 min
  (separation is ~80% of it). With the Roformer karaoke separator: ~26-27 min.
- AI alignment with lyrics = key + htdemucs + Whisper turbo language detection
  (estimated 10-30 s, skipped when the language is known) + wav2vec2 alignment
  (45 s measured forward passes, plus ~10 s model loading, estimated):
  ~2.5-3.5 min. With Roformer: ~28 min.
- TJ timing itself saves ~1 min over wav2vec2 alignment; the separator choice
  dominates everything else.

## Separation speed settings (measured 2026-12-11, same VM, 4 threads)

The host was shared (load 3-36 during the runs), so wall times below vary a
lot; compare configs within a round.

| Setting | Wall time (246 s song) | Peak RSS |
|---|---|---|
| htdemucs overlap 0.25 (old low tier) | 107-139 s (2 runs, busy host) | 2.1 GB |
| htdemucs overlap 0.1 (new low/minimal tier) | 77-117 s (2 runs) | 2.1 GB |
| htdemucs 2 workers x 2 threads, overlap 0.25 | 67-112 s (2 runs) | 3.1 GB |
| htdemucs one 7.8 s window, 4 vs 2 threads | 1.4-1.9 s vs 2.5-3.0 s | 1.4 GB |
| htdemucs `inference_mode` vs `no_grad` | no difference (1.4-1.9 s per window) | - |
| Roformer karaoke, one 8 s chunk | 25-28 s (45 s user + 22 s sys CPU) | 2.7 GB |

- overlap 0.1 runs 36 instead of 43 windows: ~16% less work by count, 16-28%
  faster measured, peak memory unchanged. Now the low/minimal-tier default.
- 2 parallel workers cost +1 GB peak for an unclear gain: not used.
- htdemucs pads every window to its 7.8 s training length, so a shorter
  `segment` only adds windows.
- Roformer: 61 chunks x ~26 s = ~26 min, as before. overlap=1 would halve it
  but leaves no crossfade between chunks (audible seams every 8 s), so it
  stays 2. A third of its CPU time is the kernel zero-filling freshly mapped
  pages (~10.8 M page faults per chunk) for its large temporary tensors.
