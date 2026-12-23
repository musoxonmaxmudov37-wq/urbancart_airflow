# UrbanCart — the data and the business rules

Read this file carefully. The grader follows these rules **exactly**, on a hidden dataset with the
same structure but different stores, days, numbers and problems. Code that is fitted to the
visible files instead of these rules loses points.

## 1. The landing zone

Every night each store's POS (point-of-sale) system exports the day's sales and uploads one CSV
file to the landing zone:

```
data/landing/
  stores.csv                       store master
  catalog/products.csv             product master
  sales/2026-12-01/S01.csv         one file per store and BUSINESS DAY
  sales/2026-12-01/S02.csv
  ...
data/landing_late/                 files that arrive late (see TASKS.md, T10)
```

### stores.csv

| column | example | meaning |
|---|---|---|
| store_id | `S07` | |
| name, city | `Registan`, `Samarkand` | |
| opened_on | `2025-02-01` | first business day of the store |
| closed_on | `2026-12-08` or empty | first day the store is **closed**; empty = still open |

A store is **expected** on business day `D` when `opened_on <= D` and (`closed_on` is empty or
`D < closed_on`).

### catalog/products.csv

| column | example | meaning |
|---|---|---|
| sku | `SKU-10035` | product code |
| name, category | | |
| unit | `pcs` or `kg` | pieces or weight |
| price | `15500` | list price in UZS (informational; the POS price is the one that counts) |
| active | `true` / `false` | inactive products are no longer re-ordered, but old stock **can still be sold**: they are valid SKUs |

## 2. Sales files

### File names

Files live in `sales/<business date>/`. A file name is `<store_id>.csv`, or `<store_id>_v<N>.csv`
for a corrected re-upload.

- When a store has several versions for the same day, **only the highest version counts**.
  `S03.csv` is version 1, so `S03_v3.csv` beats `S03_v2.csv`, and `S03_v2.csv` beats `S03.csv`.
- A file that is still uploading ends with `.part` (`S04.csv.part`). It **doesn't count** yet.
- An **empty file (0 bytes)** is a failed upload. It doesn't count either: the store is missing.
- A file with a header and no data rows is valid: the store sold nothing that day.
- Ignore everything else in the folder (`.DS_Store`, `README.txt`, …).
- Store ids are upper case in the data. Match file names case-insensitively and return upper case
  ids (`s05.csv` belongs to `S05`).
- Sometimes a file appears for a store that is **not expected** that day (e.g. a test export from
  a closed store). Don't load it: list it in the report under `ignored_files`.

### Format

The stores run three POS firmware versions, so the files differ:

| | most stores | "v2" stores | "EU" store |
|---|---|---|---|
| delimiter | `,` | `,` | `;` |
| decimal separator | `.` | `.` | `,` (`0,848`) |
| `sold_at` | `2026-12-05 14:40:47` | `2026-12-05T14:40:47+05:00` | `05.12.2026 14:40:47` |
| column order | standard | different, plus an extra `cashier_id` column | standard |

Detect the delimiter from the header line (if it contains `;`, the delimiter is `;`). **Use the
column names, never the column positions.** Files are UTF-8.

Some stores send `sold_at` in **UTC** with a `Z` suffix: `2026-12-05T03:16:24Z`.

Columns:

| column | rule |
|---|---|
| receipt_id | text, always present. Refund receipts end with `R` |
| line_no | positive integer, always present |
| sold_at | see "Time" below |
| sku | normalise: remove all spaces and upper-case (` sku-10035 ` → `SKU-10035`). Must exist in the catalog |
| qty | number. Negative = refund. **0 is invalid.** For `pcs` products it must be a whole number (`2`, not `1.5`); for `kg` products decimals are fine |
| unit_price | number, **greater than 0** |
| discount | empty = 0; a fraction (`0.15`, `0,15`) or a percentage (`15%`). Must be **>= 0 and < 1** (`1.5`, `-0.1`, `120%` are invalid) |
| payment | text, upper-case it. Not validated |

A "number" is an optional minus sign, digits, and optionally one decimal separator (`.` or `,`)
followed by digits. Nothing else: no spaces, no thousands separators, no `abc`, no `-`.

### Time

- `sold_at` without an offset (`2026-12-05 14:40:47`, `05.12.2026 14:40:47`) is **Tashkent local
  time** (`Asia/Tashkent`, UTC+5, no daylight saving).
- With `Z` it is UTC; with `+05:00` (or any offset) it is that offset. Convert to Tashkent time.
- The warehouse stores `sold_at` as `timestamptz`.

### Business day

Some stores stay open after midnight. A store's **business day `D` runs from 04:00 on `D` to 03:59:59
on `D + 1`, Tashkent time**. A receipt sold at 01:30 on 6 December belongs to business day
5 December.

`business_date = (sold_at in Tashkent time − 4 hours).date()`

The file in `sales/2026-12-05/` should contain only business day 5 December, but the POS sometimes
re-exports a few lines of the **previous** day at the top of the file. Those lines were already
loaded with their own day: **reject** them (`WRONG_DATE`).

### Validation and rejects

Check each data row **in this order** and reject it with the **first** reason that applies:

| order | reason | when |
|---|---|---|
| 1 | `BAD_TIMESTAMP` | `sold_at` isn't in one of the formats above |
| 2 | `WRONG_DATE` | the row's business date isn't the folder's date |
| 3 | `UNKNOWN_SKU` | the normalised sku isn't in the catalog |
| 4 | `BAD_QTY` | not a number, 0, or a fraction for a `pcs` product |
| 5 | `BAD_PRICE` | not a number, or `<= 0` |
| 6 | `BAD_DISCOUNT` | not a fraction/percentage, or outside `[0, 1)` |

A reject is recorded with the file's **line number** (the header is line 1, so the first data row
is line 2) and the reason.

### Duplicates

The POS sometimes exports the same line twice. A line is identified by `(receipt_id, line_no)`.
Among the **valid** rows, keep the **first** occurrence; every later one counts as a duplicate
(it is not a reject, and it isn't loaded).

### Amount

`amount = qty × unit_price × (1 − discount)`, rounded to 2 decimals, half up
(`Decimal.quantize(Decimal("0.01"), ROUND_HALF_UP)`). Refund lines have a negative amount.

## 3. The warehouse

PostgreSQL, schema `urbancart`. The DDL is given in `include/urbancart/warehouse.py`
(`SCHEMA_SQL`): don't change it.

| table | one row per | notes |
|---|---|---|
| `sales_lines` | valid, de-duplicated line | primary key `(store_id, receipt_id, line_no)` |
| `rejects` | rejected line | `business_date, store_id, file_name, line_number, reason` |
| `load_audit` | loaded store and business day | `file_name` (e.g. `S03_v3.csv`), `rows_read` (data rows in the file), `rows_loaded`, `rows_rejected`, `duplicates`. `rows_read = rows_loaded + rows_rejected + duplicates` |
| `daily_store_sales` | loaded store and business day (the **mart**) | see below |

`daily_store_sales`, for every store in `load_audit` of that day (also stores with 0 rows):

| column | definition |
|---|---|
| receipts | number of distinct `receipt_id` among lines with `qty > 0` |
| items | sum of `qty` of lines with `qty > 0` |
| gross_amount | sum of `amount` of lines with `qty > 0` |
| refunds_amount | **minus** the sum of `amount` of lines with `qty < 0` (a positive number) |
| net_amount | sum of all `amount` = gross − refunds |

Use 0, not NULL, when there is nothing to sum.

## 4. Data quality

A store's reject rate is `rows_rejected / rows_read` (stores with `rows_read = 0` are fine).
The day **fails** the quality gate when:
- no store was loaded at all → problem `NO_DATA`;
- any store's reject rate is **greater than** the maximum (default 0.05) → problem
  `HIGH_REJECTS:<store_id>`, one per store, sorted by store id.

A failed day is **not published**: the mart (`daily_store_sales`) and the report are not written for
it. The loaded lines stay in `sales_lines` so that someone can investigate.

## 5. The daily report

`reports/<business date>.json`:

```json
{
  "business_date": "2026-12-06",
  "expected_stores": ["S01", "S02", "..."],
  "loaded_stores": ["S01", "S02", "..."],
  "missing_stores": ["S04"],
  "ignored_files": [],
  "rows_loaded": 11142,
  "rows_rejected": 95,
  "duplicates": 0,
  "rejects_by_reason": {"BAD_DISCOUNT": 8, "BAD_PRICE": 12},
  "net_amount": "868830033.48"
}
```

- all lists sorted; `missing_stores` = expected but not loaded; `ignored_files` = file names of
  counted files from stores that aren't expected that day;
- `rejects_by_reason` only contains reasons that occurred, keys sorted;
- `net_amount` is the sum of `net_amount` in the mart for that day, as a string with 2 decimals.
