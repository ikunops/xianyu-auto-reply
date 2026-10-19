"""
商品文案违规词校验（广告法绝对化用语 + 平台高风险词）

用途：
    素材创建/编辑、商品发布前，对「标题 + 描述」做一次扫描，命中即拒收并
    返回替代建议。图片上的文字无法自动修改，只在提示中说明。

分级：
    BLOCK  —— 明确违反《广告法》第九条或平台明令禁止，必须改
    WARN   —— 高风险但同行普遍在用（如「最新」），提示但放行
    TERM   —— 技术术语/课程章节名里的中性词（如「唯一索引」「第一个章节」），
              不拦截，仅用于人工复核

替代建议原则：意思保留、去掉比较级和绝对化表述。
"""
from __future__ import annotations

from typing import Any, Dict, List

# ============ BLOCK：必须修改 ============
BLOCK_WORDS: Dict[str, str] = {
    # 效果承诺类（教育/资料品类最高风险）
    "包过": "承诺性表述，违反广告法第二十四条，必须删除",
    "保过": "承诺性表述，违反广告法第二十四条，必须删除",
    "稳过": "承诺性表述，必须删除",
    "必过": "承诺性表述，必须删除",
    "百分百通过": "承诺性表述，必须删除",
    "100%通过": "承诺性表述，必须删除",
    "100%包": "承诺性表述，必须删除",
    # 价格欺诈类
    "全网最低": "价格比较类违规，改为「性价比高」",
    "全网最低价": "价格比较类违规，改为「性价比高」",
    "全国最低": "价格比较类违规，改为「性价比高」",
    "史上最低": "价格比较类违规，必须删除",
    "最低价": "价格比较类违规，改为「实惠」或直接标价",
    # 权威性背书
    "国家级": "虚假权威背书，必须删除",
    "世界级": "虚假权威背书，必须删除",
    "全球首发": "虚假首发表述，必须删除",
    "官方授权": "需提供授权文件，否则属虚假宣传",
    "官方正品": "需提供证明，否则属虚假宣传",
    # 绝对化（最字头）
    "最好": "绝对化用语，改为「精选」「实用」",
    "最佳": "绝对化用语，改为「实用」「进阶」",
    "最强": "绝对化用语，改为「实用」「进阶」",
    "最优": "绝对化用语，改为「精选」",
    "第一品牌": "绝对化用语，必须删除",
    "销量第一": "绝对化用语且需数据支撑，必须删除",
    "排名第一": "绝对化用语且需数据支撑，必须删除",
    "顶级": "绝对化用语，改为「进阶」「高阶」",
    "顶尖": "绝对化用语，改为「进阶」「高阶」",
    "极致": "绝对化用语，改为「完整」「深入」",
    "唯一": "绝对化用语，改为「主流」「常用」（技术术语「唯一索引」除外）",
    "独家": "排他性表述，需证明，建议删除",
    "永久": "不可兑现承诺，改为「长期可用」",
    "终身": "不可兑现承诺，改为「长期可用」",
    "100%": "绝对化表述，改为「完整覆盖」",
}

# ============ WARN：提示但放行（同行普遍在用）============
WARN_WORDS: Dict[str, str] = {
    "最新": "绝对化用语，建议改为「新版」「2027版」「持续更新」",
    "最新版": "绝对化用语，建议改为「新版」「2027版」",
    "最新版本": "绝对化用语，建议改为「新版」",
    "全网最": "比较级表述，建议改为「性价比高」",
    "最全": "绝对化用语，建议改为「完整」「齐全」",
    "最快": "绝对化用语，建议改为「高效」",
    "最强": "绝对化用语，建议改为「实用」",
    "最大": "绝对化用语，建议删除",
    "独家首发": "排他性+首发双重风险，建议删除",
}

# ============ TERM：技术术语/课程名，不拦截 ============
# 这些词出现在课程章节名、技术名词中是正常的，不算自我宣传
TERM_WHITELIST: List[str] = [
    "唯一索引", "唯一约束", "第一个", "第一章", "第一节", "第一课",
    "第一讲", "第一周", "第一阶段", "第一批", "第一代", "第一次",
    "最佳实践", "最佳性能", "最优解", "最优路径",
    "最快地", "最快的",
]

# 课程官方名称里含敏感字（如「...与最佳实践」），允许整名保留
COURSE_NAME_WHITELIST: List[str] = [
    "Ansible自动化运维技术与最佳实践",
    "MongoDB监控最佳实践",
    "大模型学习最佳实践",
]

SEVERITY_ORDER = {"block": 0, "warn": 1}


def _mask_whitelisted(text: str) -> str:
    """把白名单词替换成等长占位符，避免误报"""
    masked = text
    for term in TERM_WHITELIST + COURSE_NAME_WHITELIST:
        if term in masked:
            masked = masked.replace(term, "□" * len(term))
    return masked


def check_text(text: str) -> List[Dict[str, Any]]:
    """扫描单段文本，返回命中列表。

    Returns:
        [{"word": 命中词, "severity": "block"|"warn", "reason": 说明, "index": 位置}, ...]
    """
    if not text:
        return []
    masked = _mask_whitelisted(text)
    hits: List[Dict[str, Any]] = []

    for word, reason in BLOCK_WORDS.items():
        start = 0
        while True:
            idx = masked.find(word, start)
            if idx < 0:
                break
            hits.append({"word": word, "severity": "block", "reason": reason, "index": idx})
            start = idx + len(word)

    for word, reason in WARN_WORDS.items():
        start = 0
        while True:
            idx = masked.find(word, start)
            if idx < 0:
                break
            hits.append({"word": word, "severity": "warn", "reason": reason, "index": idx})
            start = idx + len(word)

    # 去重（长词优先命中时短词可能是子串）
    seen = set()
    unique: List[Dict[str, Any]] = []
    for h in sorted(hits, key=lambda x: (x["index"], -len(x["word"]))):
        key = (h["word"], h["index"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(h)
    return unique


def check_title_and_desc(title: str | None, description: str | None) -> Dict[str, Any]:
    """校验标题 + 描述。

    Returns:
        {
          "ok": bool,                 # 无 block 级命中
          "block": [...],             # 必须修改
          "warn": [...],              # 建议修改
          "summary": str,             # 给用户看的结论
        }
    """
    title_hits = [dict(h, field="标题") for h in check_text(title or "")]
    desc_hits = [dict(h, field="描述") for h in check_text(description or "")]
    all_hits = title_hits + desc_hits

    block = [h for h in all_hits if h["severity"] == "block"]
    warn = [h for h in all_hits if h["severity"] == "warn"]

    if block:
        words = "、".join(sorted({h["word"] for h in block}))
        summary = f"文案含违规词（{words}），请修改后再保存"
    elif warn:
        words = "、".join(sorted({h["word"] for h in warn}))
        summary = f"文案含建议替换的词（{words}），可保存但建议调整"
    else:
        summary = "文案校验通过"

    return {"ok": not block, "block": block, "warn": warn, "summary": summary}


__all__ = ["check_text", "check_title_and_desc", "BLOCK_WORDS", "WARN_WORDS"]
