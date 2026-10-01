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
