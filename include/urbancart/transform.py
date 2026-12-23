"""T4: read one POS file into valid rows and rejects."""
from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import parsing


@dataclass
class Batch:
    """The result of reading one POS file (given: don't change it)."""
    file_name: str
    rows: list[dict] = field(default_factory=list)       # valid, de-duplicated lines
    rejects: list[tuple[int, str]] = field(default_factory=list)   # (line_number, reason)
    rows_read: int = 0
    duplicates: int = 0


def load_catalog(landing_dir) -> dict[str, str]:
    """sku -> unit ('pcs' or 'kg'). Given."""
    with open(Path(landing_dir) / "catalog" / "products.csv", newline="", encoding="utf-8") as f:
        return {r["sku"].strip().upper(): r["unit"].strip() for r in csv.DictReader(f)}


def read_sales_file(path, business_date: dt.date, catalog: dict[str, str]) -> Batch:
    """T4. Read one POS file: valid de-duplicated rows, rejects with line numbers (DATASET.md §2)."""
    path = Path(path)
    batch = Batch(file_name=path.name)
    seen = set()  # (receipt_id, line_no) of the rows we already kept

    with open(path, newline="", encoding="utf-8-sig") as f:
        delimiter = ";" if ";" in f.readline() else ","
        f.seek(0)
        reader = csv.reader(f, delimiter=delimiter)
        header = [name.strip() for name in next(reader, [])]

        for values in reader:
            if not values:  # a blank line is not a data row
                continue
            batch.rows_read += 1
            # map by column name: some stores send the columns in a different order
            record = dict(zip(header, values))

            row, reason = _check_row(record, business_date, catalog)
            if reason:
                batch.rejects.append((reader.line_num, reason))
                continue

            key = (row["receipt_id"], row["line_no"])
            if key in seen:
                batch.duplicates += 1
                continue
            seen.add(key)
            batch.rows.append(row)

    return batch


def _check_row(record: dict, business_date: dt.date, catalog: dict[str, str]):
    """Return (row, None) for a good line or (None, reason). The order of the checks matters."""
    try:
        sold_at = parsing.parse_sold_at(record.get("sold_at", ""))
    except ValueError:
        return None, "BAD_TIMESTAMP"

    if parsing.business_date_of(sold_at) != business_date:
        return None, "WRONG_DATE"

    sku = "".join(record.get("sku", "").split()).upper()
    if sku not in catalog:
        return None, "UNKNOWN_SKU"

    try:
        qty = parsing.parse_qty(record.get("qty", ""), catalog[sku])
    except ValueError:
        return None, "BAD_QTY"

    try:
        unit_price = parsing.parse_price(record.get("unit_price", ""))
    except ValueError:
        return None, "BAD_PRICE"

    try:
        discount = parsing.parse_discount(record.get("discount", ""))
    except ValueError:
        return None, "BAD_DISCOUNT"

    amount = (qty * unit_price * (1 - discount)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    row = {
        "receipt_id": record["receipt_id"].strip(),
        "line_no": int(record["line_no"]),
        "sold_at": sold_at,
        "sku": sku,
        "qty": qty,
        "unit_price": unit_price,
        "discount": discount,
        "amount": amount,
        "payment": record.get("payment", "").strip().upper(),
    }
    return row, None
