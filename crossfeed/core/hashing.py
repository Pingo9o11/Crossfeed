"""Content hashing for datasets.

Every result names the hash of the data it was computed from, so a rerun can
prove it used the same inputs. The Logbook (milestone 4) builds on this.

Design choice
-------------
The hash is SHA-256 over the column names, dtypes and per-row content hashes
(``pandas.util.hash_pandas_object``). It changes if any value, column or dtype
changes, and it ignores the index, which is only a row position.

Trade-off: pandas' row hashing is stable within a pandas version but is not a
formal cross-version guarantee. When datasets are stored as Parquet
(milestone 2), hashing the stored file bytes is the stronger option.
"""

from __future__ import annotations

import hashlib
import json

import pandas as pd


def frame_hash(df: pd.DataFrame) -> str:
    """Return a hex SHA-256 digest of a DataFrame's columns, dtypes and values."""
    digest = hashlib.sha256()
    digest.update(json.dumps([(str(c), str(df[c].dtype)) for c in df.columns]).encode())
    digest.update(pd.util.hash_pandas_object(df, index=False).to_numpy().tobytes())
    return digest.hexdigest()


def combine_hashes(*parts: str) -> str:
    """Hash an ordered sequence of strings (for example table hashes) into one digest."""
    return hashlib.sha256("|".join(parts).encode()).hexdigest()
