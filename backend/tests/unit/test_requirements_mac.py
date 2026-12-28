"""requirements-mac.txt replaces a few of the Linux packages; the rest must stay in step."""

import re
from pathlib import Path

BACKEND = Path(__file__).parents[2]


def _separator_version(file_name):
    text = (BACKEND / file_name).read_text(encoding="utf-8")
    return re.search(r"^audio-separator(?:\[\w+\])?==(\S+)$", text, re.M).group(1)


def test_the_mac_separates_with_the_same_version():
    # An override wins over requirements-ml.txt, so a bump there alone wouldn't reach a Mac.
    version = _separator_version("requirements-ml.txt")
    assert _separator_version("requirements-mac.txt") == version
    assert _separator_version("requirements.lock") == version
