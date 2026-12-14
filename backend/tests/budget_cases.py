import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


@asynccontextmanager
async def fake_options(connection):
    yield {}


CONNECTION = {"model": "test", "api_key": "unit-test", "base_url": "https://api.deepseek.com/v1"}


def node(id, type="llm", config=None):
    return {"id": id, "type": type, "label": id, "position": {"x": 0, "y": 0}, "config": config or {}}


def edge(source, target):
    return {"source_node_id": source, "target_node_id": target}


class BudgetCases:
    def test_model_budget_is_shared_across_parallel_siblings_and_survives_history_reload(self):
        _, headers = self.account()
        workflow = self.client.post("/api/workflows", headers=headers, json={
            "name": "Limited parallel graph", "nodes": [node("a"), node("b"), node("c"), node("out", "output")],
            "edges": [edge(key, "out") for key in ("a", "b", "c")],
        }).json()["id"]
        observed = []
        async def invoke(messages):
            from app.core.request_budget import current_budget
            observed.append(current_budget.get().used)
            await asyncio.sleep(0.01)
            return SimpleNamespace(content="kept", response_metadata={"finish_reason": "stop"})
        model = SimpleNamespace(ainvoke=invoke)
        with patch("app.services.workflow_engine.resolve_connection", new=AsyncMock(return_value=CONNECTION)), \
             patch("app.services.workflow_engine.connection_client", fake_options), \
             patch("langchain_openai.ChatOpenAI", return_value=model):
            started = self.client.post(f"/api/workflows/{workflow}/execute", headers=headers,
                                       json={"max_model_requests": 2})
        self.assertEqual(started.status_code, 200, started.text)
        result = self.client.get(f"/api/workflows/{workflow}/runs/{started.json()['id']}", headers=headers).json()
        self.assertEqual(len(observed), 2)
        self.assertEqual(result["request_budget"]["used"], 2)
        self.assertTrue(result["request_budget"]["exhausted"])
        self.assertEqual(result["status"], "failed")
        states = {item["node_id"]: item["status"] for item in result["snapshots"]}
        self.assertEqual(sum(state == "completed" for state in states.values()), 2)
        self.assertEqual(states["out"], "skipped")
        self.assertTrue(any("上限" in (item["error_message"] or "") for item in result["snapshots"]))

    def test_multilevel_loop_cannot_reset_budget_or_execute_downstream_http(self):
        _, headers = self.account()
        leaf = self.client.post("/api/workflows", headers=headers, json={"name": "leaf",
            "nodes": [node("llm"), node("out", "output")], "edges": [edge("llm", "out")]}).json()["id"]
        child = self.client.post("/api/workflows", headers=headers, json={"name": "child",
            "nodes": [node("sub", "subworkflow", {"workflow_id": leaf}), node("out", "output")],
            "edges": [edge("sub", "out")]}).json()["id"]
        root = self.client.post("/api/workflows", headers=headers, json={"name": "root",
            "nodes": [node("in", "input"), node("loop", "loop", {"operation": "sub_workflow", "workflow_id": child}),
                      node("http", "http", {"method": "POST", "url": "https://example.com"}), node("out", "output")],
            "edges": [edge("in", "loop"), edge("loop", "http"), edge("http", "out")]}).json()["id"]
        invoke = AsyncMock(return_value=SimpleNamespace(content="ok", response_metadata={"finish_reason": "stop"}))
        http = AsyncMock(return_value="unused")
        with patch("app.services.workflow_engine.resolve_connection", new=AsyncMock(return_value=CONNECTION)), \
             patch("app.services.workflow_engine.connection_client", fake_options), \
             patch("langchain_openai.ChatOpenAI", return_value=SimpleNamespace(ainvoke=invoke)), \
             patch.dict("app.services.workflow_engine.NODE_EXECUTORS", {"http": http}):
            started = self.client.post(f"/api/workflows/{root}/execute", headers=headers,
                json={"input_data": {"items": [1, 2, 3]}, "max_model_requests": 2})
        self.assertEqual(started.status_code, 200, started.text)
        result = self.client.get(f"/api/workflows/{root}/runs/{started.json()['id']}", headers=headers).json()
        self.assertEqual(result["request_budget"]["used"], 2)
        self.assertEqual(invoke.await_count, 2)
        self.assertEqual({row["node_id"]: row["status"] for row in result["snapshots"]},
                         {"in": "completed", "loop": "failed", "http": "skipped", "out": "skipped"})
        http.assert_not_awaited()

    def test_failed_transport_keeps_reservation_and_limits_are_strict(self):
        _, headers = self.account()
        root = self.client.post("/api/workflows", headers=headers,
            json={"name": "failure", "nodes": [node("llm"), node("out", "output")], "edges": [edge("llm", "out")]}).json()["id"]
        for invalid in (True, 0, 101, 1.5, "2"):
            self.assertEqual(self.client.post(f"/api/workflows/{root}/execute", headers=headers,
                             json={"max_model_requests": invalid}).status_code, 422)
        invoke = AsyncMock(side_effect=RuntimeError("transport failed"))
        with patch("app.services.workflow_engine.resolve_connection", new=AsyncMock(return_value=CONNECTION)), \
             patch("app.services.workflow_engine.connection_client", fake_options), \
             patch("langchain_openai.ChatOpenAI", return_value=SimpleNamespace(ainvoke=invoke)) as factory:
            started = self.client.post(f"/api/workflows/{root}/execute", headers=headers, json={"max_model_requests": 2})
        result = self.client.get(f"/api/workflows/{root}/runs/{started.json()['id']}", headers=headers).json()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["request_budget"]["used"], 1)
        self.assertEqual(factory.call_args.kwargs["max_retries"], 0)

    def test_budget_migration_preserves_legacy_unknown_counts_and_backs_up_once(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from sqlalchemy import create_engine
        from contextlib import closing
        from app.core.budget_migration import backup_run_budget, migrate_run_budget
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.db"
            with closing(sqlite3.connect(path)) as source:
                source.execute("CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT)")
                source.execute("INSERT INTO workflow_runs VALUES ('old', 'completed')")
                source.commit()
            engine = create_engine("sqlite:///" + path.as_posix())
            backup_run_budget(engine)
            with engine.begin() as conn:
                migrate_run_budget(conn)
                migrate_run_budget(conn)
                row = conn.exec_driver_sql("SELECT * FROM workflow_runs").one()
                self.assertEqual(tuple(row), ("old", "completed", None, None))
            backup_run_budget(engine)
            self.assertEqual(len(list(path.parent.glob("*.before-run-budget-*.bak"))), 1)
            engine.dispose()

    def test_cancelled_attempt_never_refunds_a_reserved_request(self):
        from app.core.request_budget import RequestBudget, ModelRequestBudgetExceeded
        async def scenario():
            saved = []
            async def persist(used):
                saved.append(used)
            budget = RequestBudget(1, on_reserve=persist)
            await budget.reserve()
            with self.assertRaises(ModelRequestBudgetExceeded):
                await budget.reserve()
            self.assertEqual(saved, [1])
            self.assertEqual(budget.snapshot()["used"], 1)
        asyncio.run(scenario())
