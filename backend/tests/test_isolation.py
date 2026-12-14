"""Import-order regression: a caller's database must remain byte-for-byte untouched."""

from tests.unit_environment import TEMP
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


class IsolationTests(unittest.TestCase):
    def test_code_runner_first_import_cannot_capture_the_callers_database(self):
        with tempfile.TemporaryDirectory() as folder:
            sentinel = Path(folder) / 'caller.db'
            from contextlib import closing
            with closing(sqlite3.connect(sentinel)) as db:
                db.execute('CREATE TABLE sentinel (value TEXT)')
                db.execute("INSERT INTO sentinel VALUES ('preserve')")
                db.commit()
            original = sentinel.read_bytes()
            environment = {**os.environ, 'DATABASE_URL': 'sqlite+aiosqlite:///' + sentinel.as_posix()}
            code = '''
import asyncio
from pathlib import Path
import tests.test_code_runner
from tests.unit_environment import TEMP
from app.core.database import engine, init_db
assert Path(engine.url.database).resolve() == (Path(TEMP.name) / 'test.db').resolve()
async def check():
    await init_db()
    await engine.dispose()
asyncio.run(check())
'''
            result = subprocess.run([sys.executable, '-c', code], env=environment,
                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(sentinel.read_bytes(), original)
