"""Background loop for planner + executor.

The loop is deliberately tiny: all business logic lives in CareService. It can
run inside the API process (default) or as ``python -m packages.care.worker``.
"""

from __future__ import annotations

import asyncio
import logging

from packages.care.service import CareService

logger = logging.getLogger(__name__)


async def run_worker(
    service: CareService,
    *,
    tick_seconds: int = 15,
    stop: asyncio.Event | None = None,
) -> None:
    stop = stop or asyncio.Event()
    tick = max(3, int(tick_seconds))
    logger.info("care worker started, tick=%ss", tick)
    while not stop.is_set():
        try:
            await asyncio.to_thread(service.planner_tick)
            await asyncio.to_thread(service.worker_tick)
        except Exception:  # noqa: BLE001 - keep the loop alive
            logger.exception("care worker tick failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=tick)
        except asyncio.TimeoutError:
            continue
    logger.info("care worker stopped")


def start_worker(
    service: CareService,
    *,
    tick_seconds: int = 15,
) -> tuple[asyncio.Task[None], asyncio.Event]:
    stop = asyncio.Event()
    task = asyncio.create_task(run_worker(service, tick_seconds=tick_seconds, stop=stop))
    return task, stop
