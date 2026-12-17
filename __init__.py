"""AI 前沿速递 - 入口。"""

from __future__ import annotations

from .plugin import plugin  # noqa: F401
from . import router  # noqa: F401
from . import commands  # noqa: F401
from . import service


@plugin.mount_init_method()
async def _start_daily() -> None:
    service.start_loop()
    plugin.logger.info("[ai_daily] AI 前沿速递后台任务已启动")


@plugin.mount_cleanup_method()
async def _stop_daily() -> None:
    await service.stop_loop()
    plugin.logger.info("[ai_daily] AI 前沿速递后台任务已停止")


__all__ = ["plugin"]
