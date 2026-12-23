"""Bounded-memory CTC emissions for wav2vec2-style align models.

``whisperx.align`` and ``ctc_align`` run the align model on each segment's
whole waveform in one forward pass. When lyrics come without line timings the
segment is the entire vocal region (3-4 minutes), and nearly all the memory of
such a pass goes to the feature encoder: its first conv layer alone outputs
512 x (samples/5) floats (~1.4 GB for 3.5 minutes), and each step on it makes
another copy. Torch for Windows keeps most of such large blocks once they are
freed, so one 3.5-minute song took 14 GB there and held 13 GB until the
analyzer ended.

:func:`bound_feature_encoder` runs the feature encoder in windows. Each of its
frames depends on 25 ms of audio only, so the emissions stay the same. Every
CPU machine uses it.

:class:`ChunkedEmissionModel` runs the whole model in windows, for PCs with
little memory. It wraps the model so long inputs are run in
windows with some context on each side, keeping only each window's centre
frames. wav2vec2's feature encoder has a 400-sample receptive field and a
320-sample stride, so with window starts on a 320-sample grid the stitched
frames sit on exactly the frame grid of a single pass and the total frame
count is identical (CTC alignment needs both).

The emission *values* are close to, not identical with, a single pass:
- the transformer attends over the whole input, so frames see 2 s of
  context past the kept centre instead of the whole song (its convolutional
  position embedding reaches ~1.3 s, inside that context);
- the "base" models (torchaudio WAV2VEC2_ASR_BASE_960H for English, the
  VoxPopuli base models) normalise the first conv layer with GroupNorm
  over the time axis, so each window uses its own statistics. The xlsr
  "large" models (Korean, Japanese, ...) use per-frame LayerNorm instead.
Both models were trained on utterances of up to ~30 s, so 20-30 s windows
are closer to their training conditions than a 4-minute pass, and they match
what the transcription path already feeds the aligner (Whisper's <=30 s
segments).
"""

from __future__ import annotations

from types import SimpleNamespace

FRAME_STRIDE = 320  # samples per wav2vec2 output frame at 16 kHz
RECEPTIVE_FIELD = 400
ENCODER_WINDOW_FRAMES = 500  # 10 s


def frame_seconds(n_samples: int, num_frames: int, sample_rate: int = 16000) -> float:
    """Seconds between consecutive emission frames of an ``n_samples`` input.

    wav2vec2's feature encoder gives ``(n - 400) // 320 + 1`` frames, frame i
    starting at sample ``320 * i``; the frames stop short of the input's end
    by 80 to 400 samples. Spreading them over the whole input instead (as
    whisperx does, ``duration / num_frames``) stretched every time in a line
    by up to 25 ms at its end. A model whose frame count does not fit that
    encoder keeps the input length over the frame count.
    """
    if num_frames <= 0:
        return 0.0
    if n_samples >= RECEPTIVE_FIELD and num_frames == (n_samples - RECEPTIVE_FIELD) // FRAME_STRIDE + 1:
        return FRAME_STRIDE / sample_rate
    return n_samples / num_frames / sample_rate


def _cat(pieces, dim: int):
    import torch

    return torch.cat(pieces, dim=dim)


def _song_wide_norm(encoder, waveform):
    """The first conv layer's GroupNorm (one group per channel, normalised over
    time) with its statistics fixed to those of the whole ``waveform``."""
    import torch

    conv, norm = encoder.conv_layers[0].conv, encoder.conv_layers[0].layer_norm
    kernel, stride = conv.kernel_size[0], conv.stride[0]
    window = ENCODER_WINDOW_FRAMES * FRAME_STRIDE
    count, total, squares = 0, 0.0, 0.0
    for start in range(0, waveform.shape[-1] - kernel + 1, window):
        out = conv(waveform[:, None, start:start + window + kernel - stride])[0]
        n, mean = out.shape[1], out.mean(dim=1).double()
        count += n
        total = total + n * mean
        squares = squares + n * (out.var(dim=1, correction=0).double() + mean ** 2)
    mean = total / count
    fixed = torch.nn.BatchNorm1d(norm.num_channels, eps=norm.eps).eval()
    fixed.running_mean = mean.to(waveform.dtype)
    fixed.running_var = (squares / count - mean ** 2).to(waveform.dtype)
    fixed.weight, fixed.bias = norm.weight, norm.bias
    return fixed


def _windowed_forward(encoder):
    import torch

    whole = encoder.forward
    first = encoder.conv_layers[0]

    # torchaudio passes the padded lengths too and returns (frames, lengths)
    # with the frames in dim 1; transformers has them in dim 2.
    def forward(waveform, *lengths):
        frames = (waveform.shape[-1] - RECEPTIVE_FIELD) // FRAME_STRIDE + 1
        if frames <= ENCODER_WINDOW_FRAMES or any(x is not None for x in lengths):
            return whole(waveform, *lengths)

        norm = getattr(first, "layer_norm", None)
        over_time = isinstance(norm, torch.nn.GroupNorm)
        if over_time:
            first.layer_norm = _song_wide_norm(encoder, waveform)
        try:
            pieces = []
            for start in range(0, frames, ENCODER_WINDOW_FRAMES):
                end = min(frames, start + ENCODER_WINDOW_FRAMES)
                last = (end - 1) * FRAME_STRIDE + RECEPTIVE_FIELD
                pieces.append(whole(waveform[:, start * FRAME_STRIDE:last], *lengths))
        finally:
            if over_time:
                first.layer_norm = norm
        if lengths:
            return _cat([features for features, _ in pieces], dim=1), None
        return _cat(pieces, dim=2)

    return forward


def bound_feature_encoder(model) -> None:
    """Make ``model`` (transformers or torchaudio wav2vec2) run its feature
    encoder over long audio in windows, with the frames of a single pass."""
    for module in model.modules():
        if hasattr(module, "conv_layers"):
            module.forward = _windowed_forward(module)


class ChunkedEmissionModel:
    """Callable stand-in for a whisperx align model (``torchaudio`` or
    ``huggingface`` type) that bounds the audio per forward pass."""

    def __init__(self, model, model_type: str, chunk_secs: float, context_secs: float = 2.0,
                 sample_rate: int = 16000):
        self.model = model
        self.model_type = model_type
        chunk = int(chunk_secs * sample_rate) // FRAME_STRIDE * FRAME_STRIDE
        context = int(context_secs * sample_rate) // FRAME_STRIDE * FRAME_STRIDE
        self.chunk_samples = max(chunk, FRAME_STRIDE * 50)
        self.context_samples = max(context, FRAME_STRIDE)

    def __getattr__(self, name):
        if name == "model":
            raise AttributeError(name)
        return getattr(self.model, name)

    def _forward(self, waveform, lengths=None):
        if self.model_type == "torchaudio":
            emissions, _ = self.model(waveform, lengths=lengths)
            return emissions
        return self.model(waveform).logits

    def _wrap(self, emissions):
        if self.model_type == "torchaudio":
            return emissions, None
        return SimpleNamespace(logits=emissions)

    def windows(self, n_samples: int) -> list[tuple[int, int, int, int]]:
        """``(win_start, win_end, core_start, core_end)`` sample ranges."""
        out = []
        core_start = 0
        while core_start < n_samples:
            core_end = min(n_samples, core_start + self.chunk_samples)
            # Fold a short tail into this window rather than running a tiny one.
            if n_samples - core_end < self.chunk_samples // 4:
                core_end = n_samples
            win_start = max(0, core_start - self.context_samples)
            win_end = n_samples if core_end == n_samples else min(n_samples, core_end + self.context_samples)
            out.append((win_start, win_end, core_start, core_end))
            core_start = core_end
        return out

    def __call__(self, waveform, lengths=None):
        n = waveform.shape[-1]
        if lengths is not None or n <= self.chunk_samples + self.context_samples:
            if self.model_type == "torchaudio":
                return self.model(waveform, lengths=lengths)
            return self.model(waveform)

        pieces = []
        for win_start, win_end, core_start, core_end in self.windows(n):
            emissions = self._forward(waveform[..., win_start:win_end])
            offset = win_start // FRAME_STRIDE
            first = core_start // FRAME_STRIDE - offset
            if core_end == n:
                pieces.append(emissions[:, first:])
            else:
                last = core_end // FRAME_STRIDE - offset
                pieces.append(emissions[:, first:last])
            del emissions
        return self._wrap(_cat(pieces, dim=1))


def maybe_chunk(model, model_type: str, chunk_secs: float | None):
    """Wrap ``model`` when a chunk length is configured; otherwise return it as is."""
    if not chunk_secs or model_type not in ("torchaudio", "huggingface"):
        return model
    return ChunkedEmissionModel(model, model_type, chunk_secs)
