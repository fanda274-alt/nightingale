"""Time the app's own stem separation (``stems.py``) on CPU.

    taskset -c 0-3 env OMP_NUM_THREADS=4 NIGHTINGALE_THREADS=4 \
        python tools/measure_sep.py karaoke SONG.wav WORK_DIR MODELS_DIR [--tier low]
    ... python tools/measure_sep.py demucs-random SONG.wav WORK_DIR - [--tier minimal]

``karaoke`` runs ``stems.separate_stems_uvr`` (the Roformer karaoke model,
downloaded by audio-separator into MODELS_DIR). ``demucs`` runs
``stems.separate_stems`` with the pretrained htdemucs. ``demucs-random`` runs
the same code with an htdemucs-shaped model with random weights, for when the
pretrained weights can't be downloaded: htdemucs does the same arithmetic
whatever its weights are, so time and memory match; the stems are noise.

Prints wall time (load / separate), peak RSS of this process and the profile.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import resources  # noqa: E402

resources.configure_thread_env()


class RssSampler(threading.Thread):
    """Peak RSS over time (ru_maxrss only gives the overall peak)."""

    def __init__(self):
        super().__init__(daemon=True)
        self.samples: list[tuple[float, float]] = []
        self.stop = False

    def run(self):
        t0 = time.perf_counter()
        while not self.stop:
            with open("/proc/self/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        self.samples.append((time.perf_counter() - t0, int(line.split()[1]) / 1024.0))
            time.sleep(0.25)


def random_htdemucs():
    from fractions import Fraction

    from demucs.htdemucs import HTDemucs

    # Shape of the pretrained "htdemucs" (955717e8): 4 sources, 7.8 s segments,
    # 512-channel bottleneck around the cross-domain transformer.
    model = HTDemucs(sources=["drums", "bass", "other", "vocals"], samplerate=44100, audio_channels=2,
                     segment=Fraction(39, 5), bottom_channels=512)
    model.eval()
    return model


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("which", choices=["karaoke", "demucs", "demucs-random"])
    p.add_argument("song")
    p.add_argument("work")
    p.add_argument("models")
    p.add_argument("--tier", default="low")
    args = p.parse_args()
    os.environ["NIGHTINGALE_RESOURCE_TIER"] = args.tier
    os.makedirs(args.work, exist_ok=True)

    import torch

    import stems

    profile = resources.select_profile("cpu", separator="demucs" if "demucs" in args.which else "karaoke")
    resources.set_active_profile(profile)
    resources.apply_torch_threads(profile.threads)

    sampler = RssSampler()
    sampler.start()
    t0 = time.perf_counter()
    if args.which == "karaoke":
        vocals, inst = stems.separate_stems_uvr(args.song, args.work, args.models)
    else:
        if args.which == "demucs-random":
            import demucs.pretrained

            demucs.pretrained.get_model = lambda name: random_htdemucs()
        vocals, inst = stems.separate_stems(args.song, args.work, "cpu")
    wall = time.perf_counter() - t0
    sampler.stop = True
    sampler.join()
    params = None
    if args.which != "karaoke":
        params = sum(p.numel() for p in random_htdemucs().parameters()) if args.which == "demucs-random" else None
    print(json.dumps({
        "which": args.which,
        "profile": str(profile),
        "torch": torch.__version__,
        "torch_threads": torch.get_num_threads(),
        "wall_s": round(wall, 1),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0),
        "rss_trace_peak_mb": round(max(v for _, v in sampler.samples)) if sampler.samples else None,
        "htdemucs_params": params,
        "outputs": [os.path.basename(vocals), os.path.basename(inst)],
    }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
