"""Shared constants/helpers for the HTTP layer's route modules."""
from __future__ import annotations

import asyncio

BYTES_PER_GB = 1024**3


async def while_connected(request, work):
    async def watch():
        while not task.done():
            message = await request.receive()
            if message["type"] == "http.disconnect":
                task.cancel()
                return

    task = asyncio.create_task(work)
    watcher = asyncio.create_task(watch())
    try:
        return await task
    finally:
        watcher.cancel()
        task.cancel()
        await asyncio.gather(task, watcher, return_exceptions=True)
