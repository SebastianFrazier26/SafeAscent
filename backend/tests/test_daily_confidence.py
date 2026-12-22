"""One confidence word on daily scores (owner ruling 2026-12-22): the lowest of the data evidence, the weather
evidence and the days ahead; the weather word uses the version's own tuned width cut-points."""

import pytest

from app.ml.daily import combined_confidence, weather_confidence


def test_weather_word_uses_its_own_calibrated_cut_points():
    assert weather_confidence(1.0, 1.0, (1.5, 3.0)) == "high"  # nothing uncertain on the weather side
    assert weather_confidence(1.2, 1.9, (1.5, 3.0)) == "medium"  # ratio 1.58
    assert weather_confidence(1.0, 3.0, (1.5, 2.0)) == "low"
    assert weather_confidence(1.2, 1.3, (None, 3.0)) == "medium"  # a disabled level is skipped
    with pytest.raises(ValueError):
        weather_confidence(0.9, 1.2, (1.5, 3.0))


def test_uncalibrated_weather_word_is_none_never_borrowed():
    # Review of #71: no calibrated weather cut-points means no word, so it stays out of the combined word.
    assert weather_confidence(1.2, 1.9, None) is None
    assert weather_confidence(1.2, 1.9, (None, None)) is None
    assert combined_confidence("high", weather_confidence(1.0, 3.0, None), "high") == "high"


@pytest.mark.parametrize("words,expected", [
    (("high", "high", "high"), "high"),
    (("high", "medium", "high"), "medium"),
    (("high", None, "low"), "low"),
    (("medium", None, None), "medium"),
    (("low", "high", "high"), "low"),
])
def test_the_word_is_the_lowest_component(words, expected):
    assert combined_confidence(*words) == expected


def test_combine_refuses_nothing_or_unknown_words():
    with pytest.raises(ValueError):
        combined_confidence(None, None)
    with pytest.raises(ValueError):
        combined_confidence("high", "insufficient")
