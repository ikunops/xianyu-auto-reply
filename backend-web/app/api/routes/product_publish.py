"""
商品发布 API 路由

功能：
1. 素材库管理（CRUD）
2. 单品发布（触发 Playwright 自动化）
3. 批量发布（后台任务异步执行）
4. 发布日志查询（分页+过滤）
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import re
import time
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, File, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user, get_db_session
from app.services.product_publish_service import ProductMaterialService
from app.services.publish_batch_status_service import PublishBatchStatusService
from app.services.publish_execution_service import PublishExecutorService, PublishLogService
from common.models.user import User, UserRole
from common.utils.compliance_check import check_title_and_desc
from common.schemas.common import ApiResponse
from common.utils.local_image_upload import ImageUploadError, save_uploaded_image
from common.utils.time_utils import get_beijing_now_naive

def _is_admin(user: User) -> bool:
    """判断用户是否为管理员"""
    return user.role == UserRole.ADMIN

router = APIRouter(prefix="/product-publish", tags=["商品发布"])


# ==================== Pydantic 请求 / 响应模型 ====================

class MaterialCreateRequest(BaseModel):
    """创建素材请求"""
    title: str = Field(..., min_length=1, max_length=200, description="商品标题")
    description: str = Field(..., min_length=1, description="商品描述")
    price: float = Field(..., gt=0, description="售价")
    original_price: Optional[float] = Field(None, description="原价（划线价）")
    category: Optional[str] = Field(None, max_length=100, description="商品分类")
    images: List[str] = Field(default=[], description="图片URL列表（最多9张）")
    delivery_method: str = Field("pickup", description="发货方式：express/pickup")
    postage: float = Field(0, ge=0, description="邮费，0表示包邮")
    address: Optional[str] = Field(None, max_length=200, description="宝贝所在地")
    brand: Optional[str] = Field(None, max_length=100, description="品牌")
    condition: str = Field("全新", description="成色")
    remark: Optional[str] = Field(None, max_length=500, description="备注（内部使用）")
    group_key: Optional[str] = Field(None, max_length=64, description="素材组标识（同组=同一卡券的变体）")
    stock: int = Field(9999, ge=1, le=999999, description="库存（上架数量）")
    spec_name: Optional[str] = Field("份数", max_length=32, description="规格名（闲鱼库存需挂在规格上）")
    spec_value: Optional[str] = Field("1份", max_length=64, description="规格值")


class MaterialUpdateRequest(BaseModel):
    """更新素材请求（所有字段均可选）"""
    title: Optional[str] = Field(None, max_length=200)
    description: Optional[str] = None
    price: Optional[float] = Field(None, gt=0)
    original_price: Optional[float] = None
    category: Optional[str] = None
    images: Optional[List[str]] = None
    delivery_method: Optional[str] = None
    postage: Optional[float] = Field(None, ge=0)
    address: Optional[str] = None
    brand: Optional[str] = None
    condition: Optional[str] = None
    remark: Optional[str] = None
    stock: Optional[int] = Field(None, ge=1, le=999999, description="库存（上架数量）")
    spec_name: Optional[str] = Field(None, max_length=32)
    spec_value: Optional[str] = Field(None, max_length=64)
    group_key: Optional[str] = Field(None, max_length=64)


class PublishSingleRequest(BaseModel):
    """单品发布请求"""
    account_id: str = Field(..., description="闲鱼账号ID（cookie_id）")
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(...)
    price: float = Field(..., gt=0)
    original_price: Optional[float] = None
    category: Optional[str] = Field(None, description="商品分类")
    images: List[str] = Field(..., min_length=1, description="图片本地路径列表（至少1张）")
    address: Optional[str] = None
    delivery_method: str = Field("pickup", description="发货方式：express/pickup")
    postage: float = Field(0, ge=0, description="邮费，0表示包邮")
    brand: Optional[str] = Field(None, description="品牌")
    condition: str = Field("全新", description="成色")
    material_id: Optional[int] = Field(
        None, description="素材ID（从素材库导入时带上；带上才会在发布成功后自动绑定该素材的卡券）"
    )
    stock: Optional[int] = Field(
        None, ge=1, le=999999,
        description="库存（上架数量）；不传则按 material_id 回查素材库。仅鱼小铺账号能真正生效",
    )
    spec_name: Optional[str] = Field(None, max_length=32, description="规格名（暂未使用，随素材库一并透传）")
    spec_value: Optional[str] = Field(None, max_length=64, description="规格值（暂未使用，随素材库一并透传）")


class BatchPublishRequest(BaseModel):
    """批量发布请求"""
    account_ids: List[str] = Field(..., min_length=1, description="账号ID列表")
    material_ids: List[int] = Field(..., min_length=1, description="素材ID列表")
    batch_size: int = Field(0, ge=0, description="每批发布条数，0=不分批")
    rest_seconds: int = Field(0, ge=0, description="批间冷却秒数（每发满一批后休息）")
    item_interval_seconds: int = Field(0, ge=0, description="单条间隔秒数（每条发布完成后等待，按条生效）")
    publish_mode: str = Field("auto", description="已废弃：后端自动按组去重分配")
    account_material_map: Optional[Dict[str, List[int]]] = Field(
        None, description="可选的手动分配覆盖；不传则后端自动按组去重+轮流分配"
    )


# ==================== 素材库接口 ====================

@router.post("/materials", response_model=ApiResponse)
async def create_material(
    req: MaterialCreateRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """创建商品素材（保存前做违规词校验，命中阻断级直接拒收）"""
    payload = req.model_dump()
    verdict = check_title_and_desc(payload.get("title"), payload.get("description"))
    if not verdict["ok"]:
        detail = "；".join(
            "%s含「%s」：%s" % (h["field"], h["word"], h["reason"]) for h in verdict["block"]
        )
        return ApiResponse(success=False, message="文案校验未通过：" + detail)
    svc = ProductMaterialService(session)
    material = await svc.create(current_user.id, payload)
    return ApiResponse(success=True, message="素材创建成功", data={"id": material.id})


@router.get("/materials", response_model=ApiResponse)
async def list_materials(
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, description="每页条数"),
    title: str = Query(None, description="标题模糊搜索"),
    category: str = Query(None, description="分类筛选"),
    condition: str = Query(None, description="成色筛选"),
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """分页查询素材列表（管理员可查看所有用户的素材）"""
    svc = ProductMaterialService(session)
    # 管理员查看全部，普通用户只看自己的
    query_user_id = None if _is_admin(current_user) else current_user.id
    data = await svc.list_materials(
        query_user_id, page=page, page_size=page_size,
        title=title, category=category, condition=condition,
    )
    # 管理员场景：批量补充用户名
    if _is_admin(current_user) and data.get("list"):
        from sqlalchemy import select
        user_ids = list({m["user_id"] for m in data["list"]})
        stmt = select(User.id, User.username).where(User.id.in_(user_ids))
        rows = (await session.execute(stmt)).all()
        name_map = {r.id: r.username for r in rows}
        for m in data["list"]:
            m["username"] = name_map.get(m["user_id"], "未知用户")
    return ApiResponse(success=True, message="查询成功", data=data)


class GenerateGroupRequest(BaseModel):
    """从卡券内容生成组变体（每种皮=一套模板渲染的图+标题+价格）"""
    card_ids: List[int] = Field(..., min_length=1, description="卡券ID列表（每张卡各生成一组变体）")
    variants: List[dict] = Field(
        ..., min_length=1, max_length=9,
        description='变体皮配置：{"template": "f2", "price": 4.9, "title_suffix": "尾缀", "remark": "备注"}',
    )


@router.get("/materials/group/{group_key}/preview", response_model=ApiResponse)
async def preview_group_assign(
    group_key: str,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """素材组分配预览：组内变体 × 全部账号的在售/发布状态 + 默认分配建议

    在售判定用商品目录（下架后可安全复用变体），发布记录仅作展示。
    默认分配：每账号取一个「未在售」变体，优先取从未发布过的；不够分返回 shortage。
    """
    from sqlalchemy import select, func
    from common.models.product_material import ProductMaterial as M
    from common.models.xy_catalog_item import XYCatalogItem
    from common.models.xy_account import XYAccount

    query_user_id = None if _is_admin(current_user) else current_user.id

    # 组内变体
    stmt = select(M).where(M.group_key == group_key)
    if query_user_id is not None:
        stmt = stmt.where(M.user_id == query_user_id)
    variants = (await session.execute(stmt.order_by(M.id))).scalars().all()
    if not variants:
        return ApiResponse(success=False, message=f"组 {group_key} 不存在或没有素材")
    variant_ids = [m.id for m in variants]

    # 全部账号（本人名下）
    acc_stmt = select(XYAccount).order_by(XYAccount.id)
    accounts = (await session.execute(acc_stmt)).scalars().all()

    # 在售矩阵：catalog_items(列account_id=account_pk) JOIN xy_accounts 拿账号字符串ID，
    # 商品目录不记 material_id，用标题精确匹配变体标题判定“该账号在售该变体”
    titles = [m.title for m in variants]
    onsale_rows = (
        await session.execute(
            select(XYAccount.account_id, XYCatalogItem.title)
            .join(XYAccount, XYAccount.id == XYCatalogItem.account_pk)
            .where(XYCatalogItem.title.in_(titles))
        )
    ).all()
    onsale = {(r[0], r[1]) for r in onsale_rows}

    # 发布记录矩阵（辅助展示）
    from common.models.publish_log import PublishLog
    pub_rows = (
        await session.execute(
            select(PublishLog.account_id, PublishLog.title)
            .where(
                PublishLog.title.in_(titles),
                PublishLog.status == "success",
            )
        )
    ).all()
    published = {(r.account_id, r.title) for r in pub_rows}

    acc_list = [
        {
            "account_id": a.account_id,
            "account_name": (a.display_name or a.account_id),
        }
        for a in accounts
    ]
    variants_out = [
        {
            "id": m.id,
            "title": m.title,
            "price": float(m.price) if m.price is not None else 0,
            "images": m.images or [],
            "remark": m.remark,
        }
        for m in variants
    ]

    # 在售/发布状态矩阵 + 默认分配
    matrix = {}
    used_variants = set()
    for a in acc_list:
        aid = a["account_id"]
        row = {}
        for v in variants_out:
            row[str(v["id"])] = {
                "onsale": (aid, v["title"]) in onsale,
                "published": (aid, v["title"]) in published,
            }
        matrix[aid] = row

    assignment = {}
    for a in acc_list:
        aid = a["account_id"]
        pick = None
        # 优先：未在售 且 未发布过
        for v in variants_out:
            if str(v["id"]) not in used_variants and not matrix[aid][str(v["id"])]["onsale"] \
                    and not matrix[aid][str(v["id"])]["published"]:
                pick = v["id"]
                break
        # 次选：未在售（发过但已下架，可复用）
        if pick is None:
            for v in variants_out:
                if str(v["id"]) not in used_variants and not matrix[aid][str(v["id"])]["onsale"]:
                    pick = v["id"]
                    break
        if pick is not None:
            used_variants.add(str(pick))
            assignment[aid] = pick

    shortage = len(acc_list) - len(assignment)
    return ApiResponse(success=True, message="查询成功", data={
        "group_key": group_key,
        "variants": variants_out,
        "accounts": acc_list,
        "matrix": matrix,
        "assignment": {k: {"material_id": v,
                            "material_title": next((x["title"] for x in variants_out if x["id"] == v), "")}
                       for k, v in assignment.items()},
        "shortage": max(shortage, 0),
    })


TPL_DIR = "/app/data/material-templates"
_IMG_DIR = "/app/static/course-images"

_TPL_LABELS = {
    "f": "F 斜切拼色", "f2": "F2 红火", "f3": "F3 放射", "f4": "F4 黑金",
    "a": "A 玄青鎏金", "b": "B 网盘清单", "c": "C 卡通贴纸", "d": "D 笔记手账", "e": "E 杂志极简",
}
_COMPLEX_TPLS = {"a", "b", "c", "d", "e"}


def _parse_card_slots(card_text: str, card_name: str) -> dict:
    """从卡券文案解析模板槽位（课程主词/数量/单位/胶囊钩子）"""
    text = card_text or ""
    name = re.sub(r"^自动发货[-—]?", "", card_name or "").strip()
    name = re.sub(r"^【[^】]*】\s*", "", name).strip()
    name = re.sub(r"20\d{2}", "", name).strip()

    num, unit = "", "套"
    best = 0
    for pat, u in [(r"(\d+)\s*章节", "章节"), (r"共\s*(\d+)\s*节", "节"), (r"(\d+)\s*节[,，\s]", "节"),
                   (r"(\d+)\s*套", "套"), (r"(\d+)\s*集", "集"), (r"(\d+)\s*课", "课")]:
        for mm in re.finditer(pat, text):
            v = int(mm.group(1))
            if v > best:
                best, num, unit = v, str(v), u
    if not num:
        num, unit = "全", "套"

    # 胶囊钩子：从文案里抓数字+关键词（题数/课/章节）
    pills = []
    for pm in re.finditer(r"([\u4e00-\u9fa5A-Za-z]{1,8})\s*(\d{2,4})\s*题", text):
        pills.append(f"{pm.group(2)}题")
    pills = list(dict.fromkeys(pills))
    while len(pills) < 3:
        pills.append(["全套资料", "高清完整", "长期有效"][len(pills) % 3])

    burst_n = num
    zh_m = re.search(r"([\u4e00-\u9fa5]{2,})", name)
    pfx_m = re.match(r"([A-Za-z0-9]+)", name)
    if pfx_m and zh_m and name.startswith(pfx_m.group(1)):
        title_main = (pfx_m.group(1) + zh_m.group(1)[:2])[:6]
    elif zh_m:
        title_main = zh_m.group(1)[:5]
    else:
        title_main = (name[:5] or "精品课程")
    return {
        "BADGE": name[:14],
        "TITLE": title_main,
        "NUM": num,
        "UNIT": unit,
        "PILLS": pills,
        "PILL1": pills[0] if len(pills) > 0 else "全套资料",
        "PILL2": pills[1] if len(pills) > 1 else "高清完整",
        "PILL3": pills[2] if len(pills) > 2 else "长期有效",
        "SUBLINK": _pan_phrase(_detect_pans(text), "sub_link"),
        "BURST_N": burst_n,
        "BURST_U": f"{unit}打包" if unit else "套打包",
        "EXTRA": "",
    }


def _parse_resource_lines(text: str) -> list[str]:
    """从卡券文案提取资源清单名称（逐条"1. xx 链接"与模块"01-04  xx"两种格式）"""
    lines = []
    for raw in (text or "").splitlines():
        ln = raw.strip()
        if not ln:
            continue
        m = re.match(r"^\d+[.、．]\s*(.+?)\s{2,}https?://", ln)
        if m:
            lines.append(m.group(1).strip())
            continue
        m = re.match(r"^(?:\d+[-~]\d+|\d+)[.、．]?\s{2,}([\u4e00-\u9fa5A-Za-z].*?)\s*$", ln)
        if m and "http" not in ln:
            lines.append(m.group(1).strip())
            continue
        m = re.match(r"^\d+[.、．]\s*([\u4e00-\u9fa5A-Za-z].*?)(?:\s+https?://.*)?$", ln)
        if m and "http" not in ln.split(m.group(1))[-1][:12]:
            name = m.group(1).strip()
            if name and len(name) > 3 and not name.startswith(("您的", "请用", "虚拟")):
                lines.append(name)
    seen, out = set(), []
    for n in lines:
        if n not in seen and 4 < len(n) < 60:
            seen.add(n)
            out.append(n)
    return out


_FILLER_ROWS = ["高清课程视频", "配套课件讲义", "课程目录清单", "专属转存链接",
                "售后答疑指导", "多端随时观看", "永久保存不过期", "长期有效可回看",
                "名师实战讲解", "重点标注笔记", "案例实操演示", "学习交流群"]


def _klabel_of(name: str) -> tuple[str, str]:
    """按名称判断行类型图标：题/课件→t(pdf 类)，视频/课→v，其余→v"""
    if "题" in name or "课件" in name or "讲义" in name or "PDF" in name.upper():
        return "t", "题本" if "题" in name else "资料"
    return "v", "视频"


_URL_RE = re.compile(r"https?://\S+")
_PRICE_NOISE = re.compile(r"(提取码|密码|pwd)[:：]?\s*\w+", re.IGNORECASE)


def _build_material_description(card_name: str, raw_text: str, slots: dict, loops_hint: str = "") -> str:
    """从卡券发货原文提取课程信息，生成买家视角的商品介绍（绝不含链接）。

    卡券正文是"发给买家的发货内容"（网盘链接 + 转存说明），不能直接当商品描述——
    否则商品页等于白送资料。这里只取有信息量的事实（节数/容量/课程名/内容要点），
    拼成描述；链接、提取码、转存话术全部剔除。
    """
    text = raw_text or ""
    # 去链接、提取码
    text = _URL_RE.sub("", text)
    text = _PRICE_NOISE.sub("", text)

    title = re.sub(r"^自动发货[-—]?", "", (card_name or "")).strip()

    # 节数/容量等事实
    specs: list[str] = []
    for pat, label in (
        (r"(\d{1,4})\s*节", "节视频"),
        (r"(\d{1,4})\s*个?项目", "个实战项目"),
        (r"(\d{1,4})\s*个?文件", "个文件"),
        (r"约?\s*([\d.]+\s*(?:GB|G|MB))", "（约 {v}）"),
    ):
        m = re.search(pat, text)
        if m:
            v = m.group(1)
            specs.append(label.format(v=v) if "{v}" in label else (v + label))

    # 内容要点：取正文里较长的中文描述行（去掉转存话术/标题重复）
    skip_kw = ("请用", "转存", "链接", "网盘", "APP或浏览器", "联系我", "建议都", "任一链接", "一致")
    points: list[str] = []
    for line in text.split("\n"):
        ln = re.sub(r"^[-—\s]+|[-—\s]+$", "", line).strip()
        if len(ln) < 8 or len(ln) > 120:
            continue
        if any(k in ln for k in skip_kw):
            continue
        if title and (ln in title or title in ln):
            continue
        if not re.search(r"[\u4e00-\u9fa5]", ln):
            continue
        points.append(ln)
    # 去重保序
    seen = set()
    uniq = []
    for p in points:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    points = uniq[:6]

    num = slots.get("NUM") or ""
    unit = slots.get("UNIT") or "套"

    lines: list[str] = [title]
    if specs:
        lines.append("【课程规格】" + " / ".join(specs))
    if points:
        lines.append("【课程内容】")
        lines.extend("· " + p for p in points[:6])
    else:
        # 兜底：卡券正文只有链接时，按卡名关键词给贴题卖点（不编造具体数字）
        t = title
        if re.search(r"K8s|Kubernetes|容器|CI/CD|DevOps", t, re.I):
            lines.append("【课程内容】")
            lines.append("· 容器编排与集群部署全套实操")
            lines.append("· 持续集成/交付流水线落地")
            lines.append("· 生产环境故障排查思路与案例")
        elif re.search(r"达梦|金仓|openGauss|OceanBase|TDSQL|TiDB|GBase|GaussDB|国产数据库|信创", t, re.I):
            lines.append("【课程内容】")
            lines.append("· 国产数据库体系架构与安装配置")
            lines.append("· 集群部署、备份恢复与日常运维")
            lines.append("· 主备/读写分离等生产实战场景")
        elif re.search(r"SQL|数据库|DBA|MySQL|Oracle|Redis", t, re.I):
            lines.append("【课程内容】")
            lines.append("· 数据库核心原理与实操演练")
            lines.append("· 性能优化与高可用方案")
            lines.append("· 典型业务场景案例讲解")
        elif re.search(r"AI|大模型|LLM|算法|机器学习|智能运维|SRE|运维", t, re.I):
            lines.append("【课程内容】")
            lines.append("· 核心原理到实战落地完整路径")
            lines.append("· 真实业务场景案例与工具链")
            lines.append("· 配套课件与可复用模板")
        elif re.search(r"公考|行测|申论|面试|事业单位|教师|考研|高中|初中|小学", t):
            lines.append("【课程内容】")
            lines.append("· 考点精讲与专项突破")
            lines.append("· 真题解析与答题技巧")
            lines.append("· 配套讲义笔记，可直接打印使用")
        else:
            lines.append("【课程内容】")
            lines.append("· 体系化讲解，从基础到实战逐步深入")
            lines.append("· 配套课件与练习素材，学完即用")
            lines.append("· 内容完整，适合自学与技能提升")
    lines.append("【交付方式】拍下后自动发送" + _pan_label(_detect_pans(raw_text)) + "转存链接，复制到浏览器或网盘APP转存即可观看，长期有效")
    lines.append("【说明】虚拟资料，售出不退；内容以实际转存为准")
    return "\n".join(lines)[:1500]


def _build_complex_slots(template: str, name: str, text: str, num: str, unit: str, pills: list[str]) -> dict:
    """A-E 模板槽位构造：全部字段保证有值，资源行不足用通用行补齐"""
    # 去掉「自动发货-」这类平台前缀，避免主标题出现「自动发货 体系梳理好了」
    name = re.sub(r"^自动发货[-—\s]*", "", (name or "")).strip() or name
    main = _main_word(name, 6.0)
    n_res = int(num) if num.isdigit() else 12
    res_lines = _parse_resource_lines(text)

    def filled_rows(count, extra_tag="全套"):
        out = list(res_lines[:count])
        i = 0
        while len(out) < count:
            out.append(_FILLER_ROWS[i % len(_FILLER_ROWS)])
            i += 1
        return out[:count]

    if template == "a":
        rows = filled_rows(11)
        arows = []
        for i, nm in enumerate(rows):
            k, kl = _klabel_of(nm)
            arows.append({"k": k, "klabel": kl, "name": nm, "tag": ["高清完整", "系统课程", "专项讲解", "配套资料"][i % 4]})
        p1 = pills[0] if pills else "全套"
        p1n = pills[0][-3:] if pills and pills[0][-3:].isdigit() else "HD"
        stats_list = [
            {"n": num, "u": (unit or "套"), "t": "资料总数"},
            {"n": p1n, "u": "", "t": p1},
            {"n": "5", "u": "大", "t": "知识模块"},
            {"n": "24", "u": "h", "t": "随时观看"},
        ]
        return {
            "badge": "限时 · 完整版", "kicker": "体系化课程 · 全流程覆盖",
            "t_gold": _smart_cut(main, 5.0), "t_white": "全套资料包",
            "bignum": num, "unit": " " + (unit or "套"),
            "tail": _pick_copy(name, text, "a_tail") or "一次拿全",
            "sub1": f"共 <b>{num}{unit}</b> 完整内容 · 高清 · 可回放",
            "sub2": "拍下自动秒发，" + _pan_phrase(_detect_pans(text)) + "即可长期观看",
            "panel_title": name[:20], "panel_meta": (f"{num} 项 · 全套直发" if num.isdigit() else "全套直发 · 拍下全给"),
            "A_FOOT": _pan_phrase(_detect_pans(text), "foot"),
        }, {"stats": stats_list, "arows": arows}

    if template == "b":
        rows = filled_rows(15)
        brows = []
        for nm in rows:
            k, _kl = _klabel_of(nm)
            brows.append({"k": k, "klabel": k.upper() if k != "dir" else "DIR", "name": nm, "sz": "高清全套"})
        return {
            "h1": f'{_smart_cut(main, 8.0)}<span class="hl">全套</span>资料包<br>课程+资料 一次到位',
            "sub": f'共 <b>{num}{unit}</b>｜{_pan_phrase(_detect_pans(text))}<b>全年有效</b>｜拍下自动秒发',
            "cnt_n": num, "cnt_t": (unit or "套") + "资料",
            "crumb": name[:14], "meta": (f"{num} 项 · 全套" if num.isdigit() else "全套 · 一次到位"),
            "more": f"… 拍下全部可见",
        }, {"brows": brows}

    if template == "c":
        rows = filled_rows(9)
        cls_cycle = ["", "b", "g", "", "p", "b", "g", "", "p"]
        em_cycle = ["课", "图", "讲", "海", "课", "言", "方", "速", "数"]
        crows = []
        for i, nm in enumerate(rows):
            crows.append({"clsx": (" " + cls_cycle[i]) if cls_cycle[i] else "",
                          "em": em_cycle[i], "name": nm, "cnt": "高清完整"})
        chips = [("y", f"📚 {num}{unit}"), ("b", "🔷 高清"), ("p", "🧠 系统"),
                 ("g", "📈 更新"), ("", "⚡ 秒发")]
        return {
            "badge": "2027 · 精选课程",
            "h1": f"{_smart_cut(main, 6.0)}全套",
            "h1s": f"共 {num}{unit} {_pick_copy(name, text, 'b_h1s') or '一次拿全'}",
            "sub1": f'内容 <b>{num}{unit}</b> · 高清完整 · {_pan_phrase(_detect_pans(text))}',
            "sub2": "拍下秒发，转存到自己网盘就能用",
            "card_t": f"📦 资料清单（{num}{unit}）", "card_m": "拍下全给",
            "tip": "虚拟资料 · 售出不退<br>链接长期有效 慢慢看",
        }, {"chips": [{"clsx": (" " + k) if k else "", "txt": tx} for k, tx in chips],
            "crows": crows}

    if template == "d":
        rows = filled_rows(8)
        drows = [{"name": nm, "cat": "全套"} for nm in rows]
        return {
            "date": (f"精选课程 · NO.{num} 整理笔记" if num.isdigit() else "精选课程 · 全套整理笔记"),
            "h1": (lambda _c: f'{_smart_cut(main, 6.0)} <span class="hl">{_c[0]}</span><br><span class="hl2">{_c[1]}</span>')(
                _pick_copy(name, text, "d_h1") or ("内容全整理", "拿来就能用")),
            "sub": f'共 <b>{num}{unit}</b> · 高清完整 · {_pan_phrase(_detect_pans(text))}<br>拍下自动发链接，转存到自己盘就能用',
            "sticky_big": _pick_copy(name, text, "d_sticky") or "把内容用上",
            "sticky_body": "转存到自己盘<br>就不会丢",
            "annot": "还有内容 拍下全给",
            "note_title": "资料清单", "note_en": "CHECK LIST",
            "more": f"…… 其余内容已打包，拍下全部可见",
            "foot": "<b>拍下自动发链接</b>，复制到浏览器打开转存即可<br>虚拟资料 · 拍前想好 · 售出不退，链接长期有效慢慢看",
        }, {"drows": drows}

    if template == "e":
        rows = filled_rows(8)
        # 对仗主标题按资源类型选，避免数据库课出现「题海千里」这类考公话术
        pairs = _pick_copy(name, text, "e_pairs") or [("内容齐全", "随时可用")]
        h1a, h1b = pairs[int(num) % len(pairs)] if num.isdigit() else pairs[0]
        erows = []
        for i, nm in enumerate(rows):
            erows.append({"no": f"{i + 1:02d}", "name": nm, "cat": "高清"})
        return {
            "meta_l": 'COURSE <span class="dot">●</span> FULL PACK', "meta_r": "精选资料 · 实战篇",
            "bignum": num, "tag": f"{name[:16]}",
            "h1a": h1a, "h1b": h1b,
            "sub": (f'共 <b>{num}{unit}</b> · 高清完整 · {_pan_phrase(_detect_pans(text))}<br>全套 <b>{num}{unit}</b>，拍下即发链接，转存长期可用'
                    if num.isdigit() else
                    f'共 <b>{num}{unit}</b> · 高清完整 · {_pan_phrase(_detect_pans(text))}<br>全套打包，拍下即发链接，转存长期可用'),
            "band": f'其余内容 <i>已打包</i> · 拍下全部可见',
            "band_en": (f"{num} ITEMS IN TOTAL" if num.isdigit() else "ALL ITEMS IN TOTAL"),
            "note": _pan_phrase(_detect_pans(text), "note"),
        }, {"erows": erows}

    return {}, {}


def _expand_loops(html: str, loops: dict) -> str:
    """展开模板里的 <!--LOOP:name-->...<!--/LOOP--> 块"""
    def repl(m):
        items = loops.get(m.group(1)) or []
        out = []
        for it in items:
            seg = m.group(2)
            for k, v in it.items():
                seg = seg.replace("{{.%s}}" % k, str(v))
            out.append(seg)
        return "".join(out)
    return re.sub(r"<!--LOOP:(\w+)-->(.*?)<!--/LOOP-->", repl, html, flags=re.S)


def _visual_len(text: str) -> float:
    """按显示宽度估算长度：中文=1，英文/数字=0.55（避免英文被过度截断）"""
    n = 0.0
    for ch in (text or ""):
        n += 0.55 if ord(ch) < 128 else 1.0
    return n


def _smart_cut(text: str, max_visual: float) -> str:
    """按显示宽度截断，不切断英文单词"""
    text = text or ""
    out = ""
    for ch in text:
        add = 0.55 if ord(ch) < 128 else 1.0
        if _visual_len(out) + add > max_visual:
            break
        out += ch
    return out.strip()


def _main_word(name: str, max_visual: float = 6.0) -> str:
    """提取主词：英文品牌整词保留，不足再接中文，总宽不超 max_visual"""
    name = re.sub(r"^自动发货[-—\s]*", "", (name or "")).strip() or (name or "")
    pfx = re.match(r"([A-Za-z][A-Za-z0-9\.\-]*)", name)
    if pfx:
        word = pfx.group(1)
        if _visual_len(word) >= max_visual:
            # 品牌词本身就长（如 openGauss/Kubernetes）：整词保留，不截
            return word
        rest = name[len(word):]
        zh = re.search(r"([\u4e00-\u9fa5](?:[\u4e00-\u9fa5\u00b7\-\s]{0,1}[\u4e00-\u9fa5]){1,})", rest)
        if zh:
            room = max_visual - _visual_len(word)
            return (word + _smart_cut(zh.group(1), room)).strip()
        return word
    zh = re.search(r"([\u4e00-\u9fa5](?:[\u4e00-\u9fa5\u00b7\-\s]{0,1}[\u4e00-\u9fa5]){1,})", name)
    if zh:
        return _smart_cut(zh.group(1), max_visual)
    return _smart_cut(name, max_visual)


def _resource_kind(name: str, text: str) -> str:
    """判定资源类型：exam=考公考研等 / tech=IT技术认证 / career=职场技能 / general=通用"""
    t = ((name or "") + " " + (text or ""))
    if re.search(r"公考|行测|申论|事业单位|教师招聘|教资|考研|高考|中考|自考|职称|四六级|雅思|托福|考编|面试专项|押题|模考|真题|题库", t):
        return "exam"
    if re.search(r"数据库|达梦|金仓|openGauss|OceanBase|TDSQL|TiDB|GBase|GaussDB|K8s|Kubernetes|"
                 r"Docker|DevOps|CI/CD|Linux|运维|SRE|云计算|虚拟化|VMware|网络|安全|渗透|CTF|"
                 r"Java|Python|Go|Vue|前端|后端|算法|大模型|AI|LLM|MCP|架构|微服务|中间件|"
                 r"Oracle|MySQL|Redis|Nginx|Ansible|Jenkins|Prometheus|信创", t, re.I):
        return "tech"
    if re.search(r"Excel|PPT|Word|办公|设计|PS|剪辑|视频|运营|自媒体|电商|副业|写作|英语|沟通|管理|财务", t, re.I):
        return "career"
    return "general"


_COPY = {
    # E 模板：对仗主标题（h1a / h1b）
    "e_pairs": {
        "exam":    [("题海千里", "一步到位"), ("考点在手", "心里不慌"), ("一次学好", "全程不愁")],
        "tech":    [("体系完整", "实战落地"), ("技术在手", "从容应对"), ("一路学透", "步步为营")],
        "career":  [("技能在手", "游刃有余"), ("方法到位", "效率翻倍"), ("学会即用", "立竿见影")],
        "general": [("内容齐全", "随时可用"), ("一次到手", "省心省力"), ("成套整理", "拿来就用")],
    },
    # D 模板：主标题两段（hl / hl2），均为并列短语，不带「就差你…了」句式
    "d_h1": {
        "exam":    ("考点全整理", "刷完就上岸"),
        "tech":    ("体系梳理好", "原理吃透"),
        "career":  ("要点全整理", "拿来就能用"),
        "general": ("内容全整理", "拿来就能用"),
    },
    # D 模板：侧边标签
    "d_sticky": {
        "exam":    "把该背的背会",
        "tech":    "把原理吃透",
        "career":  "把方法学会",
        "general": "把内容用上",
    },
    # B 模板：副标题后缀
    "b_h1s": {
        "exam":    "再也不慌",
        "tech":    "逐层吃透",
        "career":  "学完能用",
        "general": "一次拿全",
    },
    # A 模板：尾部短语
    "a_tail": {
        "exam":    "一次拿全",
        "tech":    "体系完整",
        "career":  "拿来就用",
        "general": "一次拿全",
    },
}


def _pick_copy(name: str, text: str, key: str):
    """按资源类型取文案；缺失类型回退 general"""
    kind = _resource_kind(name, text)
    table = _COPY.get(key) or {}
    return table.get(kind) or table.get("general")


def _detect_pans(text: str) -> list:
    """识别文本里实际有哪几个网盘"""
    t = text or ""
    pans = []
    if "pan.quark.cn" in t or "夸克" in t:
        pans.append("quark")
    if "pan.baidu.com" in t or "百度网盘" in t:
        pans.append("baidu")
    if "aliyundrive" in t or "alipan.com" in t or "阿里云盘" in t:
        pans.append("ali")
    if "115.com" in t or "115网盘" in t:
        pans.append("115")
    if "cloud.189.cn" in t or "天翼云" in t:
        pans.append("189")
    return pans


def _pan_label(pans: list) -> str:
    """短名：夸克 / 百度 / 夸克+百度 …"""
    names = {"quark": "夸克", "baidu": "百度", "ali": "阿里", "115": "115", "189": "天翼云"}
    if not pans:
        return "网盘"
    return "+".join(names.get(p, p) for p in pans)


def _pan_phrase(pans: list, kind: str = "transfer") -> str:
    """按实际网盘生成措辞；单盘资源绝不出现其他盘的名字"""
    label = _pan_label(pans)
    multi = len(pans) > 1
    if kind == "instant":
        return label + "秒发"
    if kind == "foot":
        return label + "网盘 · 复制即存<br>全年可看 · 不限期"
    if kind == "sub_link":
        return "拍下自动秒发 · " + label + "转存 · 全年可看"
    if kind == "note":
        return label + "网盘转存 · 全年有效<br>虚拟资料 · 售出不退"
    if kind == "tagline":
        return label + "转存" + ("<span>双盘任选 更稳</span>" if multi else "<span>秒到自己的盘</span>")
    return label + "转存"


def _first_pan_url(text: str):
    """从卡券正文取第一个可截图的网盘链接（优先夸克，百度多需登录）"""
    t = text or ""
    m = re.search(r"https?://pan\.quark\.cn/s/[A-Za-z0-9]+", t)
    if m:
        return m.group(0)
    m = re.search(r"https?://pan\.baidu\.com/s/[A-Za-z0-9_\-]+", t)
    if m:
        return m.group(0)
    m = re.search(r"https?://(?:www\.)?(?:aliyundrive|alipan)\.com/s/[A-Za-z0-9]+", t)
    if m:
        return m.group(0)
    m = re.search(r"https?://cloud\.189\.cn/t/[A-Za-z0-9]+", t)
    if m:
        return m.group(0)
    return ""


async def _capture_pan_shot(share_url: str, timeout_ms: int = 60000):
    """打开网盘分享链接，关掉登录弹窗、进入顶层目录，截出子目录/文件列表图。

    夸克分享页每次都会弹「请使用夸克网盘APP扫码登录」的 ant-modal 遮罩，
    直接截图会把列表盖住（历史脏图都是这样）。这里先 Escape/点 × 关掉弹窗，
    再双击第一行目录进入，截到的才是买家真正想看的课程文件清单。
    """
    import os
    from pathlib import Path as _P

    if not share_url:
        return None
    os.makedirs(_IMG_DIR, exist_ok=True)
    fname = "pan_%d.png" % int(time.time() * 1000)
    out_path = _P(_IMG_DIR) / fname
    from playwright.async_api import async_playwright
    browser = None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                channel="chromium",
                args=["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                      "--force-device-scale-factor=2"],
            )
            ctx = await browser.new_context(
                viewport={"width": 1080, "height": 1440},
                device_scale_factor=2,
                locale="zh-CN",
                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
            )
            page = await ctx.new_page()
            await page.goto(share_url, wait_until="domcontentloaded", timeout=timeout_ms)
            await page.wait_for_timeout(7000)

            body = await page.evaluate("() => document.body.innerText || ''")
            if not re.search(r"(文件名|全部文件)", body or ""):
                return None

            # 1) 关登录弹窗（ant-modal 遮罩）：Escape 优先，其次点 ×
            for _ in range(3):
                if not await page.evaluate("() => !!document.querySelector('.ant-modal-wrap')"):
                    break
                try:
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(900)
                except Exception:
                    pass
                if await page.evaluate("() => !!document.querySelector('.ant-modal-wrap')"):
                    try:
                        await page.click(".ant-modal-close", timeout=3000)
                        await page.wait_for_timeout(800)
                    except Exception:
                        pass

            # 2) 双击第一行目录，进入内部看课程文件（顶层只有一个总目录时效果最好）
            try:
                row = await page.evaluate("""() => {
                    const out = [];
                    document.querySelectorAll('tr,li,div').forEach(e => {
                        const t = (e.innerText || '').trim();
                        if (/\\d+项/.test(t) && t.length < 160) {
                            const r = e.getBoundingClientRect();
                            if (r.width > 300 && r.height > 25 && r.height < 140) {
                                out.push({x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)});
                            }
                        }
                    });
                    return out.length ? out[0] : null;
                }""")
                if row:
                    await page.mouse.dblclick(row["x"], row["y"])
                    await page.wait_for_timeout(4000)
                    # 进入后仍有弹窗则再关一次
                    if await page.evaluate("() => !!document.querySelector('.ant-modal-wrap')"):
                        try:
                            await page.keyboard.press("Escape")
                            await page.wait_for_timeout(800)
                        except Exception:
                            pass
            except Exception:
                pass

            # 3) 滚到顶部，并按「实际内容高度」裁剪截图（避免下方大片空白）
            try:
                await page.evaluate("() => window.scrollTo(0, 0)")
                await page.wait_for_timeout(500)
            except Exception:
                pass
            clip = await page.evaluate("""() => {
                // 找文件表格/列表容器，取其底部 + 页脚余量作为裁剪高度
                let bottom = 0;
                const sels = ['table', '[class*="table"]', '[class*="list"]', '[class*="file-list"]'];
                sels.forEach(sel => {
                    document.querySelectorAll(sel).forEach(e => {
                        const r = e.getBoundingClientRect();
                        if (r.width > 400 && r.height > 100) {
                            const b = r.bottom + window.scrollY;
                            if (b > bottom) bottom = b;
                        }
                    });
                });
                // 加页脚/底部操作栏余量
                const h = Math.min(Math.max(bottom + 90, 640), 1440);
                return {width: 1080, height: Math.round(h)};
            }""")
            await page.screenshot(path=str(out_path), clip={"x": 0, "y": 0,
                                                             "width": clip["width"],
                                                             "height": clip["height"]})
            return "/static/course-images/" + fname
    except Exception:
        return None
    finally:
        try:
            if browser:
                await browser.close()
        except Exception:
            pass


async def _render_template_png(template: str, slots: dict, loops: dict = None) -> str:
    """套槽位填充模板 HTML，用 playwright 截图 2160x2880 并保存，返回 /static 路径"""
    import os
    from pathlib import Path as _P

    tpl_path = _P(TPL_DIR) / f"{template}.html"
    if not tpl_path.exists():
        raise ValueError(f"模板 {template} 不存在")
    html = tpl_path.read_text(encoding="utf-8")
    for k, v in slots.items():
        html = html.replace("{{%s}}" % k, str(v))
    # 展开列表循环块，再清掉未填充的占位符
    if loops:
        html = _expand_loops(html, loops)
    html = re.sub(r"\{\{[A-Z_]+\}\}", "", html)
    html = re.sub(r"<!--LOOP:\w+-->", "", html)
    html = re.sub(r"<!--/LOOP-->", "", html)

    os.makedirs(_IMG_DIR, exist_ok=True)
    fname = f"gen_{template}_{int(time.time() * 1000)}.png"
    out_path = _P(_IMG_DIR) / fname

    # 填充后的 HTML 写入临时文件（同目录保证相对资源可用），再由浏览器加载
    tmp_html = tpl_path.with_name(f"_{template}_{int(time.time() * 1000)}.tmp.html")
    tmp_html.write_text(html, encoding="utf-8")

    from playwright.async_api import async_playwright

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(channel="chromium", args=["--no-sandbox", "--disable-gpu", "--force-device-scale-factor=2"])
            page = await browser.new_page(viewport={"width": 1096, "height": 1535}, device_scale_factor=2)
            await page.goto(tmp_html.as_uri())
            await page.wait_for_timeout(600)
            await page.screenshot(path=str(out_path), clip={"x": 0, "y": 0, "width": 1080, "height": 1440})
            await browser.close()
    finally:
        try:
            tmp_html.unlink()
        except OSError:
            pass

    return f"/static/course-images/{fname}"


@router.post("/materials/group/{group_key}/generate", response_model=ApiResponse)
async def generate_group_variants(
    group_key: str,
    req: GenerateGroupRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """基于卡券内容生成组变体：解析卡文案 → 模板渲染产图 → 建素材（图/标题/价格按变体区分）编组"""
    from sqlalchemy import select as _sel
    from common.models.card import Card
    from common.models.product_material import ProductMaterial as Material

    svc = ProductMaterialService(session)

    created = []
    errors = []
    _all_skipped = set()
    # 同一卡券的变体共用一张网盘详情图（按卡券懒加载缓存）
    _pan_shot_cache: Dict[int, Any] = {}
    for card_id in req.card_ids:
        card = (await session.execute(
            _sel(Card).where(Card.id == int(card_id))
        )).scalars().first()
        if not card:
            errors.append(f"卡#{card_id} 不存在")
            continue

        slots = _parse_card_slots(card.text_content, card.name)
        # 组内同模板只保留一份：先把该组已有模板标签查出来，重复的跳过
        # （此前重复生成会产生字节级完全相同的图片，素材库出现"好几张图一样"）
        _grp_key = f"card{card_id}"
        _exist_labels = {
            (r or "").strip()
            for r in (await session.execute(
                _sel(Material.remark).where(Material.group_key == _grp_key)
            )).scalars().all()
        }
        for v in req.variants:
            template = str(v.get("template") or "f2").lower()
            if template not in _TPL_LABELS:
                errors.append(f"卡#{card_id} 模板 {template} 不支持")
                continue
            _label = _TPL_LABELS.get(template, template)
            if _label in _exist_labels:
                _all_skipped.add(_label)
                continue
            # 每变体可覆盖主标题（不同的关键词写法）
            vslots = dict(slots)
            t_over = (v.get("title") or "").strip()
            if t_over:
                vslots["TITLE"] = t_over[:8]
                vslots["BADGE"] = t_over[:14]
            loops = None
            if template in _COMPLEX_TPLS:
                vslots, loops = _build_complex_slots(
                    template, vslots["BADGE"], card.text_content or "",
                    slots.get("NUM", ""), slots.get("UNIT", "套"), slots.get("PILLS") or [])
                # 主词覆盖
                if t_over:
                    pass  # 复杂模板主词位置不同，由 _build_complex_slots 基于 BADGE（卡名）生成

            try:
                img_path = await _render_template_png(template, vslots, loops)
            except Exception as e:
                errors.append(f"卡#{card_id}×{_TPL_LABELS.get(template, template)} 渲染失败: {e}")
                continue

            # 网盘详情图：同卡券只截一次（截图失败不影响主图发布）
            if card_id not in _pan_shot_cache:
                _pan_url = _first_pan_url(card.text_content or "")
                _pan_shot_cache[card_id] = (
                    await _capture_pan_shot(_pan_url) if _pan_url else None
                )
            _pan_shot = _pan_shot_cache.get(card_id)

            suffix = (v.get("title_suffix") or "").strip()
            base_title = re.sub(r"^自动发货[-—]?", "", card.name or "").strip()
            title = (base_title + (" " + suffix if suffix else "")).strip()[:200]
            price = float(v.get("price") or 0) or 9.9
            # 商品描述用「介绍文案」，不能用卡券发货原文（否则商品页白送网盘链接）
            description = _build_material_description(card.name or "", card.text_content or "", slots)

            material = await svc.create(current_user.id, {
                "title": title,
                "description": description,
                "price": price,
                "images": ([img_path] + ([_pan_shot] if _pan_shot else [])),
                "delivery_method": "pickup",
                "remark": v.get("remark") or _TPL_LABELS.get(template, template),
                "group_key": f"card{card_id}",
            })

            # 写入素材来源（关键）：发布成功后的自动绑卡靠「素材→分享链接→卡券」锚定，
            # 缺这条记录会导致「该素材没有可锚定的分享链接，未自动绑定」→ 商品无卡券。
            try:
                _share_url = _first_pan_url(card.text_content or "")
                if _share_url:
                    from sqlalchemy import text as _sql_text
                    _dup = (await session.execute(_sql_text(
                        "SELECT id FROM xy_material_sources WHERE material_id=:mid"
                    ), {"mid": material.id})).first()
                    if not _dup:
                        await session.execute(_sql_text(
                            "INSERT INTO xy_material_sources "
                            "(material_id, source_type, source_account, source_path, share_url, extract_code, "
                            " is_primary, link_status, created_at, updated_at) "
                            "VALUES (:mid, :stype, '', '', :url, '', 1, 'unknown', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                        ), {
                            "mid": material.id,
                            "stype": "quark" if "quark" in _share_url else "other",
                            "url": _share_url,
                        })
                        await session.commit()
            except Exception as _src_exc:
                logger.warning(f"写入素材来源失败（不影响素材生成）: {_src_exc}")
            created.append({
                "card_id": card_id,
                "id": material.id,
                "title": material.title,
                "price": float(material.price),
                "image": img_path,
                "template": template,
            })

    if _all_skipped:
        errors.append("已存在模板已跳过: " + "、".join(sorted(_all_skipped)))

    msg_parts = []
    if created:
        msg_parts.append(f"成功生成 {len(created)} 个变体素材")
    if errors:
        msg_parts.append("失败: " + "; ".join(errors[:3]))
    ok = len(created) > 0
    return ApiResponse(success=ok,
                       message=("；".join(msg_parts) or "没有生成任何素材"),
                       data={"created": created, "group_key": group_key,
                             "templates": _TPL_LABELS})


class BatchDeleteRequest(BaseModel):
    """批量删除素材请求"""
    ids: List[int] = Field(..., min_length=1, description="素材ID列表")


@router.post("/materials/batch-delete", response_model=ApiResponse)
async def batch_delete_materials(
    req: BatchDeleteRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """批量删除素材（管理员可删除任意素材）"""
    svc = ProductMaterialService(session)
    query_user_id = None if _is_admin(current_user) else current_user.id
    count = await svc.batch_delete(req.ids, query_user_id)
    return ApiResponse(success=True, message=f"成功删除 {count} 条素材", data={"deleted_count": count})


@router.get("/materials/{material_id}", response_model=ApiResponse)
async def get_material(
    material_id: int,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """获取单条素材详情（管理员可访问任意素材）"""
    svc = ProductMaterialService(session)
    query_user_id = None if _is_admin(current_user) else current_user.id
    material = await svc.get(material_id, query_user_id)
    if not material:
        return ApiResponse(success=False, message="素材不存在或无权访问")
    from app.services.product_publish_service import _material_to_dict
    return ApiResponse(success=True, message="查询成功", data=_material_to_dict(material))


@router.put("/materials/{material_id}", response_model=ApiResponse)
async def update_material(
    material_id: int,
    req: MaterialUpdateRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """更新素材信息（管理员可修改任意素材；保存前做违规词校验）"""
    fields = {k: v for k, v in req.model_dump().items() if v is not None}
    verdict = check_title_and_desc(fields.get("title"), fields.get("description"))
    if not verdict["ok"]:
        detail = "；".join(
            "%s含「%s」：%s" % (h["field"], h["word"], h["reason"]) for h in verdict["block"]
        )
        return ApiResponse(success=False, message="文案校验未通过：" + detail)
    svc = ProductMaterialService(session)
    query_user_id = None if _is_admin(current_user) else current_user.id
    updated = await svc.update(material_id, query_user_id, fields)
    if not updated:
        return ApiResponse(success=False, message="素材不存在或无权修改")
    return ApiResponse(success=True, message="素材更新成功")


@router.delete("/materials/{material_id}", response_model=ApiResponse)
async def delete_material(
    material_id: int,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """删除素材（管理员可删除任意素材）"""
    svc = ProductMaterialService(session)
    query_user_id = None if _is_admin(current_user) else current_user.id
    deleted = await svc.delete(material_id, query_user_id)
    if not deleted:
        return ApiResponse(success=False, message="素材不存在或无权删除")
    return ApiResponse(success=True, message="素材删除成功")


# ==================== 发布接口 ====================

@router.post("/publish/single", response_model=ApiResponse)
async def publish_single(
    req: PublishSingleRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """单品发布（同步执行，等待 Playwright 完成后返回结果）
    
    注意：发布操作会启动无头浏览器，耗时约 30-60 秒，请前端设置合适的超时时间。
    """
    svc = PublishExecutorService(session)
    result = await svc.publish_single(
        user_id=current_user.id,
        account_id=req.account_id,
        item_data=req.model_dump(),
    )
    return ApiResponse(
        success=result.get("success", False),
        message=result.get("message", ""),
        data={
            "item_url": result.get("item_url"),
            "item_id": result.get("item_id"),
            "log_id": result.get("log_id"),
            "sync_status": result.get("sync_status"),
            "sync_message": result.get("sync_message"),
            "sync_total_count": result.get("sync_total_count"),
            "sync_saved_count": result.get("sync_saved_count"),
        },
    )


@router.post("/publish/batch", response_model=ApiResponse)
async def publish_batch(
    req: BatchPublishRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """批量发布（后台异步执行，立即返回 batch_id）
    
    前端通过 GET /publish/batch/{batch_id}/status 查询进度。
    后台会按账号循环，每个账号依次发布所有素材，复用同一浏览器实例。
    """
    mat_svc = ProductMaterialService(session)
    from app.services.product_publish_service import _material_to_dict
    materials = [_material_to_dict(m) for m in await mat_svc.list_by_ids(req.material_ids, current_user.id)]

    if not materials:
        return ApiResponse(success=False, message="没有找到有效的素材")

    # 素材组自动去重：组内变体全局单次使用——已有成功发布记录的变体跳过；
    # 剩余组内变体按账号顺序轮流分配（单账号则全拿）；非组素材每账号都发（现状保持）。
    grouped_mats = [m for m in materials if m.get("group_key")]
    published_variants: set[int] = set()
    if grouped_mats:
        # 在售判定链与前端 published_accounts 一致（复用 _build_published_map）：
        # success 日志 → 最近 item_id → 仍存在于商品目录且未下架；下架后变体自动可复用
        _pm = ProductMaterialService(session)
        _pub_map = await _pm._build_published_map([m["id"] for m in grouped_mats])
        published_variants = {mid for mid, accs in _pub_map.items() if accs}
    skipped_mats = [m for m in grouped_mats if m["id"] in published_variants]
    available_grouped = [m for m in grouped_mats if m["id"] not in published_variants]
    non_group_mats = [m for m in materials if not m.get("group_key")]

    amap_dicts: Dict[str, List[dict]] = {aid: list(non_group_mats) for aid in req.account_ids}
    _idx = 0
    for m in available_grouped:
        aid = req.account_ids[_idx % len(req.account_ids)]
        amap_dicts[aid].append(m)
        _idx += 1

    # 并行批次校验：同一账号不能同时在两个进行中的批次里发布
    _running = await PublishBatchStatusService.running_accounts()
    _conflict = [a for a in req.account_ids if a in _running]
    if _conflict:
        return ApiResponse(
            success=False,
            message=(
                "账号 " + "、".join(_conflict)[:60]
                + " 正在其它批次中发布，请等该账号空闲后再提交；不同账号可同时提交多个批次并行发布"
            ),
        )

    batch_id = str(uuid.uuid4())
    _acc_expected = {aid: len(amap_dicts.get(aid, [])) for aid in req.account_ids}
    await PublishBatchStatusService.init_batch(
        batch_id=batch_id,
        account_ids=req.account_ids,
        material_count=0,
        batch_size=req.batch_size,
        rest_seconds=req.rest_seconds,
        item_interval_seconds=req.item_interval_seconds,
        account_expected=_acc_expected,
    )

    # 持久化批次任务（重启后能续跑，避免剩余条目丢失）
    try:
        from app.services.publish_batch_status_service import PublishBatchPersistence
        await PublishBatchPersistence.save_batch(
            session, batch_id, current_user.id, req.account_ids, req.material_ids,
            batch_size=req.batch_size, rest_seconds=req.rest_seconds,
            item_interval_seconds=req.item_interval_seconds,
            account_material_map=amap_dicts,
        )
    except Exception as _pe:
        logger.warning(f"批次持久化失败（不影响本次执行）: {_pe}")

    # 创建后台任务
    background_tasks.add_task(
        _run_batch_publish_background,
        user_id=current_user.id,
        account_ids=req.account_ids,
        materials=materials,
        batch_id=batch_id,
        batch_size=req.batch_size,
        rest_seconds=req.rest_seconds,
        item_interval_seconds=req.item_interval_seconds,
        account_material_map=amap_dicts,
    )

    _total_plan = sum(len(amap_dicts.get(aid, [])) for aid in req.account_ids)
    _skip_msg = ""
    if skipped_mats:
        _names = "、".join(m["title"][:16] for m in skipped_mats[:3])
        _skip_msg = f"；自动跳过 {len(skipped_mats)} 条已发布过的组内变体（{_names}{'等' if len(skipped_mats) > 3 else ''}）"
    return ApiResponse(
        success=True,
        message=f"批量发布任务已提交，共 {_total_plan} 次发布{_skip_msg}",
        data={
            "batch_id": batch_id,
            "total": _total_plan,
            "skipped": [{"id": m["id"], "title": m["title"]} for m in skipped_mats],
        },
    )


@router.get("/publish/batch/active", response_model=ApiResponse)
async def list_active_batches(
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """列出当前进行中的批量发布批次。

    前端页面加载时调这个接口，即使换了设备/清了缓存也能看到正在跑的任务，
    不必只依赖浏览器 sessionStorage。
    """
    batches = await PublishBatchStatusService.list_active_batches()
    return ApiResponse(success=True, message="查询成功", data={"batches": batches})


@router.get("/publish/batch/{batch_id}/status", response_model=ApiResponse)
async def get_batch_status(
    batch_id: str,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """查询批量发布任务进度"""
    from sqlalchemy import select, func
    from common.models.publish_log import PublishLog

    unknown_sync_message = "批量任务同步状态缓存不存在，无法判断自动获取商品结果"

    stmt = select(
        PublishLog.status,
        func.count().label("cnt"),
    ).where(
        PublishLog.batch_id == batch_id,
        PublishLog.user_id == current_user.id,
    ).group_by(PublishLog.status)

    rows = (await session.execute(stmt)).all()
    counts = {r.status: r.cnt for r in rows}

    account_stmt = select(
        PublishLog.account_id,
        PublishLog.status,
        func.count().label("cnt"),
    ).where(
        PublishLog.batch_id == batch_id,
        PublishLog.user_id == current_user.id,
    ).group_by(PublishLog.account_id, PublishLog.status)
    account_rows = (await session.execute(account_stmt)).all()

    account_count_map: Dict[str, Dict[str, int]] = {}
    for row in account_rows:
        status_map = account_count_map.setdefault(row.account_id, {})
        status_map[row.status] = int(row.cnt)

    total = sum(counts.values())
    success = counts.get("success", 0)
    failed = counts.get("failed", 0)
    publishing = counts.get("publishing", 0)
    pending = counts.get("pending", 0)

    failures_stmt = (
        select(
            PublishLog.account_id,
            PublishLog.title,
            PublishLog.error_message,
            PublishLog.updated_at,
            PublishLog.stage,
            PublishLog.stage_at,
        )
        .where(
            PublishLog.batch_id == batch_id,
            PublishLog.user_id == current_user.id,
            PublishLog.status == "failed",
        )
        .order_by(PublishLog.id.desc())
        .limit(50)
    )
    failure_rows = (await session.execute(failures_stmt)).all()
    failures = [
        {
            "account_id": row.account_id,
            "title": row.title,
            "error_message": (row.error_message or "未记录失败原因").strip(),
            "stage": row.stage or "",
            "stage_at": str(row.stage_at or ""),
            "at": str(row.updated_at or ""),
        }
        for row in failure_rows
    ]

    batch_snapshot = await PublishBatchStatusService.get_batch_snapshot(batch_id)

    if batch_snapshot is None:
        if total == 0:
            return ApiResponse(success=False, message="批量任务不存在或状态已失效")
        # 快照过期：进度看不了了，但发布日志还在，至少把每个账号的成败和失败节点给出来
        fallback_statuses: List[Dict[str, Any]] = []
        for account_id, status_map in account_count_map.items():
            fallback_statuses.append(
                {
                    "account_id": account_id,
                    "total": sum(status_map.values()),
                    "success": int(status_map.get("success", 0)),
                    "failed": int(status_map.get("failed", 0)),
                    "publishing": int(status_map.get("publishing", 0)),
                    "pending": int(status_map.get("pending", 0)),
                    "sync_status": "unknown",
                    "sync_message": unknown_sync_message,
                    "sync_total_count": 0,
                    "sync_saved_count": 0,
                }
            )
        return ApiResponse(
            success=True,
            message="批量任务进度快照已过期，以下为发布日志里的最终结果",
            data={
                "batch_id": batch_id,
                "total": total,
                "success": success,
                "failed": failed,
                "publishing": publishing,
                "pending": pending,
                "finished": True,
                "account_statuses": fallback_statuses,
                "current": None,
                "failures": failures,
            },
        )

    account_statuses: List[Dict[str, Any]] = []
    if batch_snapshot:
        material_count = int(batch_snapshot.get("material_count") or 0)
        account_order = batch_snapshot.get("account_order") or []
        account_sync_map = batch_snapshot.get("accounts") or {}
        expected_total = sum(
            int((batch_snapshot.get("accounts") or {}).get(aid, {}).get("material_count") or 0)
            for aid in account_order
        )
        if expected_total > total:
            total = expected_total
            pending = max(total - success - failed - publishing, 0)

        for account_id in account_order:
            status_map = account_count_map.get(account_id, {})
            account_total = material_count if material_count > 0 else sum(status_map.values())
            account_success = int(status_map.get("success", 0))
            account_failed = int(status_map.get("failed", 0))
            account_publishing = int(status_map.get("publishing", 0))
            account_pending = max(account_total - account_success - account_failed - account_publishing, 0)
            sync_info = account_sync_map.get(account_id, {})
            account_statuses.append(
                {
                    "account_id": account_id,
                    "total": account_total,
                    "success": account_success,
                    "failed": account_failed,
                    "publishing": account_publishing,
                    "pending": account_pending,
                    "sync_status": sync_info.get("sync_status", "pending"),
                    "sync_message": sync_info.get("sync_message", "等待该账号发布完成后自动获取商品"),
                    "sync_total_count": int(sync_info.get("sync_total_count") or 0),
                    "sync_saved_count": int(sync_info.get("sync_saved_count") or 0),
                }
            )

        extra_account_ids = [account_id for account_id in account_count_map.keys() if account_id not in set(account_order)]
        for account_id in extra_account_ids:
            status_map = account_count_map.get(account_id, {})
            account_total = sum(status_map.values())
            account_success = int(status_map.get("success", 0))
            account_failed = int(status_map.get("failed", 0))
            account_publishing = int(status_map.get("publishing", 0))
            account_pending = int(status_map.get("pending", 0))
            account_statuses.append(
                {
                    "account_id": account_id,
                    "total": account_total,
                    "success": account_success,
                    "failed": account_failed,
                    "publishing": account_publishing,
                    "pending": account_pending,
                    "sync_status": "unknown",
                    "sync_message": unknown_sync_message,
                    "sync_total_count": 0,
                    "sync_saved_count": 0,
                }
            )
    current_stmt = (
        select(PublishLog)
        .where(
            PublishLog.batch_id == batch_id,
            PublishLog.user_id == current_user.id,
            PublishLog.status == "publishing",
        )
        .order_by(PublishLog.updated_at.desc())
        .limit(1)
    )
    current_row = (await session.execute(current_stmt)).scalars().first()
    current_info = None
    if current_row is not None:
        from datetime import datetime as _dt

        _anchor = current_row.stage_at or current_row.created_at
        current_info = {
            "account_id": current_row.account_id,
            "title": current_row.title,
            "material_id": current_row.material_id,
            "stage": current_row.stage or "prepare",
            "stage_at": str(current_row.stage_at) if current_row.stage_at else None,
            "elapsed_seconds": int((_dt.now() - _anchor).total_seconds()) if _anchor else None,
        }

    sync_finished = all(
        account_status.get("sync_status") in {"success", "failed", "skipped", "unknown"}
        for account_status in account_statuses
    ) if account_statuses else True

    # 批次节奏信息：预计总时长 / 已用时 / 下条发布倒计时
    from datetime import datetime as _dt2
    _snap = batch_snapshot or {}
    _started = _snap.get("started_at")
    _ii = int(_snap.get("item_interval_seconds") or 0)
    _rs = int(_snap.get("rest_seconds") or 0)
    _bs = int(_snap.get("batch_size") or 0)
    _batch_seconds: int | None = None
    if _started:
        _elapsed = int(time.time() - float(_started))
        # 预计总时长 = 单条间隔*(N-1) + 批间冷却*冷却次数 + 单条发布耗时估约
        _n = max(total - 1, 0)
        _rest_times = (max(total - 1, 0) // _bs) if (_bs > 0 and _rs > 0) else 0
        _batch_seconds = _ii * _n + _rs * _rest_times

    _is_finished = total > 0 and (publishing + pending) == 0
    _next_wait: int | None = None
    _wait_reason: str | None = None
    _ws = _snap.get("wait_started_at")
    if not _is_finished and _ws:
        _wsec = int(_snap.get("next_wait_seconds") or 0)
        _remain = _wsec - int(time.time() - float(_ws))
        if _remain > 0:
            _next_wait = _remain
            _wait_reason = str(_snap.get("wait_reason") or "item")

    return ApiResponse(
        success=True,
        message="查询成功",
        data={
            "batch_id": batch_id,
            "total": total,
            "success": success,
            "failed": failed,
            "started_at": _started,
            "elapsed_seconds": int(time.time() - float(_started)) if _started else None,
            "est_total_seconds": _batch_seconds,
            "item_interval_seconds": _ii or None,
            "rest_seconds": _rs or None,
            "next_wait_seconds": _next_wait,
            "next_wait_reason": _wait_reason,
            "publishing": publishing,
            "pending": pending,
            "finished": total > 0 and (publishing + pending) == 0 and sync_finished,
            "account_statuses": account_statuses,
            "current": current_info,
            "failures": failures,
        },
    )


# ==================== 发布日志接口 ====================

@router.get("/logs", response_model=ApiResponse)
async def list_publish_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20),
    account_id: Optional[str] = Query(None, description="按账号过滤"),
    status: Optional[str] = Query(None, description="按状态过滤：pending/publishing/success/failed"),
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """分页查询发布日志（管理员可查看所有用户的发布日志）"""
    svc = PublishLogService(session)
    # 管理员查看全部，普通用户只看自己的
    query_user_id = None if _is_admin(current_user) else current_user.id
    data = await svc.list_logs(
        user_id=query_user_id,
        page=page,
        page_size=page_size,
        account_id=account_id,
        status=status,
    )
    # 管理员场景：批量补充用户名
    if _is_admin(current_user) and data.get("list"):
        from sqlalchemy import select
        user_ids = list({log["user_id"] for log in data["list"]})
        stmt = select(User.id, User.username).where(User.id.in_(user_ids))
        rows = (await session.execute(stmt)).all()
        name_map = {r.id: r.username for r in rows}
        for log in data["list"]:
            log["username"] = name_map.get(log["user_id"], "未知用户")
    return ApiResponse(success=True, message="查询成功", data=data)


@router.delete("/logs/clear", response_model=ApiResponse)
async def clear_publish_logs(
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """清空发布日志（只清空10天前的数据）"""
    from datetime import timedelta

    from loguru import logger
    from sqlalchemy import delete

    from common.models.publish_log import PublishLog

    try:
        ten_days_ago = get_beijing_now_naive() - timedelta(days=10)
        stmt = delete(PublishLog).where(
            PublishLog.user_id == current_user.id,
            PublishLog.created_at < ten_days_ago,
        )

        result = await session.execute(stmt)
        await session.commit()

        deleted_count = result.rowcount or 0
        logger.info(f"[发布日志] 用户 {current_user.id} 已清空 {deleted_count} 条10天前的日志")
        return ApiResponse(
            success=True,
            message=f"已清空 {deleted_count} 条10天前的发布日志",
        )
    except Exception as e:
        await session.rollback()
        logger.error(f"[发布日志] 清空日志失败: {e}")
        return ApiResponse(success=False, message=f"清空发布日志失败: {str(e)}")


# ==================== 图片上传接口 ====================

@router.post("/upload/images", response_model=ApiResponse)
async def upload_product_images(
    files: List[UploadFile] = File(...),
    current_user: User = Depends(get_current_active_user),
) -> Dict[str, Any]:
    """上传商品图片（支持多张，最多9张，每张最大5MB）

    返回本地文件路径列表，这些路径将直接传给 Playwright 的 set_input_files。
    """
    from app.core.paths import get_upload_path

    upload_dir = get_upload_path("products")

    if len(files) > 9:
        return ApiResponse(success=False, message="最多上传9张图片")

    saved_paths: List[str] = []
    saved_urls: List[str] = []

    for file in files:
        try:
            filepath, filename, _ = await save_uploaded_image(
                file,
                upload_dir,
            )
        except ImageUploadError as exc:
            # 在消息里带上具体哪张图片出错，方便前端展示
            return ApiResponse(
                success=False,
                message=f"文件 {file.filename}: {exc.message}",
            )

        saved_paths.append(str(filepath))                          # 绝对路径，用于 Playwright
        saved_urls.append(f"/static/uploads/products/{filename}")  # URL，用于前端预览

    return ApiResponse(
        success=True,
        message=f"成功上传 {len(saved_paths)} 张图片",
        data={"paths": saved_paths, "urls": saved_urls},
    )


# ==================== 后台任务函数 ====================

async def _run_batch_publish_background(
    user_id: int,
    account_ids: List[str],
    materials: List[dict],
    batch_id: str,
    batch_size: int = 0,
    rest_seconds: int = 0,
    item_interval_seconds: int = 0,
    account_material_map: Dict[str, List[dict]] | None = None,
) -> None:
    """后台异步执行批量发布任务"""
    from common.db.session import async_session_maker
    from loguru import logger
    import traceback

    async with async_session_maker() as session:
        svc = PublishExecutorService(session)
        try:
            # 直接将 batch_id 传给 service，确保日志与路由返回值一致
            await svc.batch_publish(
                user_id=user_id,
                account_ids=account_ids,
                materials=materials,
                batch_id=batch_id,
                batch_size=batch_size,
                rest_seconds=rest_seconds,
                item_interval_seconds=item_interval_seconds,
                account_material_map=account_material_map,
            )
        except Exception as e:
            logger.error(f"批量发布后台任务异常: {e}\n{traceback.format_exc()}")
            await PublishBatchStatusService.clear_batch(batch_id)
        finally:
            try:
                await PublishBatchStatusService.mark_batch_done(batch_id)
            except Exception:
                pass
            try:
                from app.services.publish_batch_status_service import PublishBatchPersistence
                await PublishBatchPersistence.mark_done(session, batch_id)
            except Exception as _me:
                logger.warning(f"批次完成标记失败: {_me}")


# ==================== 售罄自动重发（个人账号用重发次数模拟库存） ====================

class RestockRunRequest(BaseModel):
    """手动跑一轮售罄重发"""

    dry_run: bool = Field(True, description="True 只报告候选不发布；False 才真正重发")
    max_items: int = Field(2, ge=0, le=20, description="本轮最多重发几条")


@router.get("/restock/candidates", response_model=ApiResponse)
async def list_restock_candidates(
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """列出「已售出且重发次数还没用完」的素材（只读，不发布）

    个人卖家没有库存入口，靠「卖掉就重发」模拟库存；重发上限就是素材库里的 stock。
    """
    from common.services.stock_repost_service import collect_candidates

    owner_id = None if _is_admin(current_user) else current_user.id
    candidates = await collect_candidates(session, owner_id=owner_id)
    brief = [
        {
            "material_id": c["material_id"],
            "account_id": c["account_id"],
            "item_id": c["item_id"],
            "title": c["item_data"].get("title"),
            "stock": c["stock"],
            "success_count": c["success_count"],
            "remaining": c["remaining"],
            "last_publish_at": c["last_publish_at"],
        }
        for c in candidates
    ]
    return ApiResponse(
        success=True,
        message=f"共 {len(brief)} 条待重发",
        data={"list": brief, "total": len(brief)},
    )


@router.post("/restock/run", response_model=ApiResponse)
async def run_restock(
    req: RestockRunRequest,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """手动跑一轮售罄重发（同步执行，每条约 40-60 秒）

    建议先 dry_run=true 看候选，确认无误后再 dry_run=false 真正重发。
    前端请把超时时间设长一些。
    """
    from common.services.stock_repost_service import run_stock_repost_once

    owner_id = None if _is_admin(current_user) else current_user.id
    summary = await run_stock_repost_once(
        session=session,
        max_items=req.max_items,
        dry_run=req.dry_run,
        owner_id=owner_id,
    )
    return ApiResponse(
        success=True,
        message=(
            f"扫描到 {len(summary['candidates'])} 条候选，"
            + ("（dry_run，未发布）" if summary.get("dry_run") else
               f"重发成功 {len(summary['reposted'])} 条，失败 {len(summary['failed'])} 条")
        ),
        data={
            "dry_run": bool(summary.get("dry_run")),
            "candidates": [
                {
                    "material_id": c["material_id"],
                    "account_id": c["account_id"],
                    "item_id": c["item_id"],
                    "title": c["item_data"].get("title"),
                    "stock": c["stock"],
                    "success_count": c["success_count"],
                    "remaining": c["remaining"],
                }
                for c in summary["candidates"]
            ],
            "reposted": [
                {"material_id": r["material_id"], "account_id": r["account_id"],
                 "old_item_id": r["item_id"], "new_item_id": r.get("new_item_id")}
                for r in summary["reposted"]
            ],
            "failed": [
                {"material_id": f["material_id"], "account_id": f["account_id"],
                 "item_id": f["item_id"], "error": f.get("error")}
                for f in summary["failed"]
            ],
        },
    )
