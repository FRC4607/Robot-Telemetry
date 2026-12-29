import math

import numpy as np
import pytest

from analysis import trend


def test_robust_z_ignores_one_outlier_in_history():
    history = [10.0, 10.2, 9.8, 10.1, 9.9, 30.0, 10.0]
    assert abs(trend.robust_z(history, 10.1)) < 1
    assert trend.robust_z(history, 12.0) > 5


def test_robust_z_with_flat_history_is_finite():
    assert trend.robust_z([5.0] * 8, 5.0) == 0.0
    assert math.isfinite(trend.robust_z([5.0] * 8, 5.2))
    assert trend.robust_z([0.0] * 8, 1.0) == math.inf


def test_theil_sen_and_mann_kendall_on_a_clean_ramp():
    y = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
    assert trend.theil_sen_slope(y) == pytest.approx(1.0)
    z, p = trend.mann_kendall(y)
    assert z > 3 and p < 0.01
    z, p = trend.mann_kendall([3.0, 1.0, 2.0, 3.0, 1.0, 2.0, 3.0, 1.0])
    assert p > 0.3


def test_thin_history_is_learning_not_ok():
    r = trend.evaluate([10.0, 10.1, 9.9])
    assert r.state == "learning" and r.z is None


def test_stable_metric_is_ok():
    rng = np.random.default_rng(1)
    values = list(20.0 + rng.normal(0, 0.3, 14))
    assert trend.evaluate(values).state == "ok"


def test_step_change_is_critical_on_the_first_session():
    rng = np.random.default_rng(2)
    values = list(20.0 + rng.normal(0, 0.3, 12)) + [26.0]
    r = trend.evaluate(values)
    assert r.state == "critical" and r.z > 5


def test_moderate_shift_needs_two_sessions_in_a_row():
    base = [20.0, 20.3, 19.8, 20.1, 19.9, 20.2, 20.0, 19.7, 20.4, 20.1]
    scale = trend.MAD_TO_SIGMA * float(np.median(np.abs(np.array(base) - np.median(base))))
    shifted = float(np.median(base)) + 4.0 * scale
    assert trend.evaluate(base + [shifted]).state == "ok"                  # once: not yet
    assert trend.evaluate(base + [shifted, shifted]).state == "warning"    # twice: warning


def test_slow_drift_is_flagged_before_any_single_session_stands_out():
    values = [20.0 + 0.15 * i + (0.05 if i % 2 else -0.05) for i in range(12)]
    r = trend.evaluate(values)
    assert r.state == "warning" and "drifting" in r.reason and r.slope == pytest.approx(0.15, abs=0.05)


def test_non_finite_values_are_ignored():
    r = trend.evaluate([1.0, float("nan"), None, 1.0, 1.0])
    assert r.n == 3
