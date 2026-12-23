"""T1-T2: find the POS files of a business day and decide whether enough stores have arrived."""
from __future__ import annotations

import csv
import datetime as dt
import re
from pathlib import Path

# S03.csv or S03_v2.csv. Anything else in the folder (.part, README.txt, .DS_Store) won't match.
FILE_NAME = re.compile(r"([a-z]+[0-9]+)(?:_v([0-9]+))?\.csv", re.IGNORECASE)


def list_sales_files(landing_dir, business_date: dt.date) -> dict[str, Path]:
    """T1. {store_id: path} of the files that count for this business day (DATASET.md §2)."""
    day_dir = Path(landing_dir) / "sales" / business_date.isoformat()
    if not day_dir.is_dir():
        return {}

    best = {}  # store_id -> (version, path)
    for path in sorted(day_dir.iterdir()):
        match = FILE_NAME.fullmatch(path.name)
        # a 0-byte file is a failed upload, so it must not hide an older good version
        if not match or not path.is_file() or path.stat().st_size == 0:
            continue
        store_id = match.group(1).upper()
        version = int(match.group(2) or 1)
        if store_id not in best or version > best[store_id][0]:
            best[store_id] = (version, path)

    return {store_id: path for store_id, (_, path) in best.items()}


def expected_stores(landing_dir, business_date: dt.date) -> list[str]:
    """T2. Sorted ids of the stores that are open on this business day (landing/stores.csv)."""
    expected = []
    with open(Path(landing_dir) / "stores.csv", newline="", encoding="utf-8-sig") as f:
        for store in csv.DictReader(f):
            opened = dt.date.fromisoformat(store["opened_on"].strip())
            closed = (store["closed_on"] or "").strip()
            # closed_on is the first day the store is already closed
            if opened <= business_date and (not closed or business_date < dt.date.fromisoformat(closed)):
                expected.append(store["store_id"].strip().upper())
    return sorted(expected)


def sales_ready(landing_dir, business_date: dt.date, min_share: float) -> bool:
    """T2. True when files from at least `min_share` of the expected stores have arrived."""
    expected = expected_stores(landing_dir, business_date)
    if not expected:
        return True
    files = list_sales_files(landing_dir, business_date)
    arrived = [store_id for store_id in expected if store_id in files]
    return len(arrived) / len(expected) >= min_share
