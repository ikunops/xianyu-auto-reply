"""日志保留自动清理任务。

功能：
1. 每天执行一次，按 xy_user_settings.log_retention_days 配置清理过期日志行
2. 配置为 0 表示永久保留（不清理）
3. 关键日志表设置下限（30 天），防止误配导致排查依据丢失
4. 每张表单独提交，单表失败不影响其他表
"""
from __future__ import annotations

import asyncio
import time
from datetime import timedelta

from loguru import logger
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from common.db.session import async_session_maker
from common.models.user_setting import UserSetting
from common.utils.time_utils import get_beijing_now_naive

SETTING_KEY = "log_retention_days"

# 默认保留天数（配置缺失时使用）
DEFAULT_RETENTION_DAYS = 30

# 关键日志的下限保护：即使用户配了小值，也至少留这么久
_CRITICAL_FLOOR_DAYS = 30
_CRITICAL_TABLES = {
    "xy_publish_logs": "发布日志",
    "xy_auto_reply_message_logs": "消息日志",
    "xy_risk_control_logs": "风控日志",
    "xy_db_backup_log": "备份日志",
}

# 可清理的日志表（表名 -> 展示名）
_PURGEABLE_TABLES = {
    "xy_account_login_logs": "账号登录日志",
    "xy_auto_reply_message_logs": "消息日志",
    "xy_db_backup_log": "备份日志",
    "xy_listing_monitor_logs": "商品监控日志",
    "xy_publish_logs": "发布日志",
    "xy_risk_control_logs": "风控日志",
    "xy_scheduled_api_cookie_renew_log": "COOKIES刷新日志",
    "xy_scheduled_close_notice_log": "关闭通知日志",
    "xy_scheduled_cookies_refresh_log": "Cookie刷新日志",
    "xy_scheduled_login_renew_log": "登录续期日志",
    "xy_scheduled_polish_log": "擦亮日志",
    "xy_scheduled_rate_log": "限流日志",
    "xy_scheduled_red_flower_log": "红花日志",
    "xy_scheduled_redelivery_log": "补发货日志",
    "xy_system_logs": "系统日志",
}

# 各表的时间列名（不一致，逐个声明）
_TIME_COLUMNS = {
    "xy_account_login_logs": "created_at",
    "xy_auto_reply_message_logs": "created_at",
    "xy_db_backup_log": "created_at",
    "xy_listing_monitor_logs": "created_at",
    "xy_publish_logs": "created_at",
    "xy_risk_control_logs": "created_at",
    "xy_scheduled_api_cookie_renew_log": "created_at",
    "xy_scheduled_close_notice_log": "created_at",
    "xy_scheduled_cookies_refresh_log": "created_at",
    "xy_scheduled_login_renew_log": "created_at",
    "xy_scheduled_polish_log": "created_at",
    "xy_scheduled_rate_log": "created_at",
    "xy_scheduled_red_flower_log": "created_at",
    "xy_scheduled_redelivery_log": "created_at",
    "xy_system_logs": "created_at",
}


class LogRetentionTaskService:
    """日志保留清理任务"""

    task_name = "日志保留清理"
    # 每天执行一次
    interval_seconds = 24 * 60 * 60

    def __init__(self):
        self._lock = asyncio.Lock()

    async def get_retention_days(self, session: AsyncSession) -> int:
        """读取保留天数配置，缺失或非法时用默认值。"""
        try:
            stmt = select(UserSetting).where(UserSetting.key == SETTING_KEY).limit(1)
            row = (await session.execute(stmt)).scalars().first()
            if row and row.value is not None:
                days = int(str(row.value).strip())
                return max(0, days)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"【{self.task_name}】读取保留天数失败，使用默认值: {exc}")
        return DEFAULT_RETENTION_DAYS

    async def execute(self) -> dict:
        """执行一次清理，返回各表删除行数。"""
        if self._lock.locked():
            logger.info(f"【{self.task_name}】已有清理在执行，跳过")
            return {}
        async with self._lock:
            return await self._run_cleanup()

    async def _run_cleanup(self) -> dict:
        start = time.monotonic()
        deleted_map: dict[str, int] = {}

        async with async_session_maker() as session:
            days = await self.get_retention_days(session)

        if days <= 0:
            logger.info(f"【{self.task_name}】保留天数=0，永久保留，跳过清理")
            return deleted_map

        logger.info(f"【{self.task_name}】开始清理，保留 {days} 天")

        async with async_session_maker() as session:
            for table, label in _PURGEABLE_TABLES.items():
                col = _TIME_COLUMNS.get(table)
                if not col:
                    continue

                effective_days = days
                if table in _CRITICAL_TABLES:
                    effective_days = max(days, _CRITICAL_FLOOR_DAYS)

                cutoff = get_beijing_now_naive() - timedelta(days=effective_days)
                try:
                    # 表可能不存在（精简版删过表），先判存在
                    exists = (await session.execute(
                        text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:n")
                        if await self._is_sqlite(session) else
                        text("SELECT 1 FROM information_schema.TABLES "
                             "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:n")
                    , {"n": table})).first()
                    if not exists:
                        continue

                    result = await session.execute(
                        text(f'DELETE FROM "{table}" WHERE "{col}" < :cutoff'),
                        {"cutoff": cutoff},
                    )
                    await session.commit()
                    n = int(result.rowcount or 0)
                    if n:
                        deleted_map[table] = n
                        logger.info(
                            f"【{self.task_name}】{label}({table}) 清理 {n} 行"
                            f"（保留 {effective_days} 天）"
                        )
                except Exception as exc:  # noqa: BLE001
                    await session.rollback()
                    logger.warning(f"【{self.task_name}】清理 {table} 失败: {exc}")

        duration = int((time.monotonic() - start) * 1000)
        total = sum(deleted_map.values())
        logger.info(
            f"【{self.task_name}】清理完成，共删除 {total} 行，"
            f"涉及 {len(deleted_map)} 张表，耗时 {duration} ms"
        )
        return deleted_map

    @staticmethod
    async def _is_sqlite(session: AsyncSession) -> bool:
        try:
            from common.core.config import get_settings
            return bool(getattr(get_settings(), "is_sqlite", False))
        except Exception:
            return True


log_retention_task_service = LogRetentionTaskService()
