"""Phone audio to and from a model's audio: G.711 mu-law at 8 kHz, and 16-bit PCM.

Phone carriers stream mu-law; some speech models take 16 kHz PCM and answer in 24 kHz.
Standard library only (Python dropped ``audioop`` in 3.13). One call needs a few thousand
samples a second each way, which plain Python handles with room to spare.
"""

from __future__ import annotations

import math
from array import array
from operator import mul
from sys import byteorder

_BIAS, _CLIP = 0x84, 32635


def _decode(byte: int) -> int:
    byte = ~byte & 0xFF
    magnitude = (((byte & 0x0F) << 3) + _BIAS << (byte >> 4 & 7)) - _BIAS
    return -magnitude if byte & 0x80 else magnitude


_LINEAR = tuple(_decode(b) for b in range(256))


def encode_sample(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0
    magnitude = min(abs(sample), _CLIP) + _BIAS
    exponent = magnitude.bit_length() - 8
    return ~(sign | exponent << 4 | magnitude >> (exponent + 3) & 0x0F) & 0xFF


def _little_endian(samples: array) -> array:
    if byteorder == "big":
        samples.byteswap()
    return samples


class PhoneToModel:
    """8 kHz mu-law in, 16 kHz little-endian PCM16 out. Keeps the last sample across chunks."""

    def __init__(self) -> None:
        self._last = 0

    def convert(self, ulaw: bytes) -> bytes:
        out, last = array("h"), self._last
        for byte in ulaw:
            sample = _LINEAR[byte]
            out.append((last + sample) // 2)
            out.append(sample)
            last = sample
        self._last = last
        return _little_endian(out).tobytes()


def _low_pass(taps: int, cutoff: float) -> tuple[float, ...]:
    """A Hann-windowed sinc, unity gain. ``cutoff`` is a fraction of the sample rate."""
    middle = (taps - 1) / 2
    raw = [(2 * cutoff if n == middle else math.sin(2 * math.pi * cutoff * (n - middle))
            / (math.pi * (n - middle))) * (0.5 - 0.5 * math.cos(2 * math.pi * (n + 1) / (taps + 1)))
           for n in range(taps)]
    total = sum(raw)
    return tuple(value / total for value in raw)


class ModelToPhone:
    """24 kHz little-endian PCM16 in, 8 kHz mu-law out. Filtered first: dropping two samples
    in three alone would fold everything above 4 kHz back into the voice as hiss."""

    _TAPS = _low_pass(31, 3600 / 24000)

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Forget the tail of the last utterance, so it does not leak into the next."""
        self._history = [0] * (len(self._TAPS) - 1)
        self._odd = b""

    def convert(self, pcm: bytes) -> bytes:
        pcm = self._odd + pcm
        whole = len(pcm) - len(pcm) % 2
        self._odd = pcm[whole:]
        samples = array("h")
        samples.frombytes(pcm[:whole])
        window = self._history + list(_little_endian(samples))
        size, out, at = len(self._TAPS), bytearray(), 0
        while at + size <= len(window):
            out.append(encode_sample(round(sum(map(mul, self._TAPS, window[at:at + size])))))
            at += 3
        self._history = window[at:]
        return bytes(out)
