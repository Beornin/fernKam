"""Background task management endpoints."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Query

router = APIRouter()


@router.get("/tasks")
async def get_tasks(running_only: bool = Query(False), ended_since: Optional[datetime] = Query(None)) -> dict:
    """Get background tasks. Pass running_only=1 for the lightweight status-bar poll; with
    ended_since (the "now" of the last poll) it also says which tasks ended since, for a toast."""
    from fernkam.api.routers.sync import library
    from fernkam.task_manager import task_manager
    now = datetime.now(timezone.utc)
    tasks = (
        await task_manager.get_running_tasks(ended_since)
        if running_only
        else await task_manager.get_all_tasks()
    )
    ended = [t for t in tasks if t.status != "running"] if running_only else []
    tasks = [t for t in tasks if t not in ended]
    return {
        "library_version": library.library_version,
        "now": now.isoformat(),
        "ended": [{"id": t.id, "status": t.status, "message": t.message} for t in ended],
        "tasks": [
            {
                "id": t.id,
                "task_type": t.task_type,
                "status": t.status,
                "message": t.message,
                "started_at": t.started_at.isoformat(),
                "completed_at": t.completed_at.isoformat() if t.completed_at else None,
                "progress": t.progress
            }
            for t in tasks
        ]
    }


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> dict:
    """Cancel a running task."""
    from fernkam.task_manager import task_manager
    cancelled = await task_manager.cancel_task(task_id)
    return {"cancelled": cancelled}
