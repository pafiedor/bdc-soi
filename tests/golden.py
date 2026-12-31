"""Compare two tables: exact on text and integers, to rounding on floats."""
from __future__ import annotations

import io

import numpy as np
import pandas as pd

RTOL = 1e-12


def _round_trip(df: pd.DataFrame) -> pd.DataFrame:
    """The table as it reads back from parquet, so that one just built compares with one read from disk."""
    buffer = io.BytesIO()
    df.to_parquet(buffer)
    return pd.read_parquet(buffer)


def frames_equal(a: pd.DataFrame, b: pd.DataFrame, rows: int = 10) -> bool:
    """Whether a and b have the same columns in the same order, dtypes, index and cells; prints what differs.

    Missing cells are equal to each other and to nothing else. Floats may differ by RTOL, relative.
    """
    a, b = _round_trip(a), _round_trip(b)
    if list(a.columns) != list(b.columns):
        print(f"columns differ:\n  {list(a.columns)}\n  {list(b.columns)}")
        return False
    if len(a) != len(b):
        print(f"row counts differ: {len(a)} and {len(b)}")
        return False
    if not a.dtypes.equals(b.dtypes):
        print(f"dtypes differ:\n{pd.DataFrame({'a': a.dtypes, 'b': b.dtypes})[a.dtypes != b.dtypes]}")
        return False
    if not a.index.equals(b.index):
        print("the index differs")
        return False
    same = True
    for c in a.columns:
        x, y = a[c], b[c]
        if pd.api.types.is_float_dtype(x):
            equal = np.isclose(x, y, rtol=RTOL, atol=0, equal_nan=True)
        else:
            equal = ((x == y) | (x.isna() & y.isna())).to_numpy()
        if not equal.all():
            print(f"{c}: {(~equal).sum()} cells differ, the first in rows")
            print(pd.DataFrame({"row": np.flatnonzero(~equal)[:rows], "a": x[~equal].to_numpy()[:rows],
                                "b": y[~equal].to_numpy()[:rows]}).to_string(index=False))
            same = False
    return same
