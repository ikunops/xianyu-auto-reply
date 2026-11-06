"""系统偏好设置接口。

当前支持：
- 日志保留天数（log_retention_days）：0=永久保留，>0=保留 N 天
  由 scheduler 的 log_retention_task 每日清理

存储：xy_user_settings（key/value），与余额等设置同表。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api import deps
from common.models.user import User
from common.models.user_setting import UserSetting

router = APIRouter(tags=["系统偏好设置"])

LOG_RETENTION_KEY = "log_retention_days"
DEFAULT_LOG_RETENTION_DAYS = 30
MAX_LOG_RETENTION_DAYS = 3650


class LogRetentionPayload(BaseModel):
    days: int = Field(..., ge=0, le=MAX_LOG_RETENTION_DAYS, description="保留天数，0=永久")


@router.get("/system-preferences/log-retention")
async def get_log_retention(
    _: User = Depends(deps.get_current_admin_user),
    session=Depends(deps.get_db_session),
) -> dict:
    """读取日志保留天数。"""
    try:
        stmt = select(UserSetting).where(UserSetting.key == LOG_RETENTION_KEY).limit(1)
        row = (await session.execute(stmt)).scalars().first()
        days = DEFAULT_LOG_RETENTION_DAYS
        if row and row.value is not None:
            try:
                days = max(0, min(int(str(row.value).strip()), MAX_LOG_RETENTION_DAYS))
            except (TypeError, ValueError):
                pass
        return {"success": True, "data": {"days": days, "default": DEFAULT_LOG_RETENTION_DAYS}}
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "message": f"读取失败: {exc}", "data": {"days": DEFAULT_LOG_RETENTION_DAYS}}


@router.put("/system-preferences/log-retention")
async def update_log_retention(
    payload: LogRetentionPayload,
    _: User = Depends(deps.get_current_admin_user),
    session=Depends(deps.get_db_session),
) -> dict:
    """保存日志保留天数。"""
    try:
        stmt = select(UserSetting).where(UserSetting.key == LOG_RETENTION_KEY).limit(1)
        row = (await session.execute(stmt)).scalars().first()
        if row:
            row.value = str(payload.days)
        else:
            session.add(UserSetting(
                user_id=1,
                key=LOG_RETENTION_KEY,
                value=str(payload.days),
                description="日志保留天数，0 表示永久保留",
            ))
        await session.commit()
        return {"success": True, "data": {"days": payload.days}, "message": "已保存"}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        return {"success": False, "message": f"保存失败: {exc}"}
