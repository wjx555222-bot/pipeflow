"""Install and smoke-test the incident example for a local user.

Run from backend/: python ../examples/install_incident_example.py
"""

import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.database import async_session
from app.models.user import User
from app.models.workflow import Workflow
from app.models.workflow_run import WorkflowRun, NodeRunSnapshot
from app.services.example_workflow import SAMPLE_INCIDENT, incident_template
from app.services.template_service import seed_templates
from app.services.workflow_engine import run_workflow_dag


async def main() -> None:
    async with async_session() as db:
        users = (await db.scalars(select(User).where(User.username == "wwxw"))).all()
        if len(users) != 1:
            raise RuntimeError("Expected one local wwxw account")
        user = users[0]
        await seed_templates(db)
        template = incident_template()
        workflow = await db.scalar(select(Workflow).where(
            Workflow.user_id == user.id, Workflow.name == template["name"]))
        if workflow is None:
            workflow = Workflow(user_id=user.id, name=template["name"])
            db.add(workflow)
        workflow.description = template["description"]
        workflow.nodes = template["nodes"]
        workflow.edges = template["edges"]
        await db.commit()
        await db.refresh(workflow)

        run = WorkflowRun(workflow_id=workflow.id, trigger_type="manual")
        db.add(run)
        await db.commit()
        await db.refresh(run)
        await run_workflow_dag(db, workflow, run.id, SAMPLE_INCIDENT)
        await db.refresh(run)
        snapshots = (await db.scalars(select(NodeRunSnapshot).where(
            NodeRunSnapshot.run_id == run.id))).all()
        by_node = {item.node_id: item for item in snapshots}
        assert run.status == "completed", run.error_message
        assert by_node["critical"].status == "completed"
        assert by_node["routine"].status == "skipped"
        data = json.loads(by_node["merge"].output_data)
        assert set(data) == {"log_findings", "prioritized_tasks", "team_impact", "response_level"}
        print(json.dumps({"workflow_id": workflow.id, "run_id": run.id,
                          "status": run.status, "nodes": len(snapshots)}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
