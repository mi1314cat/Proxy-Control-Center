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

### 客户端逐功能点验（2.5.6 更新后，保留登录 must_change=true）

- 终端实测：projects/matrix/integrations rc0；status 四内核
  （xray/sing-box/mihomo/hysteria2）rc0；share-service/argo/
  catsafety/proxy-panel 未安装如实 rc1 + 原因；four install/share/all
  --dry-run rc0；argo tunnels/deploy --dry-run rc0；proxy status/doctor
  rc0；未知命令 rc2；菜单矩阵+退出 rc0；logs rc0。
- Web 实测：health 200（2.5.6/client/8789）、首页 200 含操作日志卡、
  未登录 me/logs 401、错误密码登录 401。
- 未测：客户端 Web 登录后写操作（初始密码在用户处，未改密门禁下
  本就禁止写）；proxy 真切换（避免动现网出口）；four/argo 真执行
  （本轮 dry-run 预览）。
- 服务端登录后实测：me/projects/matrix/integrations/logs 200，
  操作日志含 web login 成败、未改密拦截、terminal status，
  登出后 me 401。
