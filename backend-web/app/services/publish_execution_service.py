"""
商品发布执行与日志服务

功能：
1. 提供商品发布日志的创建、更新、分页查询
2. 提供单品发布与批量发布执行能力
3. 在发布前解析随机地址池，并记录地址来源到日志
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.paths import STATIC_ROOT
from app.services.publish_address_service import PublishAddressService
from app.services.publish_batch_status_service import PublishBatchStatusService
from app.services.item_service import ItemService
from common.models.publish_log import PublishLog
from common.models.xy_account import XYAccount
from common.services.item_stock_service import apply_stock_after_publish
from common.services.publish_execution_service import (
    _bind_material_card_after_publish,
    execute_single_publish,
)
from common.services.xianyu_publish_service import create_xianyu_publisher

_publish_semaphore: Optional[asyncio.Semaphore] = None


def _get_publish_semaphore() -> asyncio.Semaphore:
    """账号级发布并发闸门：限制同一时刻正在发布的账号数（跨批次共享）。

    XIANYU_MAX_PARALLEL_ACCOUNTS 环境变量可调，默认 3——
    上限过高会叠加内存（每账号一个 chromium ≈ 200-300MB）并增加风控暴露面。
    """
    global _publish_semaphore
    if _publish_semaphore is None:
        import os
        try:
            limit = max(1, int(os.environ.get("XIANYU_MAX_PARALLEL_ACCOUNTS", "3")))
        except ValueError:
            limit = 3
        _publish_semaphore = asyncio.Semaphore(limit)
    return _publish_semaphore


from common.utils.time_utils import safe_isoformat
class PublishLogService:
    """发布日志 CRUD 服务"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_log(
        self,
        user_id: int,
        account_id: str,
        title: str,
        description: str = None,
        price: str = None,
        material_id: int = None,
        batch_id: str = None,
        status: str = "pending",
        error_message: str = None,
        resolved_address_id: int = None,
        resolved_address_text: str = None,
        address_source: str = None,
    ) -> PublishLog:
        """创建发布日志条目"""
        log = PublishLog(
            user_id=user_id,
            account_id=account_id,
            title=title,
            description=description,
            price=price,
            material_id=material_id,
            batch_id=batch_id,
            status=status,
            error_message=str(error_message)[:1000] if error_message is not None else None,
            resolved_address_id=resolved_address_id,
            resolved_address_text=resolved_address_text,
            address_source=address_source,
        )
        self.session.add(log)
        await self.session.commit()
        await self.session.refresh(log)
        return log

    async def update_log(
        self,
        log_id: int,
        status: str,
        item_url: str = None,
        item_id: str = None,
        error_message: str = None,
    ) -> None:
        """更新发布日志状态"""
        stmt = select(PublishLog).where(PublishLog.id == log_id)
        log = (await self.session.execute(stmt)).scalar_one_or_none()
        if log:
            log.status = status
            if item_url is not None:
                log.item_url = item_url
            if item_id is not None:
                log.item_id = item_id
            if error_message is not None:
                log.error_message = str(error_message)[:1000]
            await self.session.commit()

    async def list_logs(
        self,
        user_id: int = None,
        page: int = 1,
        page_size: int = 20,
        account_id: str = None,
        status: str = None,
    ) -> Dict[str, Any]:
        """分页查询发布日志
        
        Args:
            user_id: 用户ID，为None时查询全部（管理员场景）
        """
        page = max(page, 1)
        page_size = page_size if page_size in (10, 20, 50, 100) else 20

        base_cond = []
        if user_id is not None:
            base_cond.append(PublishLog.user_id == user_id)
        if account_id:
            base_cond.append(PublishLog.account_id == account_id)
        if status:
            base_cond.append(PublishLog.status == status)

        count_stmt = select(func.count()).select_from(PublishLog).where(*base_cond)
        total = (await self.session.execute(count_stmt)).scalar() or 0

        stmt = (
            select(PublishLog)
            .where(*base_cond)
            .order_by(desc(PublishLog.created_at))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = (await self.session.execute(stmt)).scalars().all()

        return {
            "list": [_log_to_dict(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
        }


class PublishExecutorService:
    """商品发布执行服务"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def _get_account(self, account_id: str, user_id: int) -> Optional[XYAccount]:
        stmt = select(XYAccount).where(
            XYAccount.account_id == account_id,
            XYAccount.owner_id == user_id,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def _get_account_cookie(self, account_id: str, user_id: int) -> Optional[str]:
        """获取账号 Cookie 字符串（验证归属）"""
        account = await self._get_account(account_id, user_id)
        if not account:
            return None
        return account.cookie

    async def _get_account_map(self, account_ids: List[str], user_id: int) -> Dict[str, XYAccount]:
        """批量获取账号对象映射"""
        if not account_ids:
            return {}
        unique_ids = list(dict.fromkeys(account_ids))
        stmt = (
            select(XYAccount)
            .where(
                XYAccount.owner_id == user_id,
                XYAccount.account_id.in_(unique_ids),
            )
            .order_by(desc(XYAccount.id))
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        account_map: Dict[str, XYAccount] = {}
        for row in rows:
            if row.account_id not in account_map:
                account_map[row.account_id] = row
        return account_map

    async def _sync_account_items_after_publish(self, account_id: str, account: XYAccount, session: AsyncSession = None) -> Dict[str, Any]:
        item_svc = ItemService(session or self.session)
        try:
            sync_result = await item_svc.fetch_all_items_from_account(account=account)
            sync_status = "success" if sync_result.get("success") else "failed"
            sync_total_count = int(sync_result.get("total_count") or 0)
            sync_saved_count = int(sync_result.get("saved_count") or 0)
            if sync_status == "success":
                sync_message = f"已自动获取 {sync_total_count} 个商品，入库 {sync_saved_count} 个商品"
                logger.info(
                    f"账号 {account_id} 发布后自动获取商品完成：共 {sync_total_count} 件，保存 {sync_saved_count} 件"
                )
            else:
                sync_message = f"自动获取商品失败：{sync_result.get('message') or '未知错误'}"
                logger.warning(
                    f"账号 {account_id} 发布后自动获取商品失败，不影响后续发布：{sync_result.get('message', '未知错误')}"
                )
            return {
                "sync_status": sync_status,
                "sync_message": sync_message,
                "sync_total_count": sync_total_count,
                "sync_saved_count": sync_saved_count,
            }
        except Exception as sync_exc:
            logger.warning(
                f"账号 {account_id} 发布后自动获取商品异常，不影响后续发布：{sync_exc}"
            )
            return {
                "sync_status": "failed",
                "sync_message": f"自动获取商品异常：{sync_exc}",
                "sync_total_count": 0,
                "sync_saved_count": 0,
            }

    async def publish_single(
        self,
        user_id: int,
        account_id: str,
        item_data: dict,
    ) -> Dict[str, Any]:
        """单品发布"""
        return await execute_single_publish(
            session=self.session,
            user_id=user_id,
            account_id=account_id,
            item_data=item_data,
            static_root=STATIC_ROOT,
        )

    async def batch_publish(
        self,
        user_id: int,
        account_ids: List[str],
        materials: List[dict],
        batch_id: str = None,
        batch_size: int = 0,
        rest_seconds: int = 0,
        item_interval_seconds: int = 0,
        account_material_map: Dict[str, List[dict]] = None,
    ) -> Dict[str, Any]:
        """批量发布（多账号×多商品）

        2026-11-29 起账号级并行：每个账号一个独立协程 + 独立DB会话 + 独立浏览器实例，
        全局并发账号数由 XIANYU_MAX_PARALLEL_ACCOUNTS 控制（默认3，跨批次共享闸门）；
        账号内部仍逐条串行（保留单条间隔/批间冷却节奏，避免同账号并发发布触发风控）。
        不同批次可同时运行；同一账号同时只会出现在一个进行中的批次（提交时校验）。

        item_interval_seconds>0 时，每条发布完成后都等待该秒数（按条生效）。
        batch_size>0 时每发完 N 条额外休息 rest_seconds 秒。

        account_material_map（素材组模式）：{account_id: [material_dict, ...]}——
        每个账号只发布映射到的素材（每账号一个不同变体）。不传则保持旧的
        全账号 × 全素材 笛卡尔积。
        """
        if not batch_id:
            batch_id = str(uuid.uuid4())
        amap = account_material_map or {}
        if amap:
            total = sum(len(amap.get(a, [])) for a in account_ids)
        else:
            total = len(account_ids) * len(materials)
        logger.info(f"批量发布开始: batch_id={batch_id}, 账号数={len(account_ids)}, 商品数={total}")

        account_map = await self._get_account_map(account_ids, user_id)
        sem = _get_publish_semaphore()

        tasks = [
            asyncio.create_task(self._publish_account_batch(
                user_id=user_id,
                batch_id=batch_id,
                account_id=aid,
                account=account_map.get(aid),
                account_materials=(amap.get(aid, materials) if amap else materials),
                batch_size=batch_size,
                rest_seconds=rest_seconds,
                item_interval_seconds=item_interval_seconds,
                sem=sem,
            ))
            for aid in account_ids
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        success_count = failed_count = card_bound_count = 0
        log_ids: List[int] = []
        for aid, res in zip(account_ids, results):
            if isinstance(res, BaseException):
                logger.error(f"批量发布账号任务异常: batch_id={batch_id}, account={aid}: {res}")
                failed_count += 1
                continue
            success_count += res["success"]
            failed_count += res["failed"]
            card_bound_count += res["card_bound"]
            log_ids.extend(res["log_ids"])

        logger.info(f"批量发布结束: batch_id={batch_id}, 成功={success_count}, 失败={failed_count}")

        return {
            "success": True,
            "batch_id": batch_id,
            "total": total,
            "success_count": success_count,
            "failed_count": failed_count,
            "card_bound_count": card_bound_count,
            "log_ids": log_ids,
        }

    async def _publish_account_batch(
        self,
        user_id: int,
        batch_id: str,
        account_id: str,
        account,
        account_materials: List[dict],
        batch_size: int,
        rest_seconds: int,
        item_interval_seconds: int,
        sem: asyncio.Semaphore,
    ) -> Dict[str, Any]:
        """单账号发布协程：独立DB会话 + 独立浏览器实例；账号内逐条串行。"""
        from common.db.session import async_session_maker

        success_count = failed_count = card_bound_count = 0
        log_ids: List[int] = []

        async with async_session_maker() as session:
            log_svc = PublishLogService(session)
            address_svc = PublishAddressService(session)

            if not account or not (account.cookie or ""):
                await PublishBatchStatusService.mark_account_sync_skipped(
                    batch_id=batch_id,
                    account_id=account_id,
                    message="账号不存在或无权使用，未触发自动获取商品",
                )
                logger.warning(f"账号 {account_id} 不存在或无权使用，跳过")
                for material in account_materials:
                    log = await log_svc.create_log(
                        user_id=user_id,
                        account_id=account_id,
                        title=material.get("title", ""),
                        description=material.get("description", ""),
                        price=str(material.get("price", "")),
                        material_id=material.get("id"),
                        batch_id=batch_id,
                        status="failed",
                        error_message="账号不存在或无权使用",
                    )
                    log_ids.append(log.id)
                    failed_count += 1
                return {"success": 0, "failed": failed_count, "card_bound": 0, "log_ids": log_ids}

            cookies_str = account.cookie or ""
            account_success_count = 0
            queue_state = await address_svc.build_queue_state(account_id)

            async with sem:
                publisher = create_xianyu_publisher(static_root=STATIC_ROOT)
                try:
                    chunk_size = batch_size if batch_size and batch_size > 0 else len(account_materials)
                    rest_after = {
                        i for i in range(len(account_materials))
                        if (i + 1) % chunk_size == 0 and (i + 1) < len(account_materials)
                    }
                    _verify_blocked = False
                    for idx, material in enumerate(account_materials):
                        # 账号已被要求扫码认证：剩余素材不再尝试发布，直接记为同一原因
                        if _verify_blocked:
                            failed_count += 1
                            log = await log_svc.create_log(
                                user_id=user_id,
                                account_id=account_id,
                                title=material.get("title", ""),
                                description=material.get("description", ""),
                                price=str(material.get("price", "")),
                                material_id=material.get("id"),
                                batch_id=batch_id,
                                status="failed",
                                error_message="账号需手机扫码完成闲鱼认证，已跳过（待人工处理后重发）",
                            )
                            log_ids.append(log.id)
                            continue
                        try:
                            resolved_address = await address_svc.resolve_publish_address(account_id, material, queue_state)
                        except ValueError as address_error:
                            failed_count += 1
                            log = await log_svc.create_log(
                                user_id=user_id,
                                account_id=account_id,
                                title=material.get("title", ""),
                                description=material.get("description", ""),
                                price=str(material.get("price", "")),
                                material_id=material.get("id"),
                                batch_id=batch_id,
                                status="failed",
                                error_message=str(address_error),
                            )
                            log_ids.append(log.id)
                            continue

                        publish_material = resolved_address.apply_to_item_data(material)
                        log = await log_svc.create_log(
                            user_id=user_id,
                            account_id=account_id,
                            title=material.get("title", ""),
                            description=material.get("description", ""),
                            price=str(material.get("price", "")),
                            material_id=material.get("id"),
                            batch_id=batch_id,
                            status="publishing",
                            **resolved_address.to_log_fields(),
                        )
                        log_ids.append(log.id)

                        try:
                            reuse = idx > 0

                            async def _on_stage(stage: str, _log_id=log.id):
                                from sqlalchemy import update as _sa_update, func as _sa_func

                                await session.execute(
                                    _sa_update(PublishLog)
                                    .where(PublishLog.id == _log_id)
                                    .values(stage=stage, stage_at=_sa_func.now())
                                )
                                await session.commit()

                            result = await publisher.publish_item(
                                item_data=publish_material,
                                cookie_data={"cookie": cookies_str},
                                reuse_browser=reuse,
                                should_close=False,
                                on_stage=_on_stage,
                            )

                            if result.get("success"):
                                success_count += 1
                                account_success_count += 1
                                await log_svc.update_log(
                                    log_id=log.id,
                                    status="success",
                                    item_url=result.get("item_url"),
                                    item_id=result.get("item_id"),
                                )
                                bind_info = await _bind_material_card_after_publish(
                                    user_id=user_id,
                                    material_id=material.get("id"),
                                    item_id=result.get("item_id"),
                                )
                                card_bound_count += int(bind_info.get("card_bound") or 0)
                                if bind_info.get("card_bind_message"):
                                    logger.info(
                                        f"批量发布自动绑卡券 account={account_id} "
                                        f"material={material.get('id')} item={result.get('item_id')}: "
                                        f"{bind_info['card_bind_message']}"
                                    )
                                # 网页版发布页没有库存入口，鱼小铺账号在发布成功后用卖家接口补库存
                                try:
                                    stock_info = await apply_stock_after_publish(
                                        account_id=account_id,
                                        cookie=cookies_str,
                                        item_id=result.get("item_id"),
                                        stock=material.get("stock"),
                                        price=material.get("price"),
                                        owner_id=user_id,
                                    )
                                    if stock_info.get("stock_message"):
                                        logger.info(
                                            f"批量发布补设库存 account={account_id} "
                                            f"item={result.get('item_id')}: {stock_info['stock_message']}"
                                        )
                                except Exception as stock_exc:  # noqa: BLE001
                                    logger.warning(f"批量发布补设库存异常，不影响发布结果: {stock_exc}")
                                # 单条发布成功即刻同步首页商品：单条间隔很长时保证商品管理即时可见，
                                # 整批结束后的账号级全量同步仍保留作为兜底
                                try:
                                    _quick = await ItemService(session).fetch_all_items_from_account(
                                        account, page_size=20, max_pages=1, mark_off_shelf=False,
                                    )
                                    if _quick.get("success"):
                                        logger.info(
                                            f"批量发布单条后同步 account={account_id} item={result.get('item_id')}: "
                                            f"共{_quick.get('total_count')}件 入库{_quick.get('saved_count')}件"
                                        )
                                except Exception as quick_sync_exc:  # noqa: BLE001
                                    logger.warning(f"批量发布单条后同步异常，不影响发布结果: {quick_sync_exc}")
                            else:
                                failed_count += 1
                                if result.get("failure_reason") == "account_verify_required":
                                    _verify_blocked = True
                                    logger.error(
                                        f"账号 {account_id} 需手机扫码认证，本批次剩余素材将跳过"
                                    )
                                await log_svc.update_log(
                                    log_id=log.id,
                                    status="failed",
                                    error_message=result.get("message"),
                                )

                            # 注意按「本账号的素材数」判断是否等待（旧代码误用全量 materials 长度）
                            if idx < len(account_materials) - 1 and not _verify_blocked:
                                per_item_wait = max(3, int(item_interval_seconds or 0))
                                if per_item_wait > 3:
                                    logger.info(
                                        f"批量发布: account={account_id} 单条间隔等待 {per_item_wait}s "
                                        f"（已发 {idx + 1}/{len(account_materials)}）"
                                    )
                                try:
                                    from app.services.publish_batch_status_service import PublishBatchStatusService as _SVC
                                    if per_item_wait >= 5:
                                        await _SVC.mark_wait(batch_id, per_item_wait, "item")
                                except Exception:
                                    pass
                                await asyncio.sleep(per_item_wait)
                            if idx in rest_after and rest_seconds > 0:
                                try:
                                    from app.services.publish_batch_status_service import PublishBatchStatusService as _SVC
                                    await _SVC.mark_wait(batch_id, rest_seconds, "rest")
                                except Exception:
                                    pass
                                logger.info(
                                    f"批量发布: account={account_id} 已发 {idx + 1}/{len(account_materials)} 条，批间冷却 {rest_seconds}s"
                                )
                                await asyncio.sleep(rest_seconds)

                        except Exception as exc:
                            failed_count += 1
                            logger.error(f"批量发布单品异常: account={account_id}, title={material.get('title')}: {exc}")
                            await log_svc.update_log(log_id=log.id, status="failed", error_message=str(exc))

                finally:
                    await publisher.close()

            if account_success_count > 0 and account is not None:
                try:
                    await PublishBatchStatusService.mark_account_sync_running(
                        batch_id=batch_id,
                        account_id=account_id,
                    )
                    sync_info = await self._sync_account_items_after_publish(account_id=account_id, account=account, session=session)
                    await PublishBatchStatusService.mark_account_sync_result(
                        batch_id=batch_id,
                        account_id=account_id,
                        status=sync_info.get("sync_status", "failed"),
                        message=sync_info.get("sync_message") or "自动获取商品失败",
                        total_count=int(sync_info.get("sync_total_count") or 0),
                        saved_count=int(sync_info.get("sync_saved_count") or 0),
                    )
                except Exception as sync_exc:
                    await PublishBatchStatusService.mark_account_sync_result(
                        batch_id=batch_id,
                        account_id=account_id,
                        status="failed",
                        message=f"自动获取商品异常：{sync_exc}",
                    )
            else:
                await PublishBatchStatusService.mark_account_sync_skipped(
                    batch_id=batch_id,
                    account_id=account_id,
                    message="该账号没有发布成功的商品，未触发自动获取商品",
                )

            return {"success": success_count, "failed": failed_count, "card_bound": card_bound_count, "log_ids": log_ids}




def _log_to_dict(log: PublishLog) -> dict:
    """将发布日志模型转为字典"""
    return {
        "id": log.id,
        "user_id": log.user_id,
        "account_id": log.account_id,
        "title": log.title,
        "description": log.description,
        "price": log.price,
        "material_id": log.material_id,
        "batch_id": log.batch_id,
        "status": log.status,
        "item_url": log.item_url,
        "item_id": log.item_id,
        "error_message": log.error_message,
        "resolved_address_id": log.resolved_address_id,
        "resolved_address_text": log.resolved_address_text,
        "address_source": log.address_source,
        "created_at": safe_isoformat(log.created_at),
        "updated_at": safe_isoformat(log.updated_at),
    }
