import numpy as np
import pandas as pd

from analysis import signals as sg
from wpilog_writer import SyntheticLog, times


def _series(ts_s, values):
    return pd.Series(np.asarray(values, dtype=float), index=(np.asarray(ts_s) * 1e6).astype(np.int64))


def test_time_rolling_is_independent_of_sample_rate():
    # A 0.5 s pulse of 100 A inside a 10 s record, sampled at 4 Hz and 250 Hz.
    for hz in (4.0, 250.0):
        t = np.arange(0, 10, 1.0 / hz)
        s = _series(t, np.where((t >= 5.0) & (t < 5.5), 100.0, 0.0))
        assert sg.smoothed_max(s, 0.2) == 100.0, hz
    # The old 50-sample window would have reported 100*2/50 = 4 A at 4 Hz.


def test_active_intervals_and_edges():
    s = _series([0, 1, 2, 3, 4, 5, 6], [0, 1, 1, 0, 0, 1, 0])
    assert sg.active_intervals(s) == [(1_000_000, 3_000_000), (5_000_000, 6_000_000)]
    assert sg.rising_edges(s) == [1_000_000, 5_000_000]
    assert sg.total_seconds(sg.active_intervals(s)) == 3.0


def test_flag_set_from_first_sample_and_until_last():
    s = _series([0, 1, 2], [1, 1, 1])
    assert sg.active_intervals(s) == [(0, 2_000_000)]
    assert sg.rising_edges(s, include_initial=False) == []


def test_below_intervals_and_clip():
    s = _series([0, 1, 2, 3, 4], [12, 7.5, 7.5, 12, 12])
    low = sg.below_intervals(s, 8.0)
    assert low == [(1_000_000, 3_000_000)]
    assert sg.clip_intervals(low, [(2_000_000, 10_000_000)]) == [(2_000_000, 3_000_000)]
    assert sg.clip_intervals(low, None) == low


def test_enable_windows_numeric_and_string():
    ts = times(0, 10, 4)
    en = ((ts >= 2e6) & (ts < 8e6))
    numeric = SyntheticLog().add("Phoenix6/TalonFX-1/RobotEnable", ts, en.astype(int), "int64").dataframe()
    text = SyntheticLog().add(
        "Phoenix6/TalonFX-1/RobotEnable", ts, np.where(en, "Enabled", "Disabled"), "string"
    ).dataframe()
    for df in (numeric, text):
        assert sg.enabled_windows(df) == [(2_000_000, 8_000_000)]


def test_enable_windows_unknown_when_signal_absent():
    df = SyntheticLog().add("Phoenix6/TalonFX-1/Position", [0, 10], [0.0, 1.0]).dataframe()
    assert sg.enabled_windows(df) is None
    assert sg.in_windows(5, None) is True


def test_resample_marks_long_gaps_nan():
    s = _series([0.0, 0.1, 0.2, 2.0, 2.1], [1, 1, 1, 1, 1])
    grid = sg.make_grid(0, 2_100_000, 0.1)
    out = sg.resample(s, grid, max_gap_s=0.5)
    assert np.isnan(out[10])          # t=1.0 s sits inside the 1.8 s gap
    assert out[1] == 1.0 and out[-1] == 1.0
