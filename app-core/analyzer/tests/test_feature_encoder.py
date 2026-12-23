"""The aligner's convolutional stage in windows (chunked_emissions.bound_feature_encoder).

Needs the real torch, so it is skipped where only the stubs are available.
"""

import unittest

try:
    import torch
    from torch import nn
except ImportError:
    torch = None

if torch is not None:
    import chunked_emissions as ce

    KERNELS, STRIDES = (10, 3, 3, 3, 3, 2, 2), (5, 2, 2, 2, 2, 2, 2)

    class Layer(nn.Module):
        def __init__(self, index, norm):
            super().__init__()
            self.conv = nn.Conv1d(1 if index == 0 else 8, 8, KERNELS[index], STRIDES[index])
            if norm == "layer":
                self.layer_norm = nn.LayerNorm(8)
            elif index == 0:
                self.layer_norm = nn.GroupNorm(8, 8)

        def forward(self, x):
            x = self.conv(x)
            norm = getattr(self, "layer_norm", None)
            if isinstance(norm, nn.LayerNorm):
                x = norm(x.transpose(1, 2)).transpose(1, 2)
            elif norm is not None:
                x = norm(x)
            return nn.functional.gelu(x)

    class Encoder(nn.Module):
        """transformers' layout: (batch, features, frames)."""

        def __init__(self, norm):
            super().__init__()
            self.conv_layers = nn.ModuleList(Layer(i, norm) for i in range(len(KERNELS)))
            self.longest = 0

        def forward(self, waveform):
            self.longest = max(self.longest, waveform.shape[-1])
            x = waveform[:, None]
            for layer in self.conv_layers:
                x = layer(x)
            return x

    class TorchaudioEncoder(Encoder):
        """torchaudio's: (batch, frames, features) and the lengths."""

        def forward(self, waveform, lengths):
            return super().forward(waveform).transpose(1, 2), lengths


@unittest.skipIf(torch is None, "needs torch")
class FeatureEncoderTest(unittest.TestCase):
    def setUp(self):
        torch.manual_seed(3)
        # 65.3 s that get louder, so statistics of one part do not fit another.
        samples = int(65.3 * 16000) + 137
        self.audio = torch.randn(1, samples) * torch.linspace(0.01, 1.0, samples)

    def _bounded(self, encoder, *args):
        with torch.inference_mode():
            whole = encoder(self.audio, *args)
            encoder.longest = 0
            ce.bound_feature_encoder(nn.Sequential(encoder))
            return whole, encoder(self.audio, *args)

    def test_windows_give_the_frames_of_one_pass(self):
        for norm in ("layer", "group"):
            with self.subTest(norm=norm):
                encoder = Encoder(norm)
                whole, bounded = self._bounded(encoder)
                self.assertEqual(bounded.shape, whole.shape)
                self.assertLess(float((bounded - whole).abs().max()), 1e-4)
                self.assertLessEqual(encoder.longest, 11 * 16000)

    def test_torchaudio_layout(self):
        encoder = TorchaudioEncoder("group")
        (whole, _), (bounded, lengths) = self._bounded(encoder, None)
        self.assertIsNone(lengths)
        self.assertEqual(bounded.shape, whole.shape)
        self.assertLess(float((bounded - whole).abs().max()), 1e-4)
        self.assertLessEqual(encoder.longest, 11 * 16000)

    def test_padded_input_keeps_its_lengths(self):
        lengths = torch.tensor([self.audio.shape[-1]])
        (whole, _), (bounded, kept) = self._bounded(TorchaudioEncoder("group"), lengths)
        self.assertIs(kept, lengths)
        self.assertTrue(torch.equal(bounded, whole))

    def test_the_layers_are_left_as_they_were(self):
        encoder = Encoder("group")
        norm = encoder.conv_layers[0].layer_norm
        self._bounded(encoder)
        self.assertIs(encoder.conv_layers[0].layer_norm, norm)


if __name__ == "__main__":
    unittest.main()
