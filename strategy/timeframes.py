# strategy/timeframes.py

VALID_TIMEFRAMES = {
    "M1", "M5", "M15", "M30",
    "H1", "H4",
    "D1", "W1", "MN1",
}


def assert_valid(timeframe: str) -> str:
    if timeframe not in VALID_TIMEFRAMES:
        raise ValueError(
            f"Unknown timeframe {timeframe!r}. "
            f"Valid: {sorted(VALID_TIMEFRAMES)}"
        )
    return timeframe