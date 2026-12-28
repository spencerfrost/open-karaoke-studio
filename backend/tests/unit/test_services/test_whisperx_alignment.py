"""What the app relies on WhisperX for, run against the installed version.

WhisperX before 3.8 never scored a line's first letter: the first word always
started at the line's own timestamp, however late the singing came, and the last
word ran on to the next line. Those versions also can't load their transcription
model with the current torchaudio. An unpinned `whisperx` can resolve to them.
"""

import importlib

import numpy as np
import pytest
import torch

whisperx = pytest.importorskip("whisperx")

LETTERS = {"<pad>": 0, "|": 1, "l": 2, "a": 3}
FRAMES_PER_SECOND = 50


class FakeModel:
    """Hears each letter of `sung` at the given frames, and nothing in between."""

    def __init__(self, sung, frames):
        self.sung = sung
        self.frames = frames

    def __call__(self, _audio, lengths=None):
        logits = torch.zeros(1, self.frames, len(LETTERS))
        logits[0, :, LETTERS["<pad>"]] = 10.0
        for frame, letter in self.sung:
            logits[0, frame, LETTERS["<pad>"]] = 0.0
            logits[0, frame, LETTERS[letter]] = 10.0
        return logits, None


@pytest.fixture(autouse=True)
def one_sentence(monkeypatch):
    """Skip downloading NLTK's sentence splitter; every line here is one sentence."""

    class Splitter:
        def span_tokenize(self, text):
            return [(0, len(text))]

    alignment = importlib.import_module("whisperx.alignment")
    monkeypatch.setattr(alignment, "nltk_load", lambda _path: Splitter())


def test_a_line_starts_when_it_is_sung_not_at_its_timestamp():
    # "la la" on a line stamped 10.0 s with 4 s to the next one, sung from 11.0 s.
    sung = [(50, "l"), (55, "a"), (70, "|"), (75, "l"), (80, "a")]
    model = FakeModel(sung, frames=4 * FRAMES_PER_SECOND)
    audio = np.zeros(20 * 16000, dtype=np.float32)

    result = whisperx.align(
        [{"text": "la la", "start": 10.0, "end": 14.0}],
        model,
        {"dictionary": LETTERS, "language": "en", "type": "torchaudio"},
        audio,
        "cpu",
    )

    first, last = result["word_segments"]
    assert first["start"] == pytest.approx(11.0, abs=0.05)
    assert last["start"] == pytest.approx(11.5, abs=0.05)
    assert last["end"] < 12.5


def test_the_transcription_model_code_loads():
    """whisperx.load_model imports this; it's where a broken install shows."""
    importlib.import_module("whisperx.asr")
