"""
Shared per-log caches for metric group DataFrame lookups.

Group modules repeatedly ask for the samples of one Key.  Filtering the whole
frame per lookup (df[df["Key"] == key]) is the dominant cost on large logs, so
this module builds one Key -> row-positions index per DataFrame and memoizes
every derived series.  All series returned here are sorted by timestamp and
have a unique index, so they can be combined column-wise without the
"cannot reindex on an axis with duplicate labels" failure.
"""

from __future__ import annotations

import re
import threading
import weakref
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence

import numpy as np
import pandas as pd


_CACHE_LOCK = threading.Lock()
_DF_CACHES: Dict[int, Dict[str, Any]] = {}
_DF_FINALIZERS: Dict[int, weakref.finalize] = {}

_DEVICE_PREFIX_RE = re.compile(r"^(Phoenix6/[^/]+/)")


def _drop_cache(df_id: int):
    with _CACHE_LOCK:
        _DF_CACHES.pop(df_id, None)
        _DF_FINALIZERS.pop(df_id, None)


def _get_cache(df: pd.DataFrame) -> Dict[str, Any]:
    # Do not mutate df.attrs here; pandas deep-copies attrs during many
    # frame operations and concurrent mutation can raise runtime errors.
    df_id = id(df)
    with _CACHE_LOCK:
        cache = _DF_CACHES.get(df_id)
        if cache is None:
            cache = {
                "numeric": {}, "arrays": {}, "raw": {}, "derived": {},
                "index": None, "build_lock": threading.Lock(),
                "derived_lock": threading.RLock(),
            }
            _DF_CACHES[df_id] = cache
            _DF_FINALIZERS[df_id] = weakref.finalize(df, _drop_cache, df_id)
        return cache


def _key_index(df: pd.DataFrame, cache: Dict[str, Any]) -> Dict[str, np.ndarray]:
    """Key -> integer row positions, built once per DataFrame."""
    index = cache["index"]
    if index is not None:
        return index
    with cache["build_lock"]:
        if cache["index"] is None:
            if df.empty:
                built: Dict[str, np.ndarray] = {}
            else:
                built = {
                    k: np.asarray(v)
                    for k, v in df.groupby("Key", sort=False).indices.items()
                }
            cache["timestamps"] = df.index.to_numpy()
            cache["values"] = df["Value"].to_numpy()
            cache["keys"] = frozenset(built)
            cache["device_prefixes"] = frozenset(
                m.group(1) for m in (_DEVICE_PREFIX_RE.match(str(k)) for k in built) if m
            )
            cache["index"] = built
        return cache["index"]


def _clean_index(series: pd.Series) -> pd.Series:
    """Sort by timestamp and keep the last sample of any repeated timestamp."""
    if not series.index.is_monotonic_increasing:
        series = series.sort_index(kind="stable")
    if series.index.has_duplicates:
        series = series[~series.index.duplicated(keep="last")]
    return series


def get_keys_cached(df: pd.DataFrame) -> FrozenSet[str]:
    """All distinct Key values in the log."""
    cache = _get_cache(df)
    _key_index(df, cache)
    return cache["keys"]


def device_present(df: pd.DataFrame, prefixes: Sequence[str]) -> Optional[str]:
    """Return the first "Phoenix6/<Type>-<id>/" prefix that has any key, else None."""
    cache = _get_cache(df)
    _key_index(df, cache)
    present = cache["device_prefixes"]
    for prefix in prefixes:
        if prefix in present:
            return prefix
    return None


def get_raw_cached(df: pd.DataFrame, key: str) -> pd.Series:
    """Return the untouched values for a Key (strings, bools, numbers, NaN)."""
    cache = _get_cache(df)
    with _CACHE_LOCK:
        found = cache["raw"].get(key)
    if found is not None:
        return found

    positions = _key_index(df, cache).get(key)
    if positions is None or len(positions) == 0:
        series = pd.Series(dtype=object)
    else:
        series = pd.Series(
            cache["values"][positions],
            index=pd.Index(cache["timestamps"][positions], name="Timestamp"),
            dtype=object,
        )
        series = _clean_index(series)

    with _CACHE_LOCK:
        cache["raw"].setdefault(key, series)
        return cache["raw"][key]


def get_numeric_cached(df: pd.DataFrame, key: str) -> pd.Series:
    """Return the numeric samples for a Key as float64, cached per DataFrame+key.

    Non-numeric and NaN samples are dropped.  Each remaining value keeps its
    own timestamp.  Booleans become 0.0 / 1.0.
    """
    cache = _get_cache(df)

    with _CACHE_LOCK:
        found = cache["numeric"].get(key)
    if found is not None:
        return found

    raw = get_raw_cached(df, key)
    if raw.empty:
        series = pd.Series(dtype=float)
    else:
        numeric = pd.to_numeric(raw, errors="coerce")
        mask = numeric.notna().to_numpy()
        series = pd.Series(
            numeric.to_numpy()[mask].astype(float),
            index=raw.index[mask],
        )

    with _CACHE_LOCK:
        cache["numeric"].setdefault(key, series)
        return cache["numeric"][key]


def get_first_numeric(df: pd.DataFrame, keys: Sequence[str]) -> pd.Series:
    """Numeric series for the first of several candidate keys that has data."""
    for key in keys:
        series = get_numeric_cached(df, key)
        if not series.empty:
            return series
    return pd.Series(dtype=float)


def get_array_cached(df: pd.DataFrame, key: str) -> List[np.ndarray]:
    """Return ndarray values for a Key, cached per DataFrame+key."""
    cache = _get_cache(df)

    with _CACHE_LOCK:
        found = cache["arrays"].get(key)
    if found is not None:
        return found

    raw = get_raw_cached(df, key)
    arrays: List[np.ndarray] = [v for v in raw.to_numpy() if isinstance(v, np.ndarray)]

    with _CACHE_LOCK:
        cache["arrays"].setdefault(key, arrays)
        return cache["arrays"][key]


def get_array_series_cached(df: pd.DataFrame, key: str) -> pd.Series:
    """Array-valued samples for a Key with their timestamps kept."""
    raw = get_raw_cached(df, key)
    if raw.empty:
        return raw
    mask = np.fromiter((isinstance(v, np.ndarray) for v in raw.to_numpy()), dtype=bool, count=len(raw))
    return raw[mask]


def get_derived_cached(df: pd.DataFrame, name: str, builder: Callable[[pd.DataFrame], Any]) -> Any:
    """Memoize an arbitrary per-log computation (detector output, resampled bus voltage ...).

    The builder runs once per DataFrame; several metrics that summarise the
    same detector share one pass over the data.
    """
    cache = _get_cache(df)
    with cache["derived_lock"]:
        if name not in cache["derived"]:
            cache["derived"][name] = builder(df)
        return cache["derived"][name]
