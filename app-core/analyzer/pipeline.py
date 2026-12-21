"""Shared analysis pipeline used by both server.py and analyze.py."""

import json
import math
import os
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor

import lyrics_fallback
from audio import check_stem_space, run_ffmpeg_atomic, write_json_atomic
from gpu import hard_free_gpu, log_vram
from whisper_compat import progress
from key_detect import detect_key_or_none
from stems import separate_stems, separate_stems_uvr, separation_limit
from transcribe import transcribe_vocals
from align import align_lyrics
from tj_transcript import lyrics_language, try_tj_transcript
from resources import is_memory_error


STEM_DEFAULT_KEY = "C"
"""Key the stems are named after when none was detected (as before)."""


def convert_to_mp3(src, dest_mp3):
    run_ffmpeg_atomic(["-y", "-i", src, "-c:a", "libmp3lame", "-q:a", "2"], dest_mp3, "MP3 conversion", "mp3")
    if os.path.isfile(dest_mp3):
        try:
            os.remove(src)
        except OSError as e:
            # The MP3 is written; on Windows an antivirus scan can still hold
            # the just-written WAV. Its temp folder is cleaned up later anyway.
            print(f"[nightingale:LOG] Could not remove {src}: {e}", flush=True)


def convert_stems_to_mp3(vocals_src, vocals_mp3, instrumental_src, instrumental_mp3):
    """Encode both stems to MP3 at the same time.

    LAME is single-threaded and the two encodes are independent, so running
    them side by side takes about half the wall time on a 4-core CPU (the
    files written are the same). The first error is raised once both finish.
    """
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="nightingale_mp3") as pool:
        jobs = [pool.submit(convert_to_mp3, vocals_src, vocals_mp3),
                pool.submit(convert_to_mp3, instrumental_src, instrumental_mp3)]
    for job in jobs:
        job.result()


def _reject_constant(name):
    raise ValueError(f"{name} is not valid JSON")


def _load_json(path):
    """Parse ``path`` as the app reads it: NaN/Infinity, which Python accepts
    but serde_json does not, make the file unreadable. Raises OSError/ValueError."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f, parse_constant=_reject_constant)


def _readable_json(path):
    try:
        _load_json(path)
        return True
    except (OSError, ValueError):
        return False


def normalize_tempo(tempo):
    try:
        t = float(tempo)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(t) or t <= 0:
        return 1.0
    return round(t + 1e-8, 1)


def format_tempo(tempo):
    return f"{normalize_tempo(tempo):.1f}"


def sanitize_key(key):
    raw = str(key or "").strip()
    out = []
    for ch in raw:
        if ch.isalnum() or ch in ("#", "b"):
            out.append(ch)
        elif ch in (" ", "-", "_"):
            out.append("_")
    cleaned = "".join(out).strip("_")
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned or "Unknown"


def copy_stem(src, dest):
    run_ffmpeg_atomic(["-y", "-i", src, "-c:a", "copy"], dest, "Stem copy", "mp3")


def instrumental_stem_path(output_dir, file_hash, key, tempo):
    """Where :func:`separate_and_cache` keeps the instrumental stem."""
    return os.path.join(
        output_dir, f"{file_hash}_instrumental_{sanitize_key(key)}_{format_tempo(tempo)}.mp3"
    )


def separate_and_cache(audio_path, output_dir, file_hash, separator, device, key, tempo, free_gpu_fn=None):
    """Run stem separation or reuse cached stems. Returns the vocals path."""
    key_safe = sanitize_key(key)
    tempo_safe = format_tempo(tempo)
    final_vocals = os.path.join(output_dir, f"{file_hash}_vocals_{key_safe}_{tempo_safe}.mp3")
    final_instrumental = os.path.join(output_dir, f"{file_hash}_instrumental_{key_safe}_{tempo_safe}.mp3")

    if os.path.isfile(final_vocals) and os.path.isfile(final_instrumental):
        progress(50, "Stems already cached, skipping separation")
        return final_vocals

    legacy_mp3_v = os.path.join(output_dir, f"{file_hash}_vocals.mp3")
    legacy_mp3_i = os.path.join(output_dir, f"{file_hash}_instrumental.mp3")
    if os.path.isfile(legacy_mp3_v) and os.path.isfile(legacy_mp3_i):
        progress(50, "Copying legacy mp3 stems to key/tempo variant...")
        copy_stem(legacy_mp3_v, final_vocals)
        copy_stem(legacy_mp3_i, final_instrumental)
        return final_vocals

    for ext in (".ogg", ".wav"):
        legacy_v = os.path.join(output_dir, f"{file_hash}_vocals{ext}")
        legacy_i = os.path.join(output_dir, f"{file_hash}_instrumental{ext}")
        if os.path.isfile(legacy_v) and os.path.isfile(legacy_i):
            progress(50, f"Converting legacy {ext} stems to MP3...")
            convert_stems_to_mp3(legacy_v, final_vocals, legacy_i, final_instrumental)
            return final_vocals

    # Fail now, with a readable message, rather than after minutes of
    # separation on a drive that cannot hold the stems.
    # Decoding stops a second past the separation limit, so no more than
    # that is ever written, whatever length the file's header claims.
    check_stem_space(audio_path, tempfile.gettempdir(), output_dir,
                     max_secs=separation_limit() + 1)
    # ignore_cleanup_errors: on Windows an antivirus scan can still hold a
    # just-written stem; failing the finished analysis over that is wrong.
    with tempfile.TemporaryDirectory(prefix="nightingale_", ignore_cleanup_errors=True) as work_dir:
        if separator == "karaoke":
            torch_home = os.environ.get("TORCH_HOME", "")
            models_base = os.path.dirname(torch_home) if torch_home else output_dir
            uvr_models_dir = os.path.join(models_base, "audio_separator")
            os.makedirs(uvr_models_dir, exist_ok=True)
            vp, ip = separate_stems_uvr(audio_path, work_dir, uvr_models_dir)
        else:
            vp, ip = separate_stems(audio_path, work_dir, device)
        progress(51, "Saving stems to cache...")
        convert_stems_to_mp3(vp, final_vocals, ip, final_instrumental)

    if free_gpu_fn:
        free_gpu_fn()

    return final_vocals


def _saved_lines(lyrics_path):
    try:
        with open(lyrics_path, encoding="utf-8") as f:
            return [str(line) for line in json.load(f).get("lines") or []]
    except (OSError, ValueError, AttributeError):
        return []


def transcribe_or_align(
    vocals_path, audio_path, device, *,
    model_name, beam_size=5, batch_size=16,
    engine="whisper",
    lyrics_path=None, language_override=None,
    whisper_model=None, pre_align_cleanup=None,
    internet_lyrics_path=None, song_title="", song_artist="",
):
    """Choose between lyrics alignment and full transcription.

    Without lyrics and with ``internet_lyrics_path`` (where the song's lyrics
    file goes), the vocals are transcribed and, when what was heard can be
    compared, LRCLIB/NetEase are searched again; a result whose lyrics hold
    the sung words is saved there and aligned instead (:mod:`lyrics_fallback`).
    Lyrics already in that file (saved by an attempt that then ran out of
    memory, or by the user meanwhile) are aligned without searching or
    transcribing again.
    """
    if not (lyrics_path and os.path.isfile(lyrics_path)) and internet_lyrics_path \
            and os.path.isfile(internet_lyrics_path):
        lyrics_fallback.log(f"Aligning the lyrics already saved to {internet_lyrics_path}")
        lyrics_path = internet_lyrics_path
        language_override = lyrics_language(_saved_lines(lyrics_path), language_override)

    if lyrics_path and os.path.isfile(lyrics_path):
        print(f"[nightingale:LOG] Using pre-fetched lyrics: {lyrics_path}", flush=True)
        return align_lyrics(
            lyrics_path, vocals_path, device,
            model_name=model_name,
            language_override=language_override,
            whisper_model=whisper_model,
            pre_align_cleanup=pre_align_cleanup,
        )

    transcript = transcribe_vocals(
        vocals_path, audio_path, device,
        model_name=model_name,
        beam_size=beam_size,
        batch_size=batch_size,
        engine=engine,
        language_override=language_override,
        whisper_model=whisper_model,
        pre_align_cleanup=pre_align_cleanup,
    )
    if not internet_lyrics_path:
        return transcript
    if not lyrics_fallback.could_choose(transcript):
        lyrics_fallback.log("No Korean, Japanese or Chinese words heard; not searching")
        return transcript
    candidates, duration = lyrics_fallback.search(audio_path, song_title, song_artist)
    if not candidates:
        lyrics_fallback.log("No internet lyrics found; keeping the speech-recognition transcript")
        return transcript

    pick = lyrics_fallback.save_match(candidates, transcript, duration, internet_lyrics_path)
    if pick is None:
        return transcript
    try:
        result = align_lyrics(
            internet_lyrics_path, vocals_path, device,
            model_name=model_name,
            language_override=lyrics_language(pick["lines"], language_override) or transcript.get("language"),
            whisper_model=whisper_model,
            pre_align_cleanup=pre_align_cleanup,
        )
    except Exception as e:
        if is_memory_error(e):
            raise
        traceback.print_exc()
        lyrics_fallback.log(f"aligning the internet lyrics failed ({e!r}); "
                            "keeping the speech-recognition transcript")
        lyrics_fallback.discard(internet_lyrics_path, pick)
        return transcript
    result["lyrics_fallback"] = f"{pick['source']}:{pick['id']}"
    return result


def _stamp_key(transcript, found_key, stem_key):
    """Write the key the stems are named after; mark it when it is only the default."""
    transcript["key"] = stem_key
    if found_key is None:
        transcript["key_detected"] = False
    else:
        transcript.pop("key_detected", None)


def run_pipeline(
    audio_path, output_dir, file_hash, device, *,
    model_name="large-v3", beam_size=5, batch_size=16,
    separator="karaoke", engine="whisper",
    lyrics_path=None, language_override=None,
    whisper_model=None, pre_align_cleanup=None, free_gpu_fn=None,
    skip_transcription=False,
    skip_separation=False,
    tj_video=None,
    internet_lyrics=True, song_title="", song_artist="",
):
    """Full analysis pipeline: stem separation -> transcription -> save.

    Without ``lyrics``, ``internet_lyrics`` searches the web for them again
    and uses a result only when it matches the sung words (see
    :func:`transcribe_or_align`); "transcribe only" turns it off.

    With lyrics and a ``tj_video`` (a TJ karaoke video of the same song), the
    lyric timing is first read from the video's colour wipe; when that is not
    usable for any reason the usual lyrics alignment runs unchanged.

    When ``skip_transcription`` is set, an existing (LRC-provided) transcript is
    kept as-is: only key detection and stem separation run, and the detected key
    is patched into the transcript. When ``skip_separation`` is also set, stem
    separation is skipped too (the song plays over its original mix); only the
    key is detected and stamped onto the provided transcript.
    """
    os.makedirs(output_dir, exist_ok=True)

    transcript_path = os.path.join(output_dir, f"{file_hash}_transcript.json")
    transcript_exists = os.path.isfile(transcript_path)
    if transcript_exists and not skip_transcription and not _readable_json(transcript_path):
        # Left truncated by an older, non-atomic write: analyze again
        # instead of keeping a broken song "already analyzed" forever.
        print(f"[nightingale:LOG] Transcript unreadable, analyzing again: {transcript_path}", flush=True)
        transcript_exists = False
    if transcript_exists and not skip_transcription:
        progress(100, "Already analyzed, skipping")
        return

    provided = None
    if skip_transcription:
        # A key-only or stems-only pass keeps the provided (LRC) transcript.
        # Without one, writing key and tempo alone would leave a "finished"
        # transcript with no lyrics that the app counts as analyzed.
        try:
            provided = _load_json(transcript_path)
        except (OSError, ValueError) as e:
            raise RuntimeError(f"No provided transcript to keep for this pass: {e}") from e
        if not isinstance(provided, dict):
            raise RuntimeError("No provided transcript to keep for this pass: not a JSON object")

    progress(2, f"Using device: {device}")

    try:
        log_vram("phase:start")
        found_key = detect_key_or_none(audio_path)
        # Stem files are named after the key, so they need one even when
        # detection failed; ``key_detected`` then tells the two cases apart.
        detected_key = found_key or STEM_DEFAULT_KEY
        tempo = 1.0

        vocals_path = None
        if not skip_separation:
            vocals_path = separate_and_cache(
                audio_path, output_dir, file_hash, separator, device,
                key=detected_key,
                tempo=tempo,
                free_gpu_fn=free_gpu_fn,
            )
            log_vram("phase:after_separation")

        if skip_transcription:
            # Keep the provided LRC transcript; only stamp key/tempo onto it.
            transcript = provided
            if skip_separation:
                # No stems are named after the key: leave it unknown (null),
                # which the app records instead of a made-up "C".
                transcript["key"] = found_key
                transcript.pop("key_detected", None)
            else:
                _stamp_key(transcript, found_key, detected_key)
            transcript["tempo"] = normalize_tempo(tempo)
            progress(95, "Writing transcript...")
            write_json_atomic(transcript_path, transcript)
            return

        transcript = None
        tj_unused: list[str] = []
        if tj_video and lyrics_path:
            instrumental = None
            if not skip_separation:
                instrumental = instrumental_stem_path(output_dir, file_hash, detected_key, tempo)
            transcript = try_tj_transcript(
                tj_video, audio_path, lyrics_path,
                language_override=language_override,
                sync_audio_path=instrumental,
                unused=tj_unused,
            )

        if transcript is None:
            if callable(whisper_model):
                whisper_model = whisper_model()

            transcript = transcribe_or_align(
                vocals_path, audio_path, device,
                model_name=model_name,
                beam_size=beam_size,
                batch_size=batch_size,
                engine=engine,
                lyrics_path=lyrics_path,
                language_override=language_override,
                whisper_model=whisper_model,
                pre_align_cleanup=pre_align_cleanup,
                internet_lyrics_path=(
                    os.path.join(output_dir, f"{file_hash}_lyrics.json")
                    if internet_lyrics and not lyrics_path else None
                ),
                song_title=song_title or "",
                song_artist=song_artist or "",
            )
            if tj_unused:
                # The app reads this to stop downloading a video it cannot read.
                transcript["tj_unused"] = tj_unused[0]
        log_vram("phase:after_transcribe_or_align")

        _stamp_key(transcript, found_key, detected_key)
        transcript["tempo"] = normalize_tempo(tempo)

        progress(95, "Writing transcript...")
        write_json_atomic(transcript_path, transcript)
    finally:
        hard_free_gpu("pipeline_end")
