# -*- coding: utf-8 -*-
"""SQLite 兼容层：把模型里用到的 MySQL 专属类型映射成 SQLite 可渲染的类型。

背景：模型沿用了 MySQL 的 LONGTEXT（历史原因），SQLAlchemy 的 SQLite 方言
无法渲染该类型；这里注册一个编译规则，仅在 sqlite 方言下把 LONGTEXT 渲染为 TEXT。
MySQL 模式不受影响（规则只对 sqlite 方言生效）。
"""
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.ext.compiler import compiles


@compiles(LONGTEXT, 'sqlite')
def _render_longtext_as_text(type_, compiler, **kw):  # noqa: ARG001
    return 'TEXT'


# BIGINT 主键在 SQLite 里不会自增（只有 INTEGER PRIMARY KEY 是 rowid 别名）。
# 统一把 BigInteger 渲染为 INTEGER：SQLite 整数即 64 位，语义无损；
# 带自增主键的表（如 xy_publish_addresses）恢复正常。
from sqlalchemy import BigInteger
from sqlalchemy.ext.compiler import compiles as _compiles


@_compiles(BigInteger, 'sqlite')
def _render_bigint_as_integer(type_, compiler, **kw):  # noqa: ARG001
    return 'INTEGER'
