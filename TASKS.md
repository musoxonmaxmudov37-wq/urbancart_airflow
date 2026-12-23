# Week 3 tasks — UrbanCart daily sales pipeline

Total: **100 points**. Part A (60) is plain Python in `include/urbancart/`. Part B (40) is the
Airflow DAG in `dags/urbancart_daily.py`.

The rules are in **DATASET.md**. The grader runs your code on a **hidden dataset**, so follow the
rules, not the visible files.

**Don't rename** files, functions or parameters. Code marked *given* is already written: don't
change it. You may add helper functions and modules.

Everything that touches the database receives `conn`: a DB-API connection, the one
`PostgresHook(postgres_conn_id="urbancart_dw").get_conn()` returns (psycopg2). Use `%s`
parameters, **never** build SQL with f-strings from data. Each function **commits** its own work,
and on an error it rolls back and re-raises.

---

## Part A — the pipeline code (60 points)

### T1 · Find the files of a business day — 7 points · `files.py`

```python
list_sales_files(landing_dir, business_date: date) -> dict[str, Path]
```

Returns `{store_id: path}` of the files that count for that day (DATASET.md §2 "File names"):
the highest version per store; no `.part`, no empty files, no other files. Store ids upper case.
A missing day folder returns `{}`.

### T2 · Expected stores and "are we ready?" — 5 points · `files.py`

```python
expected_stores(landing_dir, business_date: date) -> list[str]           # sorted
sales_ready(landing_dir, business_date: date, min_share: float) -> bool
```

`sales_ready` is the sensor's question: are files from at least `min_share` of the expected stores
there? Only files of **expected** stores count. If no store is expected, the answer is `True`.

### T3 · Parse the POS values — 10 points · `parsing.py`

```python
parse_sold_at(text: str) -> datetime        # timezone-aware, in Asia/Tashkent
business_date_of(ts: datetime) -> date      # the 04:00 rule
parse_decimal(text: str) -> Decimal         # "12500", "0,848", "-2"
parse_qty(text: str, unit: str) -> Decimal  # unit is "pcs" or "kg"
parse_price(text: str) -> Decimal
parse_discount(text: str) -> Decimal        # "" -> 0, "15%" -> 0.15, "0,15" -> 0.15
```

Each function raises `ValueError` for a value the rules don't allow.

### T4 · Read one POS file — 16 points · `transform.py`

```python
read_sales_file(path, business_date: date, catalog: dict[str, str]) -> Batch
```

`catalog` maps sku → unit (`load_catalog`, *given*). `Batch` is *given*:

| field | content |
|---|---|
| `file_name` | the file's name, e.g. `S03_v3.csv` |
| `rows` | the valid, de-duplicated lines, in file order. Each is a dict with the keys `receipt_id, line_no, sold_at, sku, qty, unit_price, discount, amount, payment` (types: `str, int, datetime, str, Decimal, Decimal, Decimal, Decimal, str`) |
| `rejects` | `[(line_number, reason), …]` in file order |
| `rows_read` | number of data rows in the file |
| `duplicates` | number of duplicate lines skipped |

The validation order, the reasons, the duplicates rule and the amount formula are in DATASET.md.

### T5 · Load a business day — 9 points · `warehouse.py`

```python
load_sales(conn, business_date: date, batches: dict[str, Batch]) -> None
```

Writes `sales_lines`, `rejects` and `load_audit` for that day: one `load_audit` row per store in
`batches`.

**This function must be safe to re-run.** Airflow retries tasks and people re-run days, for
example when a late file arrives. Running it again for the same day, with the same or different
batches, must leave exactly what one run with those batches would leave: no duplicates, and nothing
left over from the previous run. Other days must not change. Do it in **one transaction**, so a
crash halfway leaves the previous state.

### T6 · Build the mart — 6 points · `warehouse.py`

```python
build_daily_summary(conn, business_date: date) -> None
```

(Re)builds `daily_store_sales` for that day from `sales_lines` and `load_audit` (DATASET.md §3).
Safe to re-run, like T5.

### T7 · Quality gate and report — 7 points · `warehouse.py`, `report.py`

```python
check_quality(conn, business_date: date, max_reject_rate: float) -> list[str]
build_report(conn, business_date: date, expected: list[str], files: dict[str, Path]) -> dict
```

`check_quality` returns the problems (DATASET.md §4), `[]` when the day is fine. It doesn't
raise: the DAG decides what to do. `build_report` returns the report dict (DATASET.md §5):
`expected` is `expected_stores(...)` and `files` is `list_sales_files(...)` of that day.

---

## Part B — the Airflow DAG (40 points)

### T8 · The DAG — 8 points

In `dags/urbancart_daily.py`, define a DAG with:

| setting | value |
|---|---|
| `dag_id` | `urbancart_daily` |
| schedule | every day at **06:00 Tashkent time** (cron `0 6 * * *` in `Asia/Tashkent`) |
| `start_date` | 2 December 2026, 00:00 Tashkent (`pendulum.datetime(2026, 12, 2, tz="Asia/Tashkent")`) |
| `end_date` | 15 December 2026, 06:00 Tashkent: we only have POS exports for the pilot period, 1–14 December |
| `catchup` | `True`: when you turn it on, Airflow runs all the past days |
| `max_active_runs` | `1`: days are loaded in order, one at a time |
| default args | `owner="data-team"`, `retries=2`, `retry_delay=5 minutes` |
| tags | include `urbancart` |

### Which day does a run process?

The run at **06:00 on 6 December** loads business day **5 December** (it ended at 04:00 that
morning). So for every task:

`business_date = (the run's logical date in Asia/Tashkent).date() − 1 day`

⚠️ In Airflow 3 a cron schedule runs *at* the logical date: `ds` of the 6 December 06:00 run is
`2026-12-06`. Many Airflow 2 tutorials assume the opposite. Don't use the current time
(`datetime.now()`, `date.today()`) anywhere: re-running an old day must load **that** day.

### T9 · Tasks, sensor, connection and variables — 12 points

Exactly these task ids and dependencies:

```
wait_for_sales ─┐
                ├─> load_sales ─> check_quality ─> build_daily_summary ─> write_report
create_tables ──┘
```

| task | what it does |
|---|---|
| `wait_for_sales` | a **sensor** (`PythonSensor`) that calls `sales_ready(...)`. `mode="reschedule"` (it must not block a worker slot while it waits), `poke_interval` 10 minutes, `timeout` 3 hours |
| `create_tables` | runs `create_tables(conn)` (*given*) |
| `load_sales` | finds the files, keeps only expected stores, reads them, calls `load_sales`. Returns a **small** summary dict, e.g. `{"business_date": "...", "stores": 12, "rows_loaded": 11142}`. Never return rows or DataFrames: XComs live in the metadata database |
| `check_quality` | calls `check_quality`. If there are problems, raise **`AirflowFailException`** with them in the message. Bad data isn't fixed by retrying, so the task must fail **without retries** |
| `build_daily_summary` | calls `build_daily_summary` |
| `write_report` | writes `build_report(...)` as JSON to `<reports dir>/<business date>.json` |

The database is the Airflow **connection** `urbancart_dw`: get it with
`PostgresHook(postgres_conn_id="urbancart_dw")`. Never write a host or password in the code.

Settings come from Airflow **variables**, read **inside tasks** with these defaults:

| variable | default |
|---|---|
| `urbancart_landing_dir` | `/opt/airflow/data/landing` |
| `urbancart_reports_dir` | `/opt/airflow/reports` |
| `urbancart_min_store_share` | `0.8` |
| `urbancart_max_reject_rate` | `0.05` |

**No work at the top level of the DAG file.** The scheduler re-parses the file every 30 seconds.
Don't read variables, files or the database outside a task. Import heavy modules inside the task
functions.

### T10 · End to end — 20 points

The grader runs your DAG with `dag.test()` on the hidden dataset, with its own connection and
variables:
1. several days in a row;
2. a day with a missing store, then the **late file arrives** and that day is run again: the
   store must appear and nothing may be duplicated;
3. a day that fails the quality gate: the run fails at `check_quality`, and the mart and report
   for that day are **not** written;
4. an old day is run again: nothing changes.

It then compares the warehouse tables and the reports with the expected ones.

Try it yourself with `data/landing_late/` (see README.md).

---

## Points summary

| Task | Points |
|---|---|
| T1 find files | 7 |
| T2 expected stores, sales_ready | 5 |
| T3 parsing | 10 |
| T4 read a POS file | 16 |
| T5 load a day (idempotent) | 9 |
| T6 mart | 6 |
| T7 quality gate, report | 7 |
| T8 DAG settings | 8 |
| T9 tasks, sensor, connection, variables | 12 |
| T10 end to end | 20 |
| **Total** | **100** |
