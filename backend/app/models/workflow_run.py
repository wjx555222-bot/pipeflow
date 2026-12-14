from datetime import datetime
from sqlalchemy import String, Text, Integer, DateTime, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.core.database import Base
from app.models.user import gen_uuid


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    workflow_id: Mapped[str] = mapped_column(String(36), ForeignKey("workflows.id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    trigger_type: Mapped[str] = mapped_column(String(20), default="manual")
    total_nodes: Mapped[int] = mapped_column(Integer, default=0)
    completed_nodes: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str] = mapped_column(Text, nullable=True)
    max_model_requests: Mapped[int | None] = mapped_column(Integer, nullable=True, default=12)
    model_requests_used: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)

    @property
    def request_budget(self):
        if self.max_model_requests is None or self.model_requests_used is None:
            return None
        from app.core.request_budget import RequestBudget
        return RequestBudget(self.max_model_requests, self.model_requests_used).snapshot()

    workflow: Mapped["Workflow"] = relationship("Workflow", back_populates="runs")
    snapshots: Mapped[list["NodeRunSnapshot"]] = relationship(
        "NodeRunSnapshot", back_populates="run", lazy="selectin", cascade="all, delete-orphan",
        order_by="NodeRunSnapshot.execution_order"
    )
    nested_snapshots: Mapped[list["NestedNodeSnapshot"]] = relationship(
        "NestedNodeSnapshot", back_populates="run", lazy="raise", cascade="all, delete-orphan"
    )
    checkpoint: Mapped["RunCheckpoint | None"] = relationship(back_populates='run',cascade='all, delete-orphan',uselist=False)
    request_keys: Mapped[list["RunRequestKey"]] = relationship(
        "RunRequestKey", back_populates="run", lazy="raise", cascade="all, delete-orphan"
    )


class RunCheckpoint(Base):
    __tablename__ = 'run_checkpoints'
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey('workflow_runs.id', ondelete='CASCADE'), primary_key=True)
    definition: Mapped[str] = mapped_column(Text)
    input_json: Mapped[str] = mapped_column(Text)
    control: Mapped[str] = mapped_column(String(24), default='running')
    resume_count: Mapped[int] = mapped_column(Integer, default=0)
    run: Mapped['WorkflowRun'] = relationship(back_populates='checkpoint')


class RunRequestKey(Base):
    __tablename__ = 'run_request_keys'

    user_id: Mapped[str] = mapped_column(String(36), ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    workflow_id: Mapped[str] = mapped_column(String(36), ForeignKey('workflows.id', ondelete='CASCADE'), primary_key=True)
    key_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey('workflow_runs.id', ondelete='CASCADE'), unique=True)
    run: Mapped['WorkflowRun'] = relationship('WorkflowRun', back_populates='request_keys')


class NodeRunSnapshot(Base):
    __tablename__ = "node_run_snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    node_id: Mapped[str] = mapped_column(String(36), nullable=False)
    node_type: Mapped[str] = mapped_column(String(50), nullable=False)
    node_label: Mapped[str] = mapped_column(String(255), default="")
    input_data: Mapped[str] = mapped_column(Text, default="{}")
    output_data: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(20), default="pending")
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=True)
    execution_order: Mapped[int] = mapped_column(Integer, default=0)

    run: Mapped["WorkflowRun"] = relationship("WorkflowRun", back_populates="snapshots")


class NestedNodeSnapshot(Base):
    """A child node checkpoint, separate from root progress and node IDs."""
    __tablename__ = "nested_node_snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=gen_uuid)
    run_id: Mapped[str] = mapped_column(String(36), ForeignKey("workflow_runs.id", ondelete="CASCADE"), index=True)
    root_snapshot_id: Mapped[str] = mapped_column(String(36), ForeignKey("node_run_snapshots.id", ondelete="CASCADE"))
    parent_snapshot_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("nested_node_snapshots.id", ondelete="CASCADE"), nullable=True)
    workflow_id: Mapped[str] = mapped_column(String(36))
    workflow_name: Mapped[str] = mapped_column(String(255))
    workflow_version: Mapped[int] = mapped_column(Integer)
    depth: Mapped[int] = mapped_column(Integer)
    loop_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    node_id: Mapped[str] = mapped_column(String(36))
    node_type: Mapped[str] = mapped_column(String(50))
    node_label: Mapped[str] = mapped_column(String(255))
    input_data: Mapped[str] = mapped_column(Text, default="{}")
    output_data: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution_order: Mapped[int] = mapped_column(Integer)

    run: Mapped["WorkflowRun"] = relationship("WorkflowRun", back_populates="nested_snapshots")
