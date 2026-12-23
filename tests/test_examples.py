"""
A few public examples. The grader has many more, on a hidden dataset. Add your own tests here.

    pip install -r requirements-dev.txt
    PYTHONPATH=include pytest -q                                  # Windows: set PYTHONPATH=include

The database tests run when URBANCART_TEST_DSN is set (they wipe the `urbancart` schema!), e.g. with
`docker compose up -d`:
    URBANCART_TEST_DSN="host=localhost port=5434 dbname=urbancart user=urbancart password=urbancart"
"""
import datetime as dt
import os
from decimal import Decimal
from pathlib import Path

import pytest

from urbancart import files, parsing, transform, warehouse

LANDING = Path(__file__).resolve().parents[1] / "data" / "landing"
D = dt.date.fromisoformat


# ---------------------------------------------------------------- T1-T2
def test_versions_and_part_files():
    found = files.list_sales_files(LANDING, D("2026-12-06"))
    assert found["S07"].name == "S07_v2.csv"          # a corrected re-upload
    assert "S04" not in found                          # only S04.csv.part exists: still uploading


def test_expected_stores_new_store():
    assert "S12" not in files.expected_stores(LANDING, D("2026-12-03"))
    assert "S12" in files.expected_stores(LANDING, D("2026-12-04"))


def test_sales_ready():
    assert files.sales_ready(LANDING, D("2026-12-06"), 0.8) is True
    assert files.sales_ready(LANDING, D("2026-12-06"), 1.0) is False


# ---------------------------------------------------------------- T3
def test_parse_sold_at_formats():
    want = dt.datetime(2026, 12, 5, 14, 40, 47, tzinfo=parsing.TZ)
    assert parsing.parse_sold_at("2026-12-05 14:40:47") == want
    assert parsing.parse_sold_at("05.12.2026 14:40:47") == want
    assert parsing.parse_sold_at("2026-12-05T09:40:47Z") == want
    assert parsing.parse_sold_at("2026-12-05T09:40:47Z").utcoffset() == dt.timedelta(hours=5)
    with pytest.raises(ValueError):
        parsing.parse_sold_at("yesterday")


def test_business_date_after_midnight():
    assert parsing.business_date_of(parsing.parse_sold_at("2026-12-06 01:30:00")) == D("2026-12-05")
    assert parsing.business_date_of(parsing.parse_sold_at("2026-12-06 04:00:00")) == D("2026-12-06")


def test_numbers():
    assert parsing.parse_decimal("0,848") == Decimal("0.848")
    assert parsing.parse_discount("15%") == Decimal("0.15")
    assert parsing.parse_discount("") == 0
    with pytest.raises(ValueError):
        parsing.parse_qty("1.5", "pcs")
    with pytest.raises(ValueError):
        parsing.parse_price("0")


# ---------------------------------------------------------------- T4
def test_read_eu_file():
    catalog = transform.load_catalog(LANDING)
    b = transform.read_sales_file(LANDING / "sales" / "2026-12-05" / "S07.csv", D("2026-12-05"), catalog)
    assert b.file_name == "S07.csv"
    assert b.rows_read == len(b.rows) + len(b.rejects) + b.duplicates
    first = b.rows[0]
    assert first["sold_at"] == dt.datetime(2026, 12, 5, 14, 40, 47, tzinfo=parsing.TZ)
    assert isinstance(first["amount"], Decimal)


def test_reexported_lines_are_wrong_date():
    catalog = transform.load_catalog(LANDING)
    b = transform.read_sales_file(LANDING / "sales" / "2026-12-06" / "S10.csv", D("2026-12-06"), catalog)
    assert (2, "WRONG_DATE") in b.rejects


# ---------------------------------------------------------------- T5 (needs a database)
DSN = os.environ.get("URBANCART_TEST_DSN")


@pytest.mark.skipif(not DSN, reason="set URBANCART_TEST_DSN to run the database tests")
def test_load_sales_twice_no_duplicates():
    import psycopg2
    conn = psycopg2.connect(DSN)
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS urbancart CASCADE")
    conn.commit()
    warehouse.create_tables(conn)
    day = D("2026-12-05")
    catalog = transform.load_catalog(LANDING)
    batches = {s: transform.read_sales_file(p, day, catalog)
               for s, p in files.list_sales_files(LANDING, day).items() if s in files.expected_stores(LANDING, day)}
    warehouse.load_sales(conn, day, batches)
    warehouse.load_sales(conn, day, batches)                      # a retry must not duplicate anything
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM urbancart.sales_lines WHERE business_date = %s", (day,))
        assert cur.fetchone()[0] == sum(len(b.rows) for b in batches.values())
    conn.close()


# ---------------------------------------------------------------- my own tests (made-up data)
HEADER = "receipt_id,line_no,sold_at,sku,qty,unit_price,discount,payment\n"


def test_empty_file_does_not_hide_older_version(tmp_path):
    day = tmp_path / "sales" / "2026-12-05"
    day.mkdir(parents=True)
    (day / "s05.csv").write_text(HEADER)
    (day / "S05_v2.csv").write_text("")            # failed upload
    (day / "S06.csv.part").write_text(HEADER)      # still uploading
    (day / "README.txt").write_text("hello")
    found = files.list_sales_files(tmp_path, D("2026-12-05"))
    assert {store: path.name for store, path in found.items()} == {"S05": "s05.csv"}
    assert files.list_sales_files(tmp_path, D("2026-01-01")) == {}


@pytest.mark.parametrize("text", [" 5", "1 000", "1,000.5", "-", "abc", "1.", ".5", "+1", "1e3", ""])
def test_bad_numbers(text):
    with pytest.raises(ValueError):
        parsing.parse_decimal(text)


@pytest.mark.parametrize("text", ["1", "1.5", "120%", "-0.1", "15 %", "%"])
def test_bad_discounts(text):
    with pytest.raises(ValueError):
        parsing.parse_discount(text)


@pytest.mark.parametrize("text", ["2026-12-5 14:40:47", "31.02.2026 10:00:00", "2026-12-05T14:40:47", ""])
def test_bad_timestamps(text):
    with pytest.raises(ValueError):
        parsing.parse_sold_at(text)


def test_rejects_duplicates_and_rounding(tmp_path):
    path = tmp_path / "S01.csv"
    path.write_text(HEADER
                    + "R1,1,2026-12-05 10:00:00, sku-1 ,0.5,0.25,,cash\n"   # 0.125 -> 0.13
                    + "R1,1,2026-12-05 10:00:00,SKU-1,0.5,0.25,,cash\n"     # duplicate
                    + "R2,1,2026-12-05 10:00:00,SKU-9,0,0,2,cash\n"         # first reason wins
                    + "R3,1,2026-12-05 03:00:00,SKU-9,1,1,,cash\n")
    b = transform.read_sales_file(path, D("2026-12-05"), {"SKU-1": "kg"})
    assert [row["amount"] for row in b.rows] == [Decimal("0.13")]
    assert b.rows[0]["payment"] == "CASH"
    assert b.duplicates == 1
    assert b.rejects == [(4, "UNKNOWN_SKU"), (5, "WRONG_DATE")]
    assert b.rows_read == 4


@pytest.mark.skipif(not DSN, reason="set URBANCART_TEST_DSN to run the database tests")
def test_rerun_that_fails_the_gate_unpublishes_the_day():
    import psycopg2
    conn = psycopg2.connect(DSN)
    with conn.cursor() as cur:
        cur.execute("DROP SCHEMA IF EXISTS urbancart CASCADE")
    conn.commit()
    warehouse.create_tables(conn)

    def mart_rows(day):
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM urbancart.daily_store_sales WHERE business_date = %s", (day,))
            return cur.fetchone()[0]

    good = {"S01": transform.Batch("S01.csv", rows_read=0)}
    bad = {"S01": transform.Batch("S01_v2.csv", rejects=[(2, "BAD_PRICE")], rows_read=1)}
    day, other_day = D("2026-12-05"), D("2026-12-04")
    for d in (other_day, day):
        warehouse.load_sales(conn, d, good)
        warehouse.build_daily_summary(conn, d)

    warehouse.load_sales(conn, day, bad)
    assert warehouse.check_quality(conn, day, 0.05) == ["HIGH_REJECTS:S01"]
    assert mart_rows(day) == 0
    assert mart_rows(other_day) == 1                               # other days stay
    conn.close()
