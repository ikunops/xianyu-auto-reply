"""
批量发布续跑服务

服务重启后扫描 xy_publish_batches 里 status='running' 的批次，
按批次清单继续执行未完成的部分（幂等：已成功的素材会由发布逻辑跳过）。
"""
from __future__ import annotations

import asyncio

from loguru import logger


async def resume_unfinished_batches() -> None:
    """启动时续跑未完成的批量发布批次。"""
    from common.db.session import async_session_maker
    from app.services.publish_batch_status_service import PublishBatchPersistence

    try:
        async with async_session_maker() as session:
            batches = await PublishBatchPersistence.list_running(session)
    except Exception as exc:
        logger.warning(f"[批次续跑] 扫描失败: {exc}")
        return

    if not batches:
        logger.info("[批次续跑] 无未完成批次")
        return

    logger.info(f"[批次续跑] 发现 {len(batches)} 个未完成批次，开始续跑")

    # 延迟几秒等应用完全就绪（数据库连接、地址服务等）
    await asyncio.sleep(15)

    from app.api.routes.product_publish import _run_batch_publish_background

    for b in batches:
        try:
            logger.info(
                f"[批次续跑] 恢复批次 {b['batch_id']}: "
                f"账号={b['account_ids']} 素材数={len(b['material_ids'])}"
            )
            await _run_batch_publish_background(
                user_id=b["user_id"],
                account_ids=b["account_ids"],
                materials=[],           # 素材通过 account_material_map 传，这里不重复查
                batch_id=b["batch_id"],
                batch_size=b["batch_size"],
                rest_seconds=b["rest_seconds"],
                item_interval_seconds=b["item_interval_seconds"],
                account_material_map=b["account_material_map"] or None,
            )
        except Exception as exc:
            logger.error(f"[批次续跑] 批次 {b['batch_id']} 续跑失败: {exc}")
