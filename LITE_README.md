# 个人版（lite）说明

从完整版精简出的**个人自用版**：SQLite 单库、无 MySQL/Redis、无分销/公告/激活码/返佣。

## 当前架构

| 服务 | 容器 | 端口 | 说明 |
|------|------|------|------|
| frontend | lite-frontend | **8778** -> 80 | nginx，挂载 frontend/dist |
| backend-web | lite-backend-web | 18089 -> 8089 | 主 API |
| websocket | lite-websocket | 18090 -> 8090 | 闲鱼长连接、消息、发货 |
| scheduler | lite-scheduler | 8091（内部） | 定时任务 |

- 数据库：`./data/xianyu.db`（SQLite，唯一数据存储）
- 分布式锁/平台日：同库 `app_locks` / `app_kv` 表（Redis 已去除，对外 API 不变）
- 静态资源：`./static/course-images/`（素材主图、目录截图）
- compose：`docker-compose.lite-run.yml` + `docker-compose.override.yml`（DB_BACKEND=sqlite）

## 与完整版的差异（已删除的模块）

公告系统、反馈、激活码/授权、launcher EXE 打包、分销体系、通知渠道、
共享扫码、教程/免责声明静态页、关闭通知与自动降价日志页、promotion 返佣子系统。

保留：仪表盘、数据分析、黑名单、自动回复、商品监控、AI 聊天、
账号/商品/卡券/订单、素材与发布（地址/日志）、关键词与消息过滤、采集、
定时任务（擦亮/日切换/统计日采/续登/备份）、个人设置、系统设置。

## 常用命令

```bash
# 启动/重启全部
cd /opt/xianyu-auto-reply-lite && docker compose -f docker-compose.lite-run.yml up -d

# 只重启后端（改了 Python 源码后，源码是挂载的，重启即生效）
docker restart lite-backend-web

# 重新构建前端（宿主 node 版本不兼容，必须用容器构建）
docker run --rm -v /opt/xianyu-auto-reply-lite/frontend:/app -w /app \
  -e npm_config_registry=https://registry.npmmirror.com \
  node:18-alpine sh -c 'npm run build'

# 看日志
docker logs lite-backend-web --since 10m
docker logs lite-scheduler --since 10m
```

## 数据与备份

- 全部数据在 `./data/xianyu.db`（含 -shm/-wal 两个 WAL 文件），备份就拷这三个
- 数据库备份定时任务（db_backup）会写 `backups/`
- 不与完整版（/opt/xianyu-auto-reply）同时跑：共享闲鱼账号会导致定时任务双跑

## 验证状态（2026-10-24）

- 前端构建零错误；后端健康检查 200，database=connected
- 自动发货、批量发布、擦亮、统计日采、售罄重发均在用
