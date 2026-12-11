"""Time wav2vec2-large CTC emissions (the alignment model's forward passes) on CPU.

    taskset -c 0-3 env OMP_NUM_THREADS=4 python tools/measure_w2v.py SONG.wav [--chunk 30]

Korean lyrics align with a wav2vec2 "large" xlsr model (24 layers, 1024 wide,
~315 M parameters) through whisperx. The weights live on Hugging Face; when
they can't be downloaded this builds the same architecture with random
weights. The forward pass does the same arithmetic whatever the weights, so
time and memory are representative; the emissions are noise. Runs the whole
song through the app's ``ChunkedEmissionModel`` (the low tier's 30 s windows),
which is the worst case: lyrics without line timings, one segment per song.
Does not include the CTC trellis/backtrack (milliseconds to a second) or the
model load from disk.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import resources  # noqa: E402

resources.configure_thread_env()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("song")
    p.add_argument("--chunk", type=float, default=30.0)
    args = p.parse_args()

    import numpy as np
    import torch
    from transformers import Wav2Vec2Config, Wav2Vec2ForCTC

    from chunked_emissions import ChunkedEmissionModel

    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", args.song, "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         check=True, capture_output=True).stdout
    audio = torch.from_numpy(np.frombuffer(raw, dtype=np.float32).copy())[None]

    # wav2vec2-large-xlsr-53 shape (as in the Korean fine-tunes whisperx uses).
    cfg = Wav2Vec2Config(hidden_size=1024, num_hidden_layers=24, num_attention_heads=16, intermediate_size=4096,
                         feat_extract_norm="layer", do_stable_layer_norm=True, conv_bias=True,
                         feat_extract_activation="gelu", vocab_size=1200)
    torch.manual_seed(0)
    model = Wav2Vec2ForCTC(cfg).eval()
    params = sum(p.numel() for p in model.parameters())
    wrapped = ChunkedEmissionModel(model, "huggingface", args.chunk) if args.chunk > 0 else model
    t = time.perf_counter()
    with torch.inference_mode():
        logits = wrapped(audio).logits
    wall = time.perf_counter() - t
    print(json.dumps({
        "audio_s": round(audio.shape[-1] / 16000, 1),
        "chunk_s": args.chunk,
        "params_m": round(params / 1e6, 1),
        "frames": int(logits.shape[1]),
        "torch_threads": torch.get_num_threads(),
        "wall_s": round(wall, 1),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0),
    }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
