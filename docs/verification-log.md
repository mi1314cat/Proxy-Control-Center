# PCC 逐功能验证日志

> 每轮真机点验在此追加：日期、版本、机器角色、每功能实测/模拟/未测。
> 称「卸载重装」必须区分更新（保留登录）与 purge 全删；purge 须验
> 状态重建 + must_change=true + 初始密码登录 200 + 错误密码 401。

## 2026-12-29 服务端 purge 卸载重装 + 操作日志（2.5.6）

- 服务端：备份后 purge 全删（程序/etc/state/单元/软链/旧布局路径），
  8788 释放确认；一键原文选服务端重装，health 200。
- 登录：初始密码登录 200、must_change=true、错误密码 401、
  未改密写操作 403、登出会话失效（实测）。
- Web 只读：me/projects/matrix/integrations 200（实测）。
- 终端：four all --dry-run 四内核预览 ok；argo deploy quick
  --dry-run 三步（起隧道→attach→分享）ok（模拟，未真起隧道）。
- 操作日志：终端/Web 动作落 oplog.jsonl，pcc logs 与
  GET /api/logs 可查，脱敏单测过（实测，见本轮记录）。
- 客户端逐功能点验：见下节。
