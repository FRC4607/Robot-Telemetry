import numpy as np
import pandas as pd

from metric_cache import (
    device_present, get_array_cached, get_keys_cached, get_numeric_cached, get_raw_cached,
)
from wpilog_writer import SyntheticLog


def _frame(rows):
    ts, keys, vals = zip(*rows)
    return pd.DataFrame({"Key": list(keys), "Value": list(vals)}, index=pd.Index(ts, name="Timestamp"))


def test_numeric_keeps_each_value_on_its_own_timestamp():
    # Review issue 12: a non-numeric sample used to shift every later value
    # onto an earlier timestamp.
    df = _frame([(10, "a", 1.0), (20, "a", "oops"), (30, "a", 3.0), (40, "a", 4.0)])
    s = get_numeric_cached(df, "a")
    assert s.index.tolist() == [10, 30, 40]
    assert s.tolist() == [1.0, 3.0, 4.0]


def test_duplicate_timestamps_are_collapsed_and_series_combine():
    # Review issue 6: duplicate timestamps made DataFrame({...}) raise
    # "cannot reindex on an axis with duplicate labels".
    df = _frame([(10, "cur", 1.0), (10, "cur", 2.0), (20, "cur", 3.0),
                 (10, "volt", 6.0), (20, "volt", 6.0), (20, "volt", 7.0)])
    cur, volt = get_numeric_cached(df, "cur"), get_numeric_cached(df, "volt")
    assert cur.index.is_unique and volt.index.is_unique
    assert cur.tolist() == [2.0, 3.0]          # last sample of a repeated timestamp wins
    combined = pd.DataFrame({"cur": cur, "volt": volt})
    assert len(combined) == 2


def test_out_of_order_records_are_sorted():
    df = _frame([(30, "a", 3.0), (10, "a", 1.0), (20, "a", 2.0)])
    assert get_numeric_cached(df, "a").index.tolist() == [10, 20, 30]


def test_booleans_become_zero_one_and_missing_key_is_empty():
    df = _frame([(10, "f", True), (20, "f", False)])
    assert get_numeric_cached(df, "f").tolist() == [1.0, 0.0]
    assert get_numeric_cached(df, "nope").empty
    assert get_raw_cached(df, "nope").empty


def test_matches_naive_filter_on_a_parsed_log(healthy):
    df = healthy.dataframe()
    key = "Phoenix6/TalonFX-23/StatorCurrent"
    naive = pd.to_numeric(df[df["Key"] == key]["Value"])
    cached = get_numeric_cached(df, key)
    assert np.array_equal(naive.index.to_numpy(), cached.index.to_numpy())
    assert np.allclose(naive.to_numpy(), cached.to_numpy())
    assert key in get_keys_cached(df)


def test_device_present_picks_first_candidate_in_log():
    log = SyntheticLog().add("Phoenix6/TalonFXS-8/Position", [0, 10], [0.0, 1.0])
    df = log.dataframe()
    assert device_present(df, ("Phoenix6/TalonFXS-8/", "Phoenix6/TalonFX-8/")) == "Phoenix6/TalonFXS-8/"
    assert device_present(df, ("Phoenix6/TalonFX-9/",)) is None


def test_arrays_round_trip():
    log = SyntheticLog().add("DriveState/Pose", [0, 10], [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]], "double[]")
    arrays = get_array_cached(log.dataframe(), "DriveState/Pose")
    assert len(arrays) == 2 and arrays[1][0] == 1.0
