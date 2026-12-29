# Groups

## Garbage Hierarchy

When making your own metrics for this app, it is useful to know how it internally organizes the data and the tests ran against it. The program operates on three levels, organized from largest to smallest.

### 1. Logs

The base level is the logs that come directly from your robot and converted into a python-friendly [pandas](https://pandas.pydata.org/) dataframe, which is a table like format. This table consists of an index column, along with two other columns. Each row in the table is one log entry. The first index column is the microsecond timestamp included in the log. The second and third columns are the log key and its value, respectivly.

### 2. Groups

Once the log file has been processed, the program will scan a chosen directory (`./groups/` by default) for `.py` files. Each .py file in this directoty is known as a group. A group is similar to the subsystems on your robot in that they act as containers for the "hardware" (metrics) underneath. In fact, having one group for each of the subsystems on your robot is a great way to organize the groups that you make.

Every group must have a function named `defineMetrics()` that takes no arguments and returns an object of type `Dict[str, Callable[[pd.DataFrame], Tuple[int, str]]]`. This dictionary services as a mapping between the names of the metrics in this group and the functions that compute them.

### 3. Metrics

A metric is an individual test that is ran against your log file. All metrics are functions that take a `pd.DataFrame` as its only input and returns a tuple with type `Tuple[int, str]`. The `int` part of the tuple is the severity level of this metric to be displayed on the dashboard:

- `2` Red. Action is needed.
- `1` Yellow. Action should be taken.
- `0` Green. No action is needed.
- `-1` Not evaluated. The signal the metric needs is not in this log (for example a Pro-only signal in an unlicensed log). Shown as "Not evaluated" and counted on its own dashboard tile.
- `-2` Error. Set by `run.py` when a metric function raises; a group never returns it. The other metrics in the group are still stored.

The second part of a tuple is a string that reprenents the value of this metric. This can be whatever you want it to be: a number with a unit, additional help information, or anything that can be put into a string.

#### Numeric values

Results are also stored as a number (`metrics.value_num`, `metrics.unit`) so they can be compared from match to match. If the string starts with the number, such as `"42.3 A"` or `"avg 1.20 deg, peak 3.4 deg"`, it is picked up automatically. To state it explicitly, return `(severity, text, value, unit)`.

#### Missing data

A device listed in `EXPECTED_DEVICES` (`config/device_map.py`) that has no data at all in a log is a fault, not a neutral result. Use the helper instead of returning `-1` by hand:

```python
from analysis.common import missing

data = get_numeric_cached(df, key)
if data.empty:
    return missing(df, key)   # 2 "no data: FR Drive (TalonFX-0) absent from log", or -1 "signal not in log: ..."
```

#### Windows

Smooth over seconds, not samples. Signals arrive at anything from 4 Hz to 250 Hz, so a 50-sample window is 0.2 s on one signal and 12.5 s on another.

```python
from analysis.signals import smoothed_max
from analysis.common import current_window_s

max_val = smoothed_max(data, current_window_s())
```

### 4. Events

A group can also report events: things that happened at a time, on a device. Define `defineEvents()` returning a function that takes the DataFrame and returns a list of `analysis.detectors.Event`. `run.py` stores them in the `events` table and the Match Stoplight dashboard lists them. See `groups/faults.py` and `analysis/detectors.py`.

## Creating Your Own Groups/Metrics

A good idea would be to copy one of the existing groups in this repo's `groups` folder and modify it to suit your needs. Take note of the following:

- The `defineMetrics()` function at the top of the file.
- How to filter out one key from the whole table by using `robotTelemetry[robotTelemetry["Key"] == "name_of_key"]`
- That using `["Value"]` on the dataframe from above is needed to get just the values.
- How metrics check to make sure that keys exist by checking `.empty` and returning `missing(df, key)` if it's true.
- `get_numeric_cached(df, key)` from `metric_cache.py` returns one key as a float series indexed by timestamp, sorted and without duplicate timestamps. Prefer it to filtering the DataFrame yourself.
- How conversion functions are often needed to turn the `object` type data into a different type.
- How to create new columns by accessing the dataframe like a dictionary.
- The extensive use of [pandas](https://pandas.pydata.org/), [numpy](https://numpy.org/), and [scipy](https://scipy.org/) to make calculations.
