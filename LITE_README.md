# 个人版（lite）说明

本目录是从 `/opt/xianyu-auto-reply` 复制的**个人精简版**，用于个人自用场景。

## 与完整版的差异（已删除的模块）

- 公告系统（页面 + 后端路由 + 顶栏公告条）
- 反馈系统
- 激活码/授权（含 desktop launcher、打包脚本 scripts/、EXE 打包 bat）
- 分销体系（/distribution 全部页面、资金流水/充值/结算/代理对接）
- 通知渠道（notification-channels / message-notifications）
- 共享扫码
- 教程/免责声明/关于 静态页
- 未使用的定时任务日志页（关闭通知、自动降价）
- promotion/ 推广子应用

保留：仪表盘、数据分析、黑名单、默认回复、商品监控、AI 聊天、账号/商品/卡券/订单、
素材与发布（含地址/日志）、关键词与消息过滤、采集、定时任务（擦亮/刷新/续登/备份）、个人设置。

## 启动方式（注意：不要和线上版同时跑）

1. 本版代码连接的仍是同一套 MySQL/Redis（docker-compose 未改），
   **不要与线上版同时启动**，否则定时任务会重复执行（擦亮/重发等会双跑）。
2. 若要单独启动，请改端口与项目名，例如：
   ```bash
   cd /opt/xianyu-auto-reply-lite
   FRONTEND_PORT=9001 BACKEND_PORT=18090 docker compose -p xianyu-lite up -d
   ```
   并在启动前停掉线上栈，或删除本 compose 中的 scheduler 服务以避免任务双跑。
3. 数据库未做任何删改（空表保留，无副作用）。

## 验证状态（2026-10-01）

- 前端：`npm run build` 通过（tsc + vite，零错误）
- 后端：`python -c "import main"` 通过（无 ImportError，DB/Redis 连接正常）


## 2026-10-02 更新：已切换 SQLite，无需 MySQL/Redis

- 数据库：`./data/xianyu.db`（已从线上 MySQL 迁移 18000+ 行，关键表行数一致）
- Redis：已去除。分布式锁与平台日由同库 SQLite 表实现（`app_locks`/`app_kv`），
  对外 API 不变，防重复发货锁已专项验证
- 启动：`docker compose up -d backend-web websocket scheduler`
  （docker-compose.override.yml 已配置 DB_BACKEND=sqlite 与数据卷；MySQL/Redis 服务可完全不启动）
- 镜像：backend-web 镜像构建时需要 aiosqlite（已写入 pyproject.toml）
- 验证状态：健康检查 200 且 database=connected；建表 46+3 张；锁争用/发货锁测试全过
