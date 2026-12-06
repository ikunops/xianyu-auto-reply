"""
批量发布状态缓存服务

功能：
1. 维护批量发布任务的账号顺序和素材数量
2. 缓存每个账号自动获取商品的同步状态
3. 为批量发布状态接口提供内存快照查询
"""
from __future__ import annotations

import asyncio
import time
from copy import deepcopy
from typing import Any


class PublishBatchPersistence:
    """批次任务持久化（重启后可续跑）。

    内存缓存服务（PublishBatchStatusService）负责进度快照，但进程重启就丢；
    这里把「批次要发哪些素材、当前发到第几条」落到数据库，重启后能接着发。
    """

    @staticmethod
    async def ensure_table(session) -> None:
        from sqlalchemy import text
        await session.execute(text(
            "CREATE TABLE IF NOT EXISTS xy_publish_batches ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " batch_id VARCHAR(40) NOT NULL UNIQUE,"
            " user_id INTEGER NOT NULL DEFAULT 1,"
            " account_ids TEXT NOT NULL DEFAULT '',"
            " material_ids TEXT NOT NULL DEFAULT '',"
            " cursor_index INTEGER NOT NULL DEFAULT 0,"
            " batch_size INTEGER NOT NULL DEFAULT 0,"
            " rest_seconds INTEGER NOT NULL DEFAULT 0,"
            " item_interval_seconds INTEGER NOT NULL DEFAULT 0,"
            " account_material_map TEXT NOT NULL DEFAULT '',"
            " status VARCHAR(20) NOT NULL DEFAULT 'running',"
            " created_at DATETIME DEFAULT CURRENT_TIMESTAMP,"
            " updated_at DATETIME DEFAULT CURRENT_TIMESTAMP"
            ")"
        ))
        await session.commit()

    @staticmethod
    async def save_batch(session, batch_id, user_id, account_ids, material_ids,
                         batch_size=0, rest_seconds=0, item_interval_seconds=0,
                         account_material_map=None) -> None:
        import json as _json
        from sqlalchemy import text
        await PublishBatchPersistence.ensure_table(session)
        await session.execute(text(
            "INSERT OR REPLACE INTO xy_publish_batches "
            "(batch_id, user_id, account_ids, material_ids, batch_size, rest_seconds, "
            " item_interval_seconds, account_material_map, status, cursor_index) "
            "VALUES (:bid, :uid, :acc, :mat, :bs, :rs, :iis, :amm, 'running', 0)"
        ), {
            "bid": batch_id, "uid": user_id,
            "acc": ",".join(str(a) for a in account_ids),
            "mat": ",".join(str(m) for m in material_ids),
            "bs": int(batch_size or 0), "rs": int(rest_seconds or 0),
            "iis": int(item_interval_seconds or 0),
            "amm": _json.dumps(account_material_map or {}, ensure_ascii=False),
        })
        await session.commit()

    @staticmethod
    async def mark_done(session, batch_id, status="done") -> None:
        from sqlalchemy import text
        await session.execute(text(
            "UPDATE xy_publish_batches SET status=:st, updated_at=CURRENT_TIMESTAMP WHERE batch_id=:bid"
        ), {"st": status, "bid": batch_id})
        await session.commit()

    @staticmethod
    async def list_running(session) -> list:
        from sqlalchemy import text
        await PublishBatchPersistence.ensure_table(session)
        rows = (await session.execute(text(
            "SELECT batch_id, user_id, account_ids, material_ids, batch_size, rest_seconds, "
            "       item_interval_seconds, account_material_map, cursor_index "
            "FROM xy_publish_batches WHERE status='running' ORDER BY id"
        ))).all()
        import json as _json
        out = []
        for r in rows:
            out.append({
                "batch_id": r[0], "user_id": int(r[1] or 1),
                "account_ids": [x for x in str(r[2] or "").split(",") if x],
                "material_ids": [int(x) for x in str(r[3] or "").split(",") if x.strip().isdigit()],
                "batch_size": int(r[4] or 0), "rest_seconds": int(r[5] or 0),
                "item_interval_seconds": int(r[6] or 0),
                "account_material_map": _json.loads(r[7] or "{}"),
                "cursor_index": int(r[8] or 0),
            })
        return out


class PublishBatchStatusService:
    """批量发布任务的内存状态缓存服务"""

    _lock = asyncio.Lock()
    _cache: dict[str, dict[str, Any]] = {}
    _ttl_seconds = 24 * 60 * 60

    @classmethod
    async def init_batch(
        cls,
        batch_id: str,
        account_ids: list[str],
        material_count: int,
        batch_size: int = 0,
        rest_seconds: int = 0,
        item_interval_seconds: int = 0,
        account_expected: dict[str, int] | None = None,
    ) -> None:
        unique_account_ids = list(dict.fromkeys(account_ids))
        _exp = account_expected or {}
        accounts = {
            account_id: {
                "account_id": account_id,
                "material_count": _exp.get(account_id, material_count),
                "sync_status": "pending",
                "sync_message": "等待该账号发布完成后自动获取商品",
                "sync_total_count": 0,
                "sync_saved_count": 0,
            }
            for account_id in unique_account_ids
        }
        async with cls._lock:
            cls._cleanup_locked()
            cls._cache[batch_id] = {
                "account_order": unique_account_ids,
                "material_count": material_count,
                "accounts": accounts,
                "last_access": time.time(),
                # 批次节奏参数与开始时间（供前端展示预计总时长/下条倒计时）
                "started_at": time.time(),
                "batch_size": int(batch_size or 0),
                "rest_seconds": int(rest_seconds or 0),
                "item_interval_seconds": int(item_interval_seconds or 0),
            }

    @classmethod
    async def mark_wait(cls, batch_id: str, seconds: int, reason: str = "item") -> None:
        """记录下一次发布开始时刻（单条间隔/批间冷却打点）"""
        async with cls._lock:
            snap = cls._cache.get(batch_id)
            if snap is not None:
                snap["next_wait_seconds"] = int(seconds)
                snap["wait_started_at"] = time.time()
                snap["wait_reason"] = reason

    @classmethod
    async def mark_account_sync_running(cls, batch_id: str, account_id: str) -> None:
        await cls._update_account(batch_id, account_id, sync_status="running", sync_message="正在自动获取该账号商品")

    @classmethod
    async def mark_account_sync_skipped(cls, batch_id: str, account_id: str, message: str) -> None:
        await cls._update_account(batch_id, account_id, sync_status="skipped", sync_message=message)

    @classmethod
    async def mark_account_sync_result(
        cls,
        batch_id: str,
        account_id: str,
        status: str,
        message: str,
        total_count: int = 0,
        saved_count: int = 0,
    ) -> None:
        await cls._update_account(
            batch_id,
            account_id,
            sync_status=status,
            sync_message=message,
            sync_total_count=total_count,
            sync_saved_count=saved_count,
        )

    @classmethod
    async def get_batch_snapshot(cls, batch_id: str) -> dict[str, Any] | None:
        async with cls._lock:
            cls._cleanup_locked()
            record = cls._cache.get(batch_id)
            if not record:
                return None
            record["last_access"] = time.time()
            return deepcopy(record)

    @classmethod
    async def clear_batch(cls, batch_id: str) -> None:
        async with cls._lock:
            cls._cache.pop(batch_id, None)

    @classmethod
    async def mark_batch_done(cls, batch_id: str) -> None:
        """批次执行结束（成功/异常均调用）：不再视为进行中，用于并行提交的账号占用校验"""
        async with cls._lock:
            snap = cls._cache.get(batch_id)
            if snap is not None:
                snap["done"] = True

    @classmethod
    async def list_active_batches(cls) -> list[dict[str, Any]]:
        """列出所有未完成（未 mark_batch_done）的批次快照。

        供前端在换设备/清缓存后仍能看到正在跑的批次（不再只依赖 sessionStorage）。
        """
        async with cls._lock:
            cls._cleanup_locked()
            out = []
            for bid, rec in cls._cache.items():
                if rec.get("done"):
                    continue
                out.append({
                    "batch_id": bid,
                    "account_order": list(rec.get("account_order") or []),
                    "started_at": rec.get("started_at"),
                    "material_count": rec.get("material_count") or 0,
                    "item_interval_seconds": rec.get("item_interval_seconds") or 0,
                })
            out.sort(key=lambda x: x.get("started_at") or 0, reverse=True)
            return out

    @classmethod
    async def running_accounts(cls) -> set:
        """仍在进行中（未 done）的批次占用的账号集合"""
        async with cls._lock:
            cls._cleanup_locked()
            out: set = set()
            for rec in cls._cache.values():
                if not rec.get("done"):
                    out.update(rec.get("account_order") or [])
            return out

    @classmethod
    async def _update_account(cls, batch_id: str, account_id: str, **kwargs: Any) -> None:
        async with cls._lock:
            cls._cleanup_locked()
            record = cls._cache.get(batch_id)
            if not record:
                record = {
                    "account_order": [],
                    "material_count": 0,
                    "accounts": {},
                    "last_access": time.time(),
                }
                cls._cache[batch_id] = record
            if account_id not in record["accounts"]:
                if account_id not in record["account_order"]:
                    record["account_order"].append(account_id)
                record["accounts"][account_id] = {
                    "account_id": account_id,
                    "material_count": record.get("material_count", 0),
                    "sync_status": "pending",
                    "sync_message": "等待该账号发布完成后自动获取商品",
                    "sync_total_count": 0,
                    "sync_saved_count": 0,
                }
            record["accounts"][account_id].update(kwargs)
            record["last_access"] = time.time()

    @classmethod
    def _cleanup_locked(cls) -> None:
        now = time.time()
        expired_batch_ids = [
            batch_id
            for batch_id, record in cls._cache.items()
            if now - float(record.get("last_access") or 0) > cls._ttl_seconds
        ]
        for batch_id in expired_batch_ids:
            cls._cache.pop(batch_id, None)
