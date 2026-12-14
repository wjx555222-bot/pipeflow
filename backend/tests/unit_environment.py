"""Configure an isolated unit-test database before any application import."""

import os
from pathlib import Path
import secrets
import tempfile

TEMP = tempfile.TemporaryDirectory(prefix="pipeflow-unit-")
os.environ.update(
    DATABASE_URL="sqlite+aiosqlite:///" + (Path(TEMP.name) / "test.db").as_posix(),
    SECRET_KEY=secrets.token_urlsafe(48),
    OPENAI_API_KEY="unit-test-key", DEEPSEEK_API_KEY="unit-test-key",
    MODEL_CONNECTION_ENCRYPTION_KEY=secrets.token_urlsafe(48),
    CODE_RUNNER_ENABLED="false",
    UPLOAD_DIR=str(Path(TEMP.name) / "uploads"),
    CHROMA_PERSIST_DIR=str(Path(TEMP.name) / "chroma"),
)
