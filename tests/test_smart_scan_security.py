"""Regression tests for HTML injection in Smart Scan report emails."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from security_utils import escape_html


def test_escape_html_encodes_tags_and_quotes():
    assert escape_html('<img src=x onerror="alert(1)">') == (
        '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;'
    )


def test_escape_html_encodes_ampersands_and_apostrophes():
    assert escape_html("A & B's report") == "A &amp; B&#x27;s report"


def test_escape_html_converts_non_string_values():
    assert escape_html(42) == "42"
