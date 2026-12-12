"""The documented H4 swing lookback must track strategy.config.

target.py's docstring said "configured as 3" while H4_SWING_LOOKBACK was 8.
The number lives in config; prose that quotes it is checked here.
"""
from __future__ import annotations

from pathlib import Path

from strategy.config import H4_SWING_LOOKBACK
from strategy.target import find_target_liquidity

ROOT = Path(__file__).resolve().parent.parent


def test_target_docstring_quotes_the_configured_lookback():
    doc = find_target_liquidity.__doc__ or ""
    assert f"configured as {H4_SWING_LOOKBACK}" in doc


def test_readme_quotes_the_configured_lookback():
    text = (ROOT / "README.md").read_text(encoding="utf-8-sig")
    assert f"`H4_SWING_LOOKBACK = {H4_SWING_LOOKBACK}`" in text
