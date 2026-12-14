from datetime import datetime
import asyncio
import json
from typing import Any, Dict, List

from fastapi import WebSocket

from app.core.logging import get_logger

logger = get_logger(__name__)
SEND_TIMEOUT_SECONDS = 2


class ConnectionManager:
    def __init__(self):
        self._connections: Dict[str, List[WebSocket]] = {}

    async def connect(self, ws: WebSocket, workflow_run_id: str, accepted: bool = False):
        if not accepted:
            await ws.accept()
        if workflow_run_id not in self._connections:
            self._connections[workflow_run_id] = []
        self._connections[workflow_run_id].append(ws)
        logger.info("WebSocket connected to run %s, total: %d", workflow_run_id, len(self._connections[workflow_run_id]))

    def disconnect(self, ws: WebSocket, workflow_run_id: str):
        if workflow_run_id in self._connections:
            self._connections[workflow_run_id] = [
                conn for conn in self._connections[workflow_run_id] if conn != ws
            ]
            if not self._connections[workflow_run_id]:
                del self._connections[workflow_run_id]
        logger.info("WebSocket disconnected from run %s", workflow_run_id)

    async def send_progress(self, run_id: str, message: Dict[str, Any]):
        if "total_nodes" in message:
            await self.broadcast_to_run(run_id, {"type": "metrics", "metrics": message})
        if "status" in message:
            await self.broadcast_to_run(run_id, {"type": "status", "status": message["status"]})

    async def send_log(self, run_id: str, node_id: str, log_message: str):
        data = {
            "type": "log",
            "run_id": run_id,
            "node_id": node_id,
            "message": log_message,
            "level": "info",
            "timestamp": datetime.utcnow().isoformat(),
        }
        await self.broadcast_to_run(run_id, data)

    async def send_error(self, run_id: str, error: str):
        data = {
            "type": "error",
            "run_id": run_id,
            "error": error,
        }
        await self.broadcast_to_run(run_id, data)

    async def broadcast_to_run(self, run_id: str, data: Dict[str, Any]):
        if run_id not in self._connections:
            return
        message = json.dumps(data)
        async def send(ws):
            try:
                async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                    await ws.send_text(message)
            except Exception:
                self.disconnect(ws, run_id)
                try:
                    # Let the editor reconnect rather than leave a live socket
                    # registered locally but silently excluded from updates.
                    await asyncio.wait_for(ws.close(code=1013), timeout=0.5)
                except Exception:
                    pass
        # A stalled UI must not block workflow checkpoints or other viewers.
        # Snapshot the subscribers because disconnects mutate the live list.
        await asyncio.gather(*(send(ws) for ws in tuple(self._connections[run_id])))


connection_manager = ConnectionManager()
