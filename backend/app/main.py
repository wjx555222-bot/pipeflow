from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app.core.database import async_session, init_db
from app.core.logging import setup_logging
from app.core.middleware import LoggingMiddleware, global_exception_handler, validation_error_handler
from app.services.template_service import seed_templates


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    await init_db()

    from app.routers.workflows import recover_interrupted_runs
    await recover_interrupted_runs()

    async with async_session() as db:
        await seed_templates(db)

    yield


app = FastAPI(
    title="PipeFlow",
    description="Visual AI Pipeline Orchestration Engine",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:5175", "http://127.0.0.1:5173", "http://127.0.0.1:5175"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(LoggingMiddleware)
from app.core.tracing import TraceMiddleware
app.add_middleware(TraceMiddleware)

app.add_exception_handler(RequestValidationError, validation_error_handler)
app.add_exception_handler(Exception, global_exception_handler)

from app.routers.auth import router as auth_router
from app.routers.workflows import router as workflows_router
from app.routers.templates import router as templates_router
from app.routers.published import router as published_router

from app.routers.stats import router as stats_router

app.include_router(stats_router)
app.include_router(auth_router)
app.include_router(workflows_router)
from app.routers.workflow_runtime import router as runtime_router
app.include_router(runtime_router)
app.include_router(templates_router)
app.include_router(published_router)


@app.get("/api/health")
async def health_check():
    return {"status": "healthy", "service": "pipeflow"}

from app.core.model_connections import router as model_connections_router
app.include_router(model_connections_router)

from app.core.service_connections import router as service_connections_router
app.include_router(service_connections_router)
