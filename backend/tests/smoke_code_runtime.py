"""Opt-in real Docker acceptance for Input -> Code -> Output.

Run from backend with: python -m tests.smoke_code_runtime
Uses a temporary database and account; never touches saved user workflows.
"""

import os
import asyncio
from pathlib import Path
import secrets
import tempfile


def main():
    with tempfile.TemporaryDirectory(prefix="pipeflow-code-acceptance-", ignore_cleanup_errors=True) as temporary:
        os.environ.update(
            DATABASE_URL="sqlite+aiosqlite:///" + (Path(temporary) / "test.db").as_posix(),
            SECRET_KEY=secrets.token_urlsafe(48),
            CODE_RUNNER_ENABLED="true",
        )
        from fastapi.testclient import TestClient
        from app.main import app
        from app.core.database import engine

        with TestClient(app) as client:
            account = client.post("/api/auth/register", json={
                "username": "runtime_" + secrets.token_hex(5),
                "email": secrets.token_hex(8) + "@example.com",
                "password": secrets.token_urlsafe(20),
            })
            assert account.status_code in (200, 201), account.text
            headers = {"Authorization": "Bearer " + account.json()["access_token"]}
            ready = client.get("/api/workflows/runtime/code", headers=headers)
            assert ready.status_code == 200 and ready.json()["enabled"], ready.text

            def node(node_id, node_type, config=None):
                return {"id": node_id, "type": node_type, "label": node_id,
                        "position": {"x": 0, "y": 0}, "config": config or {}}

            graph = {
                "name": "Docker Code smoke test",
                "nodes": [node("in", "input"), node("code", "code", {
                    "language": "python", "code": "result = {'sum': input['a'] + input['b']}"}),
                    node("out", "output")],
                "edges": [{"source_node_id": "in", "target_node_id": "code"},
                          {"source_node_id": "code", "target_node_id": "out"}],
            }
            created = client.post("/api/workflows", headers=headers, json=graph)
            assert created.status_code == 201, created.text
            path = "/api/workflows/" + created.json()["id"]
            launched = client.post(path + "/execute", headers=headers, json={"input_data": {"a": 2, "b": 3}})
            assert launched.status_code == 200, launched.text
            detail = client.get(path + "/runs/" + launched.json()["id"], headers=headers)
            assert detail.status_code == 200, detail.text
            run = detail.json()
            assert run["status"] == "completed", run.get("error_message")
            assert '"sum": 5' in run["snapshots"][1]["output_data"], run["snapshots"]
            print("PASS: isolated Docker Code workflow returned sum=5")
        asyncio.run(engine.dispose())


if __name__ == "__main__":
    main()
