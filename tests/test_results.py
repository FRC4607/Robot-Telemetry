import pytest

from analysis.results import MetricResult, normalise, parse_value


@pytest.mark.parametrize("text,expected", [
    ("42.3 A", (42.3, "A")),
    ("12.60 V", (12.6, "V")),
    ("avg 1.20 deg, peak 3.4 deg", (1.2, "deg")),
    ("r=0.953 (opposed)", (0.953, None)),
    ("250 Hz avg, p99 4.0 ms, 0 stall(s), worst 5.0 ms", (250.0, "Hz")),
    ("20.0 m (1 pose reset(s) excluded)", (20.0, "m")),
    ("0.00 s below 8.0 V (enabled)", (0.0, "s")),
    ("26.0 s enabled in 1 period(s)", (26.0, "s")),
    ("0.17 gaps/min", (0.17, "gaps/min")),
    ("0 brownouts", (0.0, None)),
    ("-0.02 to 1.50 rot", (-0.02, None)),
    ("none", (None, None)),
    ("all 31 expected devices present", (None, None)),
    ("FL Drive BridgeBrownout x2 (first t=41.2s)", (None, None)),
])
def test_parse_value(text, expected):
    assert parse_value(text) == expected


def test_normalise_forms():
    assert normalise((0, "42.3 A")) == MetricResult(0, "42.3 A", 42.3, "A")
    assert normalise((1, "p99 14 ms", 14.0, "ms")) == MetricResult(1, "p99 14 ms", 14.0, "ms")
    assert normalise((2, "bad", float("nan"))).value is None
    # not-evaluated and error rows never carry a number
    assert normalise((-1, "5 samples only")).value is None
    assert len(normalise((0, "x" * 5000)).text) == 1000
    with pytest.raises(TypeError):
        normalise("oops")
