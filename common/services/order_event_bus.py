"""订单事件总线（进程内）。

用于把「订单状态变化」实时推送到前端订单页。
刻意做成最小实现：只保存活跃 WS 连接，广播时逐个 send_json。

限制：进程内单例，多 worker 部署时仅本进程写入的事件可见。
lite 版 backend-web 单进程运行，满足需求；如未来多 worker，
应换成 Redis pub/sub。
"""
from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger


class OrderEventBus:
    def __init__(self) -> None:
        self._connections: set[Any] = set()
        self._lock = asyncio.Lock()

    async def register(self, ws: Any) -> None:
        async with self._lock:
            self._connections.add(ws)

    async def unregister(self, ws: Any) -> None:
        async with self._lock:
            self._connections.discard(ws)

    @property
    def connection_count(self) -> int:
        return len(self._connections)

    async def broadcast(self, event: dict) -> None:
        """向所有订阅者广播事件；发送失败的连接自动剔除。"""
        if not self._connections:
            return
        dead: list[Any] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(event)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._connections.discard(ws)
            logger.debug(f"[订单事件] 剔除 {len(dead)} 个失效连接")


order_event_bus = OrderEventBus()


async def notify_order_changed(order_no: str, event_type: str = "order_updated", extra: dict | None = None) -> None:
    """订单变化通知（供业务代码调用，失败不抛异常）。"""
    payload = {"event": event_type, "order_no": order_no}
    if extra:
        payload.update(extra)
    try:
        await order_event_bus.broadcast(payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[订单事件] 广播失败 order={order_no}: {exc}")
