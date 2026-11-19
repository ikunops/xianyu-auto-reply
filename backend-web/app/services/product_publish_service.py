"""
商品发布业务逻辑服务

功能：
1. 素材库 CRUD（创建/查询/更新/删除商品模板）
2. 提供素材字典转换工具，供发布执行链路复用
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models.product_material import ProductMaterial
from common.models.publish_log import PublishLog
from common.models.xy_catalog_item import XYCatalogItem


# ==================== 素材库服务 ====================

from common.utils.time_utils import safe_isoformat


def _coerce_stock(raw) -> int:
    """把前端传来的库存规整成 1~999999 的整数，非法值回落到默认 9999。"""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 9999
    return max(1, min(999999, value))
class ProductMaterialService:
    """商品素材库 CRUD 服务"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def _build_source_map(self, material_ids: list[int]) -> dict[int, list[dict]]:
        """一次查出这批素材的网盘来源（目录 / 分享链接 / 提取码 / 链接状态）。

        xy_material_sources 是「网盘目录 → 分享链接 → 卡券」这条链路的落点。
        正常一条素材只有一个来源；历史脏数据里存在一素材多来源，故按主来源优先排序。
        """
        from sqlalchemy import text

        ids = [int(m) for m in material_ids if m]
        if not ids:
            return {}
        rows = (await self.session.execute(text(
            "SELECT material_id, source_type, source_path, share_url, extract_code, "
            "link_status, last_check_at, is_primary FROM xy_material_sources "
            "WHERE material_id IN (%s) ORDER BY is_primary DESC, id ASC" % ",".join(str(m) for m in ids)
        ))).all()
        out: dict[int, list[dict]] = {}
        for r in rows:
            out.setdefault(int(r[0]), []).append({
                "source_type": r[1] or "",
                "source_path": r[2] or "",
                "share_url": r[3] or "",
                "extract_code": r[4] or "",
                "link_status": r[5] or "",
                # raw SQL 读出的 last_check_at：MySQL 返回 datetime，SQLite 返回 str。
                # 统一处理，避免 .isoformat() 在 str 上抛属性错误（实测导致素材列表整页 500）。
                "last_check_at": (
                    r[6].isoformat() if hasattr(r[6], "isoformat")
                    else (str(r[6]) if r[6] else None)
                ),
                "is_primary": bool(r[7]),
            })
        return out

    async def _build_published_map(self, material_ids: list[int]) -> dict[int, list[str]]:
        """批量查询每条素材当前仍"在售"于哪些账号。

        不能只看发布日志的成功记录：商品可能在平台侧被删除/下架（账号被清空、
        违规删除、手动下架），此时本地 xy_catalog_items 也不再有记录，但历史
        发布日志仍是 success。以日志为准会让「该账号已上架」永久为真，与实际
        情况不符。

        判定链：PublishLog(success) → 取该素材在每个账号最近一次成功的 item_id
                → 该 item_id 必须仍存在于 xy_catalog_items（本地在售快照）
                → 且未标记下架（off_shelf_seen_at 为空）
        """
        if not material_ids:
            return {}

        # 1) 每个 (素材, 账号) 最近一次成功发布的 item_id
        latest_stmt = (
            select(
                PublishLog.material_id,
                PublishLog.account_id,
                func.max(PublishLog.item_id).label("item_id"),
            )
            .where(
                PublishLog.material_id.in_(material_ids),
                PublishLog.status == 'success',
                PublishLog.item_id.isnot(None),
                PublishLog.item_id != '',
            )
            .group_by(PublishLog.material_id, PublishLog.account_id)
        )
        latest_rows = (await self.session.execute(latest_stmt)).all()
        if not latest_rows:
            return {}

        # 2) 这些 item_id 里，哪些仍在本地商品表、且未被标记下架
        item_ids = [r.item_id for r in latest_rows]
        alive_stmt = (
            select(XYCatalogItem.item_id)
            .where(
                XYCatalogItem.item_id.in_(item_ids),
                XYCatalogItem.off_shelf_seen_at.is_(None),
            )
            .distinct()
        )
        alive_ids = {row[0] for row in (await self.session.execute(alive_stmt)).all()}

        result: dict[int, list[str]] = {}
        for row in latest_rows:
            if row.material_id is None:
                continue
            if row.item_id in alive_ids:
                result.setdefault(row.material_id, []).append(row.account_id)
        return result


    async def create(self, user_id: int, data: dict) -> ProductMaterial:
        """创建素材"""
        title = data.get("title")
        description = data.get("description")
        if not title or not description:
            raise ValueError("标题(title)和描述(description)为必填字段")
        material = ProductMaterial(
            user_id=user_id,
            title=title,
            description=description,
            price=float(data["price"]),
            original_price=float(data["original_price"]) if data.get("original_price") else None,
            category=data.get("category"),
            images=data.get("images", []),
            delivery_method=data.get("delivery_method", "pickup"),
            postage=float(data.get("postage", 0)),
            address=data.get("address"),
            brand=data.get("brand"),
            condition=data.get("condition", "全新"),
            remark=data.get("remark"),
            group_key=data.get("group_key"),
            stock=_coerce_stock(data.get("stock")),
            spec_name=(data.get("spec_name") or "份数"),
            spec_value=(data.get("spec_value") or "1份"),
        )
        self.session.add(material)
        await self.session.commit()
        await self.session.refresh(material)
        return material

    async def list_materials(
        self, user_id: int = None, page: int = 1, page_size: int = 20,
        title: str = None, category: str = None, condition: str = None,
    ) -> Dict[str, Any]:
        """分页查询素材列表
        
        Args:
            user_id: 用户ID，为None时查询全部（管理员场景）
            title: 标题模糊搜索
            category: 分类筛选
            condition: 成色筛选
        """
        page = max(page, 1)
        page_size = page_size if page_size in (10, 20, 50, 100, 500, 1000) else 20

        base_cond = []
        if user_id is not None:
            base_cond.append(ProductMaterial.user_id == user_id)
        if title:
            base_cond.append(ProductMaterial.title.ilike(f"%{title}%"))
        if category:
            base_cond.append(ProductMaterial.category == category)
        if condition:
            base_cond.append(ProductMaterial.condition == condition)

        count_stmt = (
            select(func.count())
            .select_from(ProductMaterial)
            .where(*base_cond)
        )
        total = (await self.session.execute(count_stmt)).scalar() or 0

        stmt = (
            select(ProductMaterial)
            .where(*base_cond)
            .order_by(desc(ProductMaterial.created_at))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = (await self.session.execute(stmt)).scalars().all()

        material_ids = [r.id for r in rows]
        pub_map = await self._build_published_map(material_ids)
        src_map = await self._build_source_map(material_ids)

        return {
            "list": [_material_to_dict(r, pub_map.get(r.id, []), src_map.get(r.id, [])) for r in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
        }

    async def get(self, material_id: int, user_id: int = None) -> Optional[ProductMaterial]:
        """查询单条素材
        
        Args:
            material_id: 素材ID
            user_id: 用户ID，为None时不限用户（管理员场景）
        """
        conds = [ProductMaterial.id == material_id]
        if user_id is not None:
            conds.append(ProductMaterial.user_id == user_id)
        stmt = select(ProductMaterial).where(*conds)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_by_ids(self, material_ids: List[int], user_id: int) -> List[ProductMaterial]:
        if not material_ids:
            return []
        unique_ids = list(dict.fromkeys(material_ids))
        stmt = select(ProductMaterial).where(
            ProductMaterial.user_id == user_id,
            ProductMaterial.id.in_(unique_ids),
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        material_map = {row.id: row for row in rows}
        return [material_map[mid] for mid in material_ids if mid in material_map]

    async def update(self, material_id: int, user_id: int = None, data: dict = None) -> Optional[ProductMaterial]:
        """更新素材（user_id=None时管理员可操作任意素材）"""
        data = data or {}
        material = await self.get(material_id, user_id)
        if not material:
            return None

        updatable = [
            "title", "description", "price", "original_price", "category",
            "images", "delivery_method", "postage", "address", "brand",
            "condition", "remark", "group_key",
            # 库存/规格：素材库编辑里填的值必须真正落库，否则发布器读到的永远是默认值
            "stock", "spec_name", "spec_value",
        ]
        for field in updatable:
            if field in data and data[field] is not None:
                value = data[field]
                if field in ("price", "original_price", "postage"):
                    value = float(value) if value else (None if field == "original_price" else 0)
                elif field == "stock":
                    value = _coerce_stock(value)
                setattr(material, field, value)

        await self.session.commit()
        await self.session.refresh(material)
        return material

    async def delete(self, material_id: int, user_id: int = None) -> bool:
        """删除素材（user_id=None时管理员可操作任意素材）"""
        material = await self.get(material_id, user_id)
        if not material:
            return False
        await self.session.delete(material)
        await self.session.commit()
        return True

    async def batch_delete(self, material_ids: List[int], user_id: int = None) -> int:
        """批量删除素材，返回实际删除数量
        
        Args:
            material_ids: 素材ID列表
            user_id: 用户ID，为None时管理员可操作任意素材
        """
        if not material_ids:
            return 0
        from sqlalchemy import delete as sa_delete
        conds = [ProductMaterial.id.in_(material_ids)]
        if user_id is not None:
            conds.append(ProductMaterial.user_id == user_id)
        stmt = sa_delete(ProductMaterial).where(*conds)
        result = await self.session.execute(stmt)
        await self.session.commit()
        return result.rowcount


# ==================== 工具函数 ====================

def _material_to_dict(m: ProductMaterial, published_accounts: list[str] = None,
                      sources: list[dict] = None) -> dict:
    """将素材模型转为字典"""
    return {
        "id": m.id,
        "user_id": m.user_id,
        "title": m.title,
        "description": m.description,
        "price": float(m.price) if m.price is not None else 0,
        "original_price": float(m.original_price) if m.original_price is not None else None,
        "category": m.category,
        "images": m.images or [],
        "stock": getattr(m, "stock", None) or 9999,
        "spec_name": getattr(m, "spec_name", None) or "份数",
        "spec_value": getattr(m, "spec_value", None) or "1份",
        "delivery_method": m.delivery_method,
        "postage": float(m.postage) if m.postage is not None else 0,
        "address": m.address,
        "brand": m.brand,
        "condition": m.condition,
        "remark": m.remark,
        "group_key": getattr(m, "group_key", None),
        "created_at": safe_isoformat(m.created_at),
        "updated_at": safe_isoformat(m.updated_at),
        "published_accounts": published_accounts or [],
        "sources": sources or [],
    }
