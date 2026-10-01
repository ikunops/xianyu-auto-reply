# -*- coding: utf-8 -*-
"""SQLite 版 KV 存储 + 分布式锁（个人版，替代 Redis）。

与 common/db/redis_client.py 的公开 API 一一对应：
- SqliteKVClient: get / set(key, value, ex=) / setex / delete / exists / pipeline / ping / close
- SqliteDistributedLock: acquire(blocking, timeout) / release / extend / is_locked
- DEFAULT_EXPIRE / LOCK_PREFIX 常量与 Redis 版一致

跨进程安全性：三进程（后端/调度器/websocket）共享同一 SQLite 文件（WAL），
锁的抢占用单条 upsert（ON CONFLICT ... WHERE expires_at < now）完成，原子性由
SQLite 写事务保证；busy_timeout=8000 处理写并发排队。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Optional

import aiosqlite
from loguru import logger

from common.core.config import get_settings

settings = get_settings()

DEFAULT_EXPIRE = 60
LOCK_PREFIX = "lock:delivery:"

_conn: Optional[aiosqlite.Connection] = None
_init_lock = asyncio.Lock()


async def _get_conn() -> aiosqlite.Connection:
    """进程内单例连接（懒建表）。"""
    global _conn
    async with _init_lock:
        if _conn is None:
            import os
            path = settings.sqlite_path
            if path:
                os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
            _conn = await aiosqlite.connect(path, timeout=30)
            await _conn.execute("PRAGMA journal_mode=WAL")
            await _conn.execute("PRAGMA busy_timeout=8000")
            await _conn.execute("PRAGMA synchronous=NORMAL")
            await _conn.execute(
                "CREATE TABLE IF NOT EXISTS app_kv ("
                " key TEXT PRIMARY KEY, value TEXT NOT NULL, expires_at REAL)"
            )
            await _conn.execute(
                "CREATE TABLE IF NOT EXISTS app_locks ("
                " name TEXT PRIMARY KEY, holder TEXT NOT NULL, expires_at REAL NOT NULL)"
            )
            await _conn.commit()
            logger.info(f"SQLite KV/锁 存储就绪: {path}")
    return _conn


def _now() -> float:
    return time.time()


class SqliteKVClient:
    """redis.asyncio.Redis 的最小兼容子集（get/set/setex/delete/exists/pipeline/ping/close）。"""

    async def get(self, key: str):
        conn = await _get_conn()
        cur = await conn.execute(
            "SELECT value FROM app_kv WHERE key = ? AND (expires_at IS NULL OR expires_at > ?)",
            (str(key), _now()),
        )
        row = await cur.fetchone()
        await cur.close()
        return row[0] if row else None

    async def set(self, key: str, value, ex: Optional[int] = None, **_kw):
        conn = await _get_conn()
        expires = _now() + int(ex) if ex else None
        await conn.execute(
            "INSERT INTO app_kv (key, value, expires_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires_at = excluded.expires_at",
            (str(key), str(value), expires),
        )
        await conn.commit()
        return True

    async def setex(self, key: str, ttl: int, value):
        return await self.set(key, value, ex=ttl)

    async def delete(self, *keys):
        conn = await _get_conn()
        await conn.executemany("DELETE FROM app_kv WHERE key = ?", [(str(k),) for k in keys])
        await conn.commit()
        return len(keys)

    async def exists(self, key: str) -> bool:
        conn = await _get_conn()
        cur = await conn.execute(
            "SELECT 1 FROM app_kv WHERE key = ? AND (expires_at IS NULL OR expires_at > ?)",
            (str(key), _now()),
        )
        row = await cur.fetchone()
        await cur.close()
        return row is not None

    def pipeline(self) -> "SqlitePipeline":
        return SqlitePipeline()

    async def ping(self) -> bool:
        return True

    async def close(self):
        pass


class SqlitePipeline:
    """最小 pipeline：收集 get/set/setex/delete，execute 顺序执行并按序返回结果。"""

    def __init__(self):
        self._ops = []

    def get(self, key):
        self._ops.append(('get', key))
        return self

    def set(self, key, value, ex: Optional[int] = None):
        self._ops.append(('set', key, value, ex))
        return self

    setex = set

    def delete(self, *keys):
        self._ops.append(('delete', keys))
        return self

    async def execute(self):
        conn = await _get_conn()
        results = []
        for op in self._ops:
            if op[0] == 'get':
                cur = await conn.execute(
                    "SELECT value FROM app_kv WHERE key = ? AND (expires_at IS NULL OR expires_at > ?)",
                    (str(op[1]), _now()),
                )
                row = await cur.fetchone()
                await cur.close()
                results.append(row[0] if row else None)
            elif op[0] == 'set':
                _, key, value, ex = op
                expires = _now() + int(ex) if ex else None
                await conn.execute(
                    "INSERT INTO app_kv (key, value, expires_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires_at = excluded.expires_at",
                    (str(key), str(value), expires),
                )
                results.append(True)
            elif op[0] == 'delete':
                await conn.executemany("DELETE FROM app_kv WHERE key = ?",
                                       [(str(k),) for k in op[1]])
                results.append(len(op[1]))
        await conn.commit()
        self._ops = []
        return results


class SqliteDistributedLock:
    """与 Redis 版 DistributedLock 语义一致的 SQLite 实现。"""

    DEFAULT_EXPIRE = 60
    LOCK_PREFIX = "lock:delivery:"

    def __init__(self, lock_name: str, expire: int = DEFAULT_EXPIRE, holder_info: str = ""):
        self.lock_name = lock_name
        self.lock_key = f"{self.LOCK_PREFIX}{lock_name}"
        self.expire = expire
        self.holder_info = holder_info or ""
        self.lock_value = str(uuid.uuid4())
        self._locked = False

    async def acquire(self, blocking: bool = True, timeout: float = 10.0) -> bool:
        if blocking:
            start = asyncio.get_event_loop().time()
            while True:
                if await self._try_acquire():
                    return True
                elapsed = asyncio.get_event_loop().time() - start
                if elapsed >= timeout:
                    logger.warning(f"获取锁超时: {self.lock_key}, 等待时间: {elapsed:.2f}s")
                    return False
                await asyncio.sleep(0.1)
        return await self._try_acquire()

    async def _try_acquire(self) -> bool:
        conn = await _get_conn()
        now = _now()
        cur = await conn.execute(
            "INSERT INTO app_locks (name, holder, expires_at) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET holder = excluded.holder, expires_at = excluded.expires_at "
            "WHERE app_locks.expires_at < ?",
            (self.lock_key, self.lock_value, now + self.expire, now),
        )
        await conn.commit()
        acquired = (cur.rowcount or 0) > 0
        await cur.close()
        if acquired:
            self._locked = True
        return acquired

    async def release(self) -> bool:
        conn = await _get_conn()
        cur = await conn.execute(
            "DELETE FROM app_locks WHERE name = ? AND holder = ?",
            (self.lock_key, self.lock_value),
        )
        await conn.commit()
        released = (cur.rowcount or 0) > 0
        await cur.close()
        self._locked = False
        return released

    async def extend(self, additional_time: int = None) -> bool:
        add = additional_time or self.expire
        conn = await _get_conn()
        now = _now()
        cur = await conn.execute(
            "UPDATE app_locks SET expires_at = MAX(expires_at, ?) + ? "
            "WHERE name = ? AND holder = ?",
            (now, add, self.lock_key, self.lock_value),
        )
        await conn.commit()
        ok = (cur.rowcount or 0) > 0
        await cur.close()
        return ok

    @property
    def is_locked(self) -> bool:
        return self._locked
