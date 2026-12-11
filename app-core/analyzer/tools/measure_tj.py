"""Time ``tj_timing.time_lyrics`` on a synthetic ~4-minute song (CPU benchmark).

Renders, with ``tests/tj_synth.py``, the "original recording" of a made-up
song and a TJ-style karaoke video of it (640x360, 30 fps), then times the
app's own TJ timing on them and prints wall time, the per-stage times the
function reports and peak RSS (accuracy is covered by tests/test_tj_timing.py).

    taskset -c 0-3 env OMP_NUM_THREADS=4 python tools/measure_tj.py OUT_DIR [--minutes 4]

The rendered files stay in OUT_DIR (orig.wav, orig44.wav = 44.1 kHz stereo
copy for separation benchmarks, tj.mp4, lyrics.json) so the same song can be
fed to the separators.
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
ANALYZER = os.path.dirname(HERE)
sys.path.insert(0, ANALYZER)
sys.path.insert(0, os.path.join(ANALYZER, "tests"))

import numpy as np  # noqa: E402

import tj_synth as S  # noqa: E402
import tj_timing as T  # noqa: E402


def build_score(minutes: float) -> S.Score:
    # Verse/chorus form, repeated until the song is long enough.
    unit = ["A", "B", "C", "C", "D", "A", "C", "C"]
    form: list[str] = []
    while True:
        form.append(unit[len(form) % len(unit)])
        score = S.make_form_score(form, seed=3)
        if score.end >= minutes * 60:
            return score


def peak_rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("out")
    p.add_argument("--minutes", type=float, default=4.0)
    p.add_argument("--render-only", action="store_true")
    args = p.parse_args()
    os.makedirs(args.out, exist_ok=True)

    orig_path = os.path.join(args.out, "orig.wav")
    video_path = os.path.join(args.out, "tj.mp4")
    lyrics_path = os.path.join(args.out, "lyrics.json")
    score = build_score(args.minutes)
    if not os.path.exists(video_path):
        t = time.perf_counter()
        orig = S.render_audio(score, karaoke=False)
        S.write_wav(orig_path, orig)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", orig_path, "-ar", "44100", "-ac", "2",
                        os.path.join(args.out, "orig44.wav")], check=True)
        tj_audio = S.render_audio(score, karaoke=True)
        layouts = S.render_video(score, video_path, tj_audio, S.find_font())
        with open(lyrics_path, "w", encoding="utf-8") as f:
            json.dump({"lines": score.lines}, f, ensure_ascii=False)
        print(f"rendered {score.end:.1f} s song, {len(score.lines)} lines in {time.perf_counter() - t:.1f} s",
              flush=True)
    if args.render_only:
        return 0

    rss0 = peak_rss_mb()
    t = time.perf_counter()
    segments, stats = T.time_lyrics(video_path, orig_path, score.lines)
    wall = time.perf_counter() - t
    out = {
        "song_s": round(score.end, 1),
        "wall_s": round(wall, 2),
        "peak_rss_mb": round(peak_rss_mb(), 0),
        "peak_rss_before_mb": round(rss0, 0),
        "peak_rss_children_mb": round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024.0, 0),
        "cpu_s": round(sum(os.times()[:4]), 1),
        "threads_env": os.environ.get("OMP_NUM_THREADS"),
        "affinity": sorted(os.sched_getaffinity(0)),
        "stats": {k: (round(v, 3) if isinstance(v, float) else v) for k, v in stats.items()},
        "segments": len(segments),
    }
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
