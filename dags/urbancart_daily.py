"""
UrbanCart daily sales pipeline (Week 3).

Every day at 06:00 Tashkent time, load yesterday's POS files into the warehouse, check the data
quality, publish the mart and write the daily report.

Tasks:   [wait_for_sales, create_tables] >> load_sales >> check_quality >> build_daily_summary >> write_report
"""
from __future__ import annotations

import datetime as dt
from contextlib import closing

import pendulum
from airflow.exceptions import AirflowFailException
from airflow.providers.standard.sensors.python import PythonSensor
from airflow.sdk import DAG, CronTriggerTimetable, Variable, task

TZ = "Asia/Tashkent"


def _business_date(logical_date) -> dt.date:
    # the run at 06:00 loads the business day that ended at 04:00, i.e. yesterday
    return logical_date.astimezone(pendulum.timezone(TZ)).date() - dt.timedelta(days=1)


def _landing_dir() -> str:
    return Variable.get("urbancart_landing_dir", default="/opt/airflow/data/landing")


def _reports_dir() -> str:
    return Variable.get("urbancart_reports_dir", default="/opt/airflow/reports")


def _connect():
    from airflow.providers.postgres.hooks.postgres import PostgresHook

    # closing() because "with conn" in psycopg2 ends the transaction but keeps the connection open
    return closing(PostgresHook(postgres_conn_id="urbancart_dw").get_conn())


def _sales_ready(logical_date, **_) -> bool:
    from urbancart import files

    min_share = float(Variable.get("urbancart_min_store_share", default="0.8"))
    return files.sales_ready(_landing_dir(), _business_date(logical_date), min_share)


with DAG(
    dag_id="urbancart_daily",
    schedule=CronTriggerTimetable("0 6 * * *", timezone=TZ),
    start_date=pendulum.datetime(2026, 12, 2, tz=TZ),
    end_date=pendulum.datetime(2026, 12, 15, 6, 0, tz=TZ),
    catchup=True,
    max_active_runs=1,
    default_args={"owner": "data-team", "retries": 2, "retry_delay": dt.timedelta(minutes=5)},
    tags=["urbancart"],
) as dag:

    wait_for_sales = PythonSensor(
        task_id="wait_for_sales",
        python_callable=_sales_ready,
        mode="reschedule",  # frees the worker slot between checks
        poke_interval=10 * 60,
        timeout=3 * 60 * 60,
    )

    @task(task_id="create_tables")
    def create_tables_task():
        from urbancart import warehouse

        with _connect() as conn:
            warehouse.create_tables(conn)

    @task(task_id="load_sales")
    def load_sales_task(logical_date=None):
        from pathlib import Path

        from urbancart import files, transform, warehouse

        day = _business_date(logical_date)
        landing_dir = _landing_dir()
        expected = files.expected_stores(landing_dir, day)
        catalog = transform.load_catalog(landing_dir)
        batches = {
            store_id: transform.read_sales_file(path, day, catalog)
            for store_id, path in files.list_sales_files(landing_dir, day).items()
            if store_id in expected
        }
        # an older report of this day must not survive a re-run that fails later
        (Path(_reports_dir()) / f"{day}.json").unlink(missing_ok=True)

        with _connect() as conn:
            warehouse.load_sales(conn, day, batches)

        # only a few numbers go to XCom, never the rows themselves
        return {
            "business_date": day.isoformat(),
            "stores": len(batches),
            "rows_loaded": sum(len(batch.rows) for batch in batches.values()),
        }

    @task(task_id="check_quality")
    def check_quality_task(logical_date=None):
        from urbancart import warehouse

        day = _business_date(logical_date)
        max_rate = float(Variable.get("urbancart_max_reject_rate", default="0.05"))
        with _connect() as conn:
            problems = warehouse.check_quality(conn, day, max_rate)
        if problems:
            # retrying can't fix bad data, so fail at once
            raise AirflowFailException(f"Quality gate failed for {day}: {', '.join(problems)}")

    @task(task_id="build_daily_summary")
    def build_daily_summary_task(logical_date=None):
        from urbancart import warehouse

        with _connect() as conn:
            warehouse.build_daily_summary(conn, _business_date(logical_date))

    @task(task_id="write_report")
    def write_report_task(logical_date=None):
        import json
        from pathlib import Path

        from urbancart import files, report

        day = _business_date(logical_date)
        landing_dir = _landing_dir()
        with _connect() as conn:
            content = report.build_report(
                conn, day,
                files.expected_stores(landing_dir, day),
                files.list_sales_files(landing_dir, day),
            )

        reports_dir = Path(_reports_dir())
        reports_dir.mkdir(parents=True, exist_ok=True)
        (reports_dir / f"{day}.json").write_text(json.dumps(content, indent=2), encoding="utf-8")

    load = load_sales_task()
    [wait_for_sales, create_tables_task()] >> load
    load >> check_quality_task() >> build_daily_summary_task() >> write_report_task()
