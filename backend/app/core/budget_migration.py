"""Add nullable run counters; old runs keep unknown usage rather than invented zeros."""

from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3

from sqlalchemy import inspect, text


def backup_run_budget(engine):
    if engine.url.get_backend_name() != "sqlite" or engine.url.database in (None, "", ":memory:"):
        return
    path = Path(engine.url.database).resolve()
    if not path.is_file():
        return
    with closing(sqlite3.connect(str(path))) as source:
        columns = {row[1] for row in source.execute("PRAGMA table_info(workflow_runs)")}
        if columns and not {"max_model_requests", "model_requests_used"} <= columns:
            target_path = path.with_name(path.name + ".before-run-budget-" + datetime.now().strftime("%Y%m%d%H%M%S%f") + ".bak")
            with closing(sqlite3.connect(str(target_path))) as target:
                source.backup(target)


def migrate_run_budget(connection):
    inspector = inspect(connection)
    if "workflow_runs" not in inspector.get_table_names():
        return
    columns = {item["name"] for item in inspector.get_columns("workflow_runs")}
    for name in ("max_model_requests", "model_requests_used"):
        if name not in columns:
            connection.execute(text(f"ALTER TABLE workflow_runs ADD COLUMN {name} INTEGER"))
