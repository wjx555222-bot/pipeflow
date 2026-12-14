from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

engine = create_async_engine(
    settings.database_url,
    echo=False,
)

async_session = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with async_session() as session:
        try:
            yield session
        finally:
            await session.close()


async def init_db():
    from app.core.budget_migration import backup_run_budget, migrate_run_budget
    backup_run_budget(engine)
    from app.core.connection_migration import backup_connection_protocol, migrate_connection_protocol
    backup_connection_protocol(engine)
    from app.core.model_connections import ModelConnection, ModelSelection
    from app.models.user import User
    from app.models.workflow import Workflow
    from app.models.workflow_run import WorkflowRun, NodeRunSnapshot
    from app.models.workflow_template import WorkflowTemplate
    from app.models.workflow_version import WorkflowVersion, PublicationPath

    if engine.url.get_backend_name() == "sqlite" and engine.url.database not in (None, "", ":memory:"):
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        from datetime import datetime
        database_path = Path(engine.url.database).resolve()
        if database_path.is_file():
            with closing(sqlite3.connect(str(database_path))) as source:
                exists = source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_versions'").fetchone()
                if not exists:
                    backup_path = database_path.with_name(database_path.name + ".before-versions-" + datetime.now().strftime("%Y%m%d%H%M%S%f") + ".bak")
                    with closing(sqlite3.connect(str(backup_path))) as target:
                        source.backup(target)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(migrate_connection_protocol)
        await conn.run_sync(migrate_run_budget)
