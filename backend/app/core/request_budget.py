"""One shared, durable reservation counter for the whole graph and its children."""

import asyncio
from contextvars import ContextVar


class ModelRequestBudgetExceeded(RuntimeError):
    pass


class RequestBudget:
    def __init__(self, limit: int, used: int = 0, on_reserve=None):
        if type(limit) is not int or not 1 <= limit <= 100 or type(used) is not int or not 0 <= used <= limit:
            raise ValueError("Invalid model request budget")
        self.limit, self.used, self.on_reserve = limit, used, on_reserve
        self._lock = asyncio.Lock()

    def snapshot(self):
        return {"limit": self.limit, "used": self.used, "remaining": self.limit - self.used,
                "exhausted": self.used >= self.limit,
                "basis": "reserved_requests_not_provider_billing"}

    async def reserve(self):
        async with self._lock:
            if self.used >= self.limit:
                raise ModelRequestBudgetExceeded(f"模型请求已达到本次运行上限（{self.limit}次），后续请求未发送。")
            # Commit the reservation before transport. Failure/cancellation never refunds it.
            next_used = self.used + 1
            if self.on_reserve is not None:
                await self.on_reserve(next_used)
            self.used = next_used


current_budget: ContextVar[RequestBudget | None] = ContextVar("pipeflow_request_budget", default=None)


async def reserve_model_request():
    budget = current_budget.get()
    if budget is not None:
        await budget.reserve()
