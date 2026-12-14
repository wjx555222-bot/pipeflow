"""Per-process admission limits; use a shared limiter before multi-worker deployment."""
import time
from collections import defaultdict, deque
from fastapi import HTTPException

active: dict[str, int] = defaultdict(int)
recent: dict[str, deque] = defaultdict(deque)

def acquire(user_id: str):
    now = time.monotonic()
    for key in list(recent):
        while recent[key] and recent[key][0] <= now - 60:
            recent[key].popleft()
        if not recent[key]:
            del recent[key]
    if sum(active.values()) >= 4 or active.get(user_id, 0) >= 2:
        raise HTTPException(429, "Too many running workflows")
    if len(recent.get(user_id, ())) >= 10:
        raise HTTPException(429, "At most 10 workflow starts per minute")
    recent[user_id].append(now)
    active[user_id] += 1

def release(user_id: str):
    remaining = active.get(user_id, 0) - 1
    if remaining > 0:
        active[user_id] = remaining
    else:
        active.pop(user_id, None)
