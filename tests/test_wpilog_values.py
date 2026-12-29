import math
import struct

from wpilog.datalog import DataLogRecord
from wpilog.dlutil import numeric_value


def test_numeric_value_types():
    rec = lambda payload: DataLogRecord(1, 0, payload)
    assert numeric_value("double", rec(struct.pack("<d", 1.5))) == 1.5
    assert numeric_value("int64", rec(struct.pack("<q", -3))) == -3.0
    assert numeric_value("float", rec(struct.pack("<f", 0.5))) == 0.5
    assert numeric_value("boolean", rec(b"\x01")) == 1.0
    assert numeric_value("boolean", rec(b"\x00")) == 0.0
    assert numeric_value("double", rec(struct.pack("<d", math.nan))) is None
    assert numeric_value("double", rec(struct.pack("<d", math.inf))) is None
    assert numeric_value("double", rec(b"\x00")) is None          # truncated payload
    assert numeric_value("string", rec(b"abc")) is None
