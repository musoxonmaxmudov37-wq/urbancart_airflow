"""T5-T7: load a business date into the warehouse, build the mart, run the quality checks.
`conn` is a DB-API connection, e.g. PostgresHook(postgres_conn_id="urbancart_dw").get_conn()."""
from __future__ import annotations

import datetime as dt

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS urbancart;
CREATE TABLE IF NOT EXISTS urbancart.sales_lines (
    business_date date          NOT NULL,
    store_id      text          NOT NULL,
    receipt_id    text          NOT NULL,
    line_no       integer       NOT NULL,
    sold_at       timestamptz   NOT NULL,
    sku           text          NOT NULL,
    qty           numeric(10,3) NOT NULL,
    unit_price    numeric(12,2) NOT NULL,
    discount      numeric(4,3)  NOT NULL,
    amount        numeric(14,2) NOT NULL,
    payment       text,
    PRIMARY KEY (store_id, receipt_id, line_no)
);
CREATE INDEX IF NOT EXISTS sales_lines_date ON urbancart.sales_lines (business_date);
CREATE TABLE IF NOT EXISTS urbancart.rejects (
    business_date date    NOT NULL,
    store_id      text    NOT NULL,
    file_name     text    NOT NULL,
    line_number   integer NOT NULL,
    reason        text    NOT NULL
);
CREATE TABLE IF NOT EXISTS urbancart.load_audit (
    business_date date    NOT NULL,
    store_id      text    NOT NULL,
    file_name     text    NOT NULL,
    rows_read     integer NOT NULL,
    rows_loaded   integer NOT NULL,
    rows_rejected integer NOT NULL,
    duplicates    integer NOT NULL,
    loaded_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (business_date, store_id)
);
CREATE TABLE IF NOT EXISTS urbancart.daily_store_sales (
    business_date  date          NOT NULL,
    store_id       text          NOT NULL,
    receipts       integer       NOT NULL,
    items          numeric(12,3) NOT NULL,
    gross_amount   numeric(16,2) NOT NULL,
    refunds_amount numeric(16,2) NOT NULL,
    net_amount     numeric(16,2) NOT NULL,
    PRIMARY KEY (business_date, store_id)
);
"""


def create_tables(conn) -> None:
    """Given."""
    with conn.cursor() as cur:
        cur.execute(SCHEMA_SQL)
    conn.commit()


def load_sales(conn, business_date: dt.date, batches: dict) -> None:
    """T5. Write sales_lines, rejects and load_audit for this business day. Safe to re-run;
    one transaction."""
    lines, rejects, audit = [], [], []
    for store_id, batch in batches.items():
        for r in batch.rows:
            lines.append((
                business_date, store_id, r["receipt_id"], r["line_no"], r["sold_at"], r["sku"],
                r["qty"], r["unit_price"], r["discount"], r["amount"], r["payment"],
            ))
        for line_number, reason in batch.rejects:
            rejects.append((business_date, store_id, batch.file_name, line_number, reason))
        audit.append((
            business_date, store_id, batch.file_name, batch.rows_read,
            len(batch.rows), len(batch.rejects), batch.duplicates,
        ))

    try:
        with conn.cursor() as cur:
            # delete the whole day and insert it again, so nothing from an older run survives
            cur.execute("DELETE FROM urbancart.sales_lines WHERE business_date = %s", (business_date,))
            cur.execute("DELETE FROM urbancart.rejects WHERE business_date = %s", (business_date,))
            cur.execute("DELETE FROM urbancart.load_audit WHERE business_date = %s", (business_date,))
            # the published figures belong to the old data; build_daily_summary makes them again
            # only after the new data has passed the quality gate
            cur.execute("DELETE FROM urbancart.daily_store_sales WHERE business_date = %s",
                        (business_date,))

            # executemany works with both psycopg2 and psycopg 3 connections
            cur.executemany("""
                INSERT INTO urbancart.sales_lines
                    (business_date, store_id, receipt_id, line_no, sold_at, sku,
                     qty, unit_price, discount, amount, payment)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""", lines)
            cur.executemany("""
                INSERT INTO urbancart.rejects
                    (business_date, store_id, file_name, line_number, reason)
                VALUES (%s, %s, %s, %s, %s)""", rejects)
            cur.executemany("""
                INSERT INTO urbancart.load_audit
                    (business_date, store_id, file_name, rows_read,
                     rows_loaded, rows_rejected, duplicates)
                VALUES (%s, %s, %s, %s, %s, %s, %s)""", audit)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def build_daily_summary(conn, business_date: dt.date) -> None:
    """T6. (Re)build daily_store_sales for this business day."""
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM urbancart.daily_store_sales WHERE business_date = %s",
                        (business_date,))
            # start from load_audit so a store with no sales still gets a row of zeros
            cur.execute("""
                INSERT INTO urbancart.daily_store_sales
                    (business_date, store_id, receipts, items,
                     gross_amount, refunds_amount, net_amount)
                SELECT a.business_date,
                       a.store_id,
                       COUNT(DISTINCT s.receipt_id) FILTER (WHERE s.qty > 0),
                       COALESCE(SUM(s.qty)    FILTER (WHERE s.qty > 0), 0),
                       COALESCE(SUM(s.amount) FILTER (WHERE s.qty > 0), 0),
                       COALESCE(-SUM(s.amount) FILTER (WHERE s.qty < 0), 0),
                       COALESCE(SUM(s.amount), 0)
                FROM urbancart.load_audit a
                LEFT JOIN urbancart.sales_lines s
                       ON s.business_date = a.business_date AND s.store_id = a.store_id
                WHERE a.business_date = %s
                GROUP BY a.business_date, a.store_id
            """, (business_date,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def check_quality(conn, business_date: dt.date, max_reject_rate: float) -> list[str]:
    """T7. [] when the day is fine, else e.g. ['HIGH_REJECTS:S08'] or ['NO_DATA']."""
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT store_id, rows_read, rows_rejected FROM urbancart.load_audit "
                "WHERE business_date = %s", (business_date,))
            stores = cur.fetchall()
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    if not stores:
        return ["NO_DATA"]
    return [
        f"HIGH_REJECTS:{store_id}"
        for store_id, rows_read, rows_rejected in sorted(stores)
        if rows_read and rows_rejected / rows_read > max_reject_rate
    ]
