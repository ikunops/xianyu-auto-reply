"""订单状态实时推送 WebSocket。

前端订单页订阅后，任何订单状态变化（发货完成、确认发货、小红花、评价）
都会收到一条轻量事件，前端据此刷新列表。

事件格式：
    {"event": "order_updated", "order_no": "5127..."}
"""
from __future__ import annotations

from fastapi import APIRouter, Query, WebSocket
from loguru import logger

from app.api.routes.chat_new_ws import _authenticate_ws_user
from common.services.order_event_bus import order_event_bus

router = APIRouter(tags=["订单实时推送"])

WS_CLOSE_UNAUTHORIZED = 4401


@router.websocket("/orders/ws")
async def orders_websocket(websocket: WebSocket, token: str | None = Query(default=None)):
    """订单状态变更订阅（需登录）。"""
    await websocket.accept()

    user = await _authenticate_ws_user(token)
    if user is None:
        logger.warning("订单 WS 鉴权失败：token 无效或缺失")
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
        return

    await order_event_bus.register(websocket)
    logger.info(f"订单实时推送已连接（用户 {user.id}，当前 {order_event_bus.connection_count} 个连接）")

    try:
        while True:
            # 只用于保活：客户端发 ping，服务端回 pong
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_text("pong")
    except Exception:  # noqa: BLE001
        pass
    finally:
        await order_event_bus.unregister(websocket)
        logger.info(f"订单实时推送已断开（当前 {order_event_bus.connection_count} 个连接）")
