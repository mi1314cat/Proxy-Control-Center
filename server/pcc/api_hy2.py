"""Hysteria2 的 HTTP 接口（PCC 2.1 · 需求 B / 建节点 / 出站与分流可操作）。

    GET    /api/client/hysteria2/overview[?node=<节点名>]
         → 节点 / 中继 / 分流只读聚合 + 建节点表单所需的 `create` 块
           + 出站写能力 `egress.ops`
    GET    /api/client/hysteria2/node/certificates
         → 本机可用于"真证书"的证书候选（来自 certs.scan，只读）；
           不可复制的那批放在 `blocked[]` 里（标灰 + 原因），不再让用户点了才发现失败
    POST   /api/client/hysteria2/node
         → 建节点。**唯一写路径**是 `kctl server node create`（非交互），
           PCC 不生成 yaml、不碰 /etc/hysteria。
    POST   /api/client/hysteria2/ports/free    {count, min?, max?, proto?}
    POST   /api/client/hysteria2/ports/check   {port, hop_start?, hop_end?}
         → 建节点表单的两个**只读辅助**端点：
           free  = `kctl server ports free --count N`（"填个数自动挑选"，内核唯一实现）；
           check = 端口范围 / 与本机已有节点区间冲突 / 与真实占用冲突 / 跳跃起点联动。
           不写文件、不启停服务；写路径仍然只有 POST .../node 一个。

节点启停 / 删除（PCC 2.1 追加，admin + nodes.manage；client 角色 403）：
    POST   /api/client/hysteria2/node/action    {node, action: start|stop|restart}
    POST   /api/client/hysteria2/node/delete    {node, confirm: "DELETE"}
         → 唯一路径是 `kctl server node start|stop|restart|delete`；PCC 不碰 systemd。
           启停三态：OK（带 final_state）/ *_FAILED（带 kernel_error 原文 + log_tail）/
           ROLLED_BACK（共用状态机的回滚态，目前内核不会发）。**建完不自动启动**。

端口放行 / 撤销放行（PCC 2.1 追加，admin + nodes.manage；client 角色 403）：
    POST   /api/client/hysteria2/firewall/allow   {node? , port?, proto?}
    POST   /api/client/hysteria2/firewall/deny    {node? , port?, proto?}
         → 唯一路径是 `kctl server firewall allow|deny --port P --proto udp|tcp|both`；
           PCC 不调 ufw/nft/iptables、不改 /etc/hysteria、不重启服务。
           三态：OK（规则已写并复查到）/ PARTIAL_APPLY（部分后端成功，applied 与 failed 并列）
           / APPLY_FAILED·NOT_VERIFIED（带内核原文）。deny 只删 `pcc-auto-<port>` 标记的规则。
           ⚠️ 云安全组在主机之外，这两个端点**改不到**，响应里每次都带
           `cloud_security_group.required=true` + 一句人话。

一键体检（PCC 2.1 追加，只读；任何已登录角色）：
    GET    /api/client/hysteria2/doctor[?node=<节点名>]
         → **透传** `kctl server doctor --json`（PCC 不重新实现任何检查项）：
           一次拿全 14 项，每项 level(ok|warn|error|unknown) + detail + evidence + why + fix。
           kctl 不在 / 旧 kctl 没有 `server.doctor` → 200 + `available:false` + 原因
           （不是 500：这台机器就是没这个能力，PCC 也不会自己去读 systemd/ss 顶替）；
           unknown 项**强制不给修复按钮**（防呆第二道闸）；fix 只给派发目标，绝不自动执行。

出站与分流（PCC 2.1 追加，全部 admin + nodes.manage；client 角色 403）：
    POST   /api/client/hysteria2/shunt/outbound   {node, tag, type, addr, port, user?, pass?}
    POST   /api/client/hysteria2/shunt/rule       {node, match, value, outbound}
    DELETE /api/client/hysteria2/shunt/rule       {node, index | value}
    POST   /api/client/hysteria2/shunt/apply      {node}
         → **只有 apply 会重启节点**。三个写命令都回 `applied:false` + "已写入，尚未生效"，
           apply 是单独一次请求（用户要能"先看再应用"），返回三态：
           成功 / 已回滚（带 kernel_error 原文）/ 回滚失败（带备份路径 + 手工命令）。

中继映射的增删与应用（PCC 2.1 追加 · 「中继与分流」Tab 的三步向导）：
    GET    /api/client/hysteria2/relay/mapping
    POST   /api/client/hysteria2/relay/mapping   {local, remote, proto}
    DELETE /api/client/hysteria2/relay/mapping   {index | local}
    POST   /api/client/hysteria2/relay/apply
    POST   /api/client/hysteria2/relay/probe     {host, port, proto}
    POST   /api/client/hysteria2/relay/client-config {node, target, local_port?, proto, reveal?}
         → 最后这条是**只读**的：生成「在你电脑上跑」的转发客户端配置（client-relay.yaml）——
           隧道那一半原样来自 `kctl server node export --format hysteria`，PCC 只追加
           tcpForwarding / udpForwarding 段；不写文件、不重启、**绝不 apply**。
           `reveal:true`（完整凭据）= 管理员 + 审计，与 `node export --reveal` 同口径。
         → 唯一写路径是 `kctl server relay mapping add|remove` + `kctl server relay apply`；
           加/删映射**不重启**（applied:false + apply_hint），只有 apply 会重启中继客户端。
           apply 三态：200 已生效（带 generated 摘要）/ 409 已回滚（带 kernel_error +
           manual_command）/ 500 回滚失败或第一次下发就失败；relay.conf 0 条映射时
           apply = 停止（200 + state=stopped）。probe 三态：ok / sent_only（UDP 只证明
           去程包已发出）/ unreachable（"不通"也是 200 —— 探测确实跑完了）。

路径里的 `client` 是为了与前端既有的 `/api/client/<内核>/<视图>` 习惯保持一致
（`/api/client/mihomo/structure`），**不代表只有 client 角色能调**：HY2 的节点 /
中继 / 分流数据在角色两边都来自本机同一批内核产物。四条写端点 **要**过角色闸门
（`nodes.manage`，只有 server 角色有）。

不伪造：kctl 缺失 / 版本旧 / 命令失败，一律 `available=false` 或 `partial=true`
+ `reason`，绝不返回空列表假装"没有节点/没有中继"；写命令的失败一律把内核的
原始 code + message（apply 还带 kernel_error / rollback_backup / log_tail）透出来，
不换成一句"失败了"。
"""
from __future__ import annotations

import time

from . import hy2, role as role_mod
from .context import Ctx
from .util import ApiError
from .web import Request

#: kctl 退出码/语义码 → HTTP 状态（与 kernelcli 的 _EXIT_CODE 一一对应）。
#: 为什么这么映射：用户看到的状态码要能区分"我填错了(400)""内核说已存在(409)"
#: "这台机器没法做(503)""要 root(403)""节点起不来但已回滚(409)"，而不是一律 500。
KCTL_STATUS = {
    "INVALID_ARGUMENT": 400,
    "VALIDATION_FAILED": 400,
    "UNSUPPORTED": 409,
    "NOT_FOUND": 404,
    "CONFLICT": 409,
    "PERMISSION_DENIED": 403,
    "DEPENDENCY_MISSING": 503,
    "TIMEOUT": 504,
    "INTERNAL": 500,
}

#: 分流写命令的补充映射（在内核 `kctl.sh` / `hy2-panel-b.sh` 的真实 code 之上）。
#:
#:   * `MISSING_DEPENDENCY` —— kctl 找不到面板脚本时的 code（kctl.sh 用这个名字）
#:   * `PERMISSION`         —— 面板 `_hy2_machine_require_root` 的 code（不是 PERMISSION_DENIED）
#:   * `BACKUP_FAILED`      —— 写前备份失败（内核拒绝写入，不是我们写坏了）
#:   * apply 五态：`ROLLED_BACK`（已回滚 → 409，带 kernel_error）、
#:     `ROLLBACK_FAILED`（回滚后仍不 active → 500，要人工）、
#:     `RESTART_FAILED`（重启失败且无备份 → 500）、`PREFLIGHT_FAILED`（内核预检拒 → 400）
SHUNT_STATUS = {
    **KCTL_STATUS,
    "MISSING_DEPENDENCY": 503,
    "PERMISSION": 403,
    "BACKUP_FAILED": 500,
    "ROLLED_BACK": 409,
    "ROLLBACK_FAILED": 500,
    "RESTART_FAILED": 500,
    "PREFLIGHT_FAILED": 400,
}

#: apply 会走到的那几个 code（这几种失败要把 payload 里的三态字段全带上）
_APPLY_CODES = ("VALIDATION_FAILED", "PREFLIGHT_FAILED", "RESTART_FAILED",
                "ROLLED_BACK", "ROLLBACK_FAILED")

#: 节点启停的 code → HTTP（内核 node_ctl_core 的状态机）
#:   START_FAILED/RESTART_FAILED/STOP_FAILED = 请求没错，是这台机器上的服务没起来/没停下
#:   → 500（带 kernel_error 原文与 final_state，用户照着修）；
#:   ROLLED_BACK → 409（已恢复旧状态，属于"冲突：你要的结果没达成，但环境是好的"）。
NODE_STATUS = {
    **KCTL_STATUS,
    "MISSING_DEPENDENCY": 503,
    "PERMISSION": 403,
    "START_FAILED": 500,
    "RESTART_FAILED": 500,
    "STOP_FAILED": 500,
    "ROLLED_BACK": 409,
    "ROLLBACK_FAILED": 500,
}


#: 端口放行/撤销的 code → HTTP。
#:   PARTIAL_APPLY / NOT_VERIFIED → 409（"你要的结果没完全达成，但机器状态是自洽的"）
#:   NO_FIREWALL → 503（这台机器没有主机防火墙可改，不是参数错）
#:   PERMISSION → 403（要 root）
FIREWALL_STATUS = {
    **KCTL_STATUS,
    "NO_FIREWALL": 503,
    "PERMISSION": 403,
    "PARTIAL_APPLY": 409,
    "NOT_VERIFIED": 409,
    "APPLY_FAILED": 500,
}


def _firewall_api_error(e, action: str, node: str, port: int) -> ApiError:
    """放行/撤销失败：detail 里带上**完整**三态现场（前端只画，不再猜）。"""
    data = e.detail if isinstance(e.detail, dict) else {}
    payload = hy2._firewall_payload(data, action, node, port,
                                    hy2._str(data.get("proto")) or "udp", str(e.code))
    payload["state"] = str(e.code)          # 外层 code 更可靠（data.code 可能缺）
    label = hy2.FIREWALL_STATES.get(str(e.code)) or {}
    payload["state_label"] = label.get("label", "失败")
    payload["state_tone"] = label.get("tone", "bad")
    payload["kctl"] = {"code": str(e.code), "message": e.message}
    msg = (f"内核拒绝{hy2.FIREWALL_ACTION_LABELS.get(action, action)} "
           f"{('端口 %d' % port) if port else (node or '')}（{e.code}）："
           f"{e.message or '没有给出原因'}")
    if payload.get("kernel_error") and payload["kernel_error"] not in msg:
        msg += f"｜内核原文：{payload['kernel_error']}"
    return ApiError(FIREWALL_STATUS.get(e.code, 500), str(e.code).lower(), msg, payload)


def _node_api_error(e, action: str, node: str) -> ApiError:
    """启停失败的 ApiError：detail 里带上**完整**三态现场（前端只画，不再猜）。"""
    data = e.detail if isinstance(e.detail, dict) else {}
    payload = hy2._node_action_payload({**data}, action, node)
    # 内核 payload 里的 code 有时在 data.code，有时只有外层 code —— 以外层为准更可靠
    payload["state"] = str(e.code)
    payload["kctl"] = {"code": str(e.code), "message": e.message}
    label = hy2.NODE_ACTION_LABELS.get(action, action)
    msg = f"内核拒绝{label}节点 {node}（{e.code}）：{e.message or '没有给出原因'}"
    err = payload.get("kernel_error") or ""
    if err and err not in msg:
        msg += f"｜内核原文：{err}"
    return ApiError(NODE_STATUS.get(e.code, 500), str(e.code).lower(), msg, payload)


def _kctl_api_error(e, what: str) -> ApiError:
    """把 kctl 的 CliError 翻成 ApiError（状态码分档 + 内核原文一个都不丢）。"""
    from . import kernelcli
    status = SHUNT_STATUS.get(e.code, 500)
    data = e.detail if isinstance(e.detail, dict) else {}
    detail: dict = {"kctl_code": e.code, "kctl_message": e.message}
    errors = data.get("errors") if isinstance(data.get("errors"), list) else []
    if errors:
        detail["errors"] = [str(x) for x in errors][:20]

    # apply 的五态：把"已回滚/回滚失败"的现场原样给前端（它要分三种颜色显示）
    if e.code in _APPLY_CODES:
        node = hy2._str(data.get("name"))
        unit = hy2._str(data.get("unit")) or (f"hysteria-server@{node}.service" if node else "")
        file = hy2._str(data.get("file"))
        backup = hy2._str(data.get("rollback_backup"))
        detail.update({
            "action": "apply",
            "state": hy2._str(data.get("code")) or e.code,
            "state_label": (hy2.SHUNT_APPLY_STATES.get(hy2._str(data.get("code")))
                            or {}).get("label", e.code),
            "unit": unit,
            "file": file,
            "validated": bool(data.get("validated")),
            "preflight": hy2._str(data.get("preflight")),
            "preflight_detail": hy2._str(data.get("preflight_detail")),
            "restarted": bool(data.get("restarted")),
            "rolled_back": bool(data.get("rolled_back")),
            "rollback_backup": backup,
            "failed_config_backup": hy2._str(data.get("failed_config_backup")),
            "unit_state": hy2._str(data.get("unit_state")),
            "final_state": hy2._str(data.get("final_state")),
            "kernel_error": hy2._str(data.get("kernel_error")),
            "manual_command": (f"cp {backup} {file} && systemctl restart {unit}"
                               if (backup and file and unit) else ""),
            "log_tail": [str(x) for x in (data.get("log_tail") or [])][-20:],
            "message": e.message,
        })

    msg = f"内核拒绝{what}（{e.code}）：{e.message or '没有给出原因'}"
    kernel_error = detail.get("kernel_error") or ""
    if kernel_error:
        # ROLLED_BACK / ROLLBACK_FAILED 的关键信息就是内核原文。内核自己的 message
        # 通常已经带了一遍（"内核原文: FATAL …"），那就只补没提到的那半句，
        # 免得同一句话在界面上出现两次。
        if kernel_error not in msg:
            msg += f"｜内核原文：{kernel_error}"
    elif detail.get("errors"):
        msg += "｜" + "；".join(str(x) for x in detail["errors"][:5])
    return ApiError(status, str(e.code).lower(), msg, detail)


def _require_shunt_role() -> None:
    """角色闸门：client 角色 403（**在参数校验之前**，不查 kctl、不碰文件）。"""
    role_mod.require_capability("nodes.manage")


def _require_shunt_write(what: str) -> dict:
    """写端点的公共闸门：kctl 在不在 → capabilities 里四条写命令是否 supported。

    位置很关键：它**在参数校验之后**调用。校验失败时一次 kctl 都不跑（连
    `capabilities` 都不查），这样"填错了"的响应又快又能断言"零调用"。
    """
    role_mod.require_capability("nodes.manage")
    avail = hy2.shunt_write_availability()
    if not avail["available"]:
        raise ApiError(503 if not avail.get("kctl") else 409,
                       "shunt_unavailable", avail["reason"],
                       {"kctl": avail.get("kctl") or "", "ops": avail.get("ops")})
    return avail


def _audit(ctx, req: Request, action: str, target: str, detail: dict) -> None:
    db = getattr(ctx, "db", None)
    if db is None:
        return
    db.audit((req.ctx.get("user") or {}).get("username", ""), action,
             target=target, ip=req.client_ip, detail=detail)


#: 中继写命令的 code → HTTP（在内核 KCTL_STATUS 之上的补充）
#:
#:   * `PERMISSION`      —— 内核 `_kctl_require_root` 的 code（不是 PERMISSION_DENIED）
#:   * `BACKUP_FAILED`   —— 写前备份失败（内核拒绝写，不是我们写坏了）→ 500
#:   * `ROLLED_BACK`     —— apply 失败但已回滚（环境是好的）→ 409
#:   * `ROLLBACK_FAILED` —— 回滚后仍不 active（要人工）→ 500
#:   * `APPLY_FAILED`    —— 第一次下发就失败（没有备份可回滚）→ 500
#:   * `MISSING_DEPENDENCY` —— kctl 缺失 / 本机没有 systemd → 503
RELAY_STATUS = {
    **KCTL_STATUS,
    "MISSING_DEPENDENCY": 503,
    "PERMISSION": 403,
    "BACKUP_FAILED": 500,
    "APPLY_FAILED": 500,
    "STOP_FAILED": 500,
    "ROLLED_BACK": 409,
    "ROLLBACK_FAILED": 500,
}

#: apply 会走到的那几个 code（这几种失败的 detail 要把三态字段全带上）
_RELAY_APPLY_CODES = ("VALIDATION_FAILED", "BACKUP_FAILED", "APPLY_FAILED",
                      "STOP_FAILED", "ROLLED_BACK", "ROLLBACK_FAILED",
                      "MISSING_DEPENDENCY")


def _require_relay_write(what: str) -> dict:
    """中继写端点的公共闸门：角色 → kctl 在不在 → capabilities 里四条写命令是否 supported。

    位置很关键：它**在参数校验之后**调用。校验失败时一次 kctl 都不跑。
    """
    role_mod.require_capability(hy2.relay_write_capability())
    avail = hy2.relay_write_availability()
    if not avail["available"]:
        raise ApiError(503 if not avail.get("kctl") else 409,
                       "relay_write_unavailable", avail["reason"],
                       {"kctl": avail.get("kctl") or "",
                        "ops": {k: v for k, v in (avail.get("ops") or {}).items()}})
    return avail


def _relay_api_error(e, what: str) -> ApiError:
    """把内核 CliError 翻成 ApiError：三种结果（冲突 / 已回滚 / 失败）的现场一个都不丢。"""
    status = RELAY_STATUS.get(e.code, 500)
    data = e.detail if isinstance(e.detail, dict) else {}
    detail: dict = {"kctl_code": e.code, "kctl_message": e.message}
    errors = data.get("errors") if isinstance(data.get("errors"), list) else []
    if errors:
        detail["errors"] = [str(x) for x in errors][:20]

    # 映射表的"为什么不行"：冲突的那条 / 被占的端口
    if isinstance(data.get("conflict_with"), dict):
        c = data["conflict_with"]
        detail["conflict_with"] = {
            "index": hy2._int(c.get("index")),
            "proto": hy2._str(c.get("proto")),
            "local": hy2._str(c.get("local")) or hy2._str(c.get("listen")),
            "remote": hy2._str(c.get("remote")),
        }
    for key in ("local", "remote", "proto", "index", "count", "port_check",
                "backup", "conf_file"):
        if data.get(key) not in (None, ""):
            detail[key] = data[key]

    # apply 的三态：成功 / 已回滚（带 kernel_error）/ 回滚失败（带手工命令）
    if e.code in _RELAY_APPLY_CODES and any(
            k in data for k in ("final_state", "rolled_back", "generated", "service")):
        payload = hy2._relay_apply_payload({**data, "code": hy2._str(data.get("code")) or e.code},
                                           [])
        detail.update({
            "action": "apply",
            "state": e.code,
            "state_label": payload["state_label"],
            "state_tone": payload["state_tone"],
            "state_what": payload["state_what"],
            "applied": payload["applied"],
            "restarted": payload["restarted"],
            "stopped": payload["stopped"],
            "rolled_back": payload["rolled_back"],
            "final_state": payload["final_state"],
            "generated": payload["generated"],
            "service": payload["service"],
            "backup": payload["backup"],
            "conf_file": payload["conf_file"],
            "failed_config_backup": payload["failed_config_backup"],
            "kernel_error": payload["kernel_error"],
            "manual_command": payload["manual_command"],
            "log_tail": payload["log_tail"],
            "message": e.message,
        })

    msg = f"内核拒绝{what}（{e.code}）：{e.message or '没有给出原因'}"
    kernel_error = hy2._str(detail.get("kernel_error"))
    if kernel_error and kernel_error not in msg:
        msg += f"｜内核原文：{kernel_error}"
    elif detail.get("errors"):
        msg += "｜" + "；".join(str(x) for x in detail["errors"][:5])
    return ApiError(status, str(e.code).lower(), msg, detail)


def _register_relay(router, ctx: Ctx) -> None:
    """中继映射的增删 + 应用 + 探测（**全部只透传 kctl**，PCC 不碰文件、不碰 systemd）。

    用户原话："中继这个功能我不知道怎么用，需要三台服务器吗？希望能在 Web 界面上直观使用。"
    所以这里把「三步向导」要的动作补齐：
      1. 服务端状态 → `GET .../relay/mapping`（只读）
      2. 映射表     → `POST/DELETE .../relay/mapping`（写 relay.conf，不重启）
                      + `POST .../relay/probe`（只读探测"从服务端看"的目标通不通）
      3. 应用       → `POST .../relay/apply`（唯一会重启中继客户端的端点）
    """

    @router.get("/api/client/hysteria2/relay/mapping")
    def hysteria2_relay_mapping_list(req: Request):
        """只读：映射明细 + 服务端状态 + 三步向导状态 + 写能力（缺能力就置灰 + 原因）。"""
        from . import kernelcli
        try:
            data = hy2.relay_mapping_list()
        except kernelcli.CliError as e:
            raise _relay_api_error(e, "读取中继映射") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"读取中继映射失败：{type(e).__name__}: {e}") from None
        data["ops"] = hy2.relay_write_availability()
        data["wizard"] = hy2.relay_wizard(data, data["ops"])
        data["protos"] = [{"id": p, "note": hy2.RELAY_PROTO_NOTES[p]}
                          for p in hy2.RELAY_PROTOS]
        data["apply_states"] = hy2.RELAY_APPLY_STATES
        data["probe_states"] = hy2.RELAY_PROBE_STATES
        return data

    @router.post("/api/client/hysteria2/relay/mapping", auth="admin")
    def hysteria2_relay_mapping_add(req: Request):
        """加一条映射（`kctl server relay mapping add --local … --remote … --proto …`）。

        幂等：同一条映射重复添加 → `added:false` + 200（内核没有重复写入）。
        本地端口被占 / 已指向别的远端 → 409（detail 里带 `conflict_with` 或 `port_check`）。
        **不重启**：`applied:false`，要让映射生效必须再调 `.../relay/apply`。
        """
        role_mod.require_capability(hy2.relay_write_capability())
        body = req.json({})
        body = body if isinstance(body, dict) else {}
        values, errors = hy2.validate_relay_mapping_add(body)
        if errors:
            # 校验失败**一次 kctl 都不调**：这是"用户填错了"，不是"内核拒绝了"
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors,
                            "values": {k: values.get(k) for k in ("local", "remote", "proto")}})
        _require_relay_write("加中继映射")
        from . import kernelcli
        try:
            result = hy2.relay_mapping_add(values)
        except kernelcli.CliError as e:
            err = _relay_api_error(e, "加中继映射")
            _audit(ctx, req, "hysteria2.relay.mapping.add",
                   target=f"hysteria2/relay/{values['local']}",
                   detail={"ok": False, "code": e.code, "local": values["local"],
                           "remote": values["remote"], "proto": values["proto"]})
            raise err from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"加中继映射失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.relay.mapping.add",
               target=f"hysteria2/relay/{values['local']}",
               detail={"ok": True, "added": result["added"], "index": result["index"],
                       "local": result["local"], "remote": result["remote"],
                       "proto": result["proto"], "backup": result["backup"],
                       "command": result["command"]})
        return result

    @router.delete("/api/client/hysteria2/relay/mapping", auth="admin")
    def hysteria2_relay_mapping_remove(req: Request):
        """删一条映射（`--index N` 与 `--local P` 二选一；body 或 query 都收）。

        越界/不存在 → 404；**不重启**（删完要调 apply 才生效；删掉最后一条时 apply 会停掉中继客户端）。
        """
        role_mod.require_capability(hy2.relay_write_capability())
        body = req.json({})
        body = dict(body) if isinstance(body, dict) else {}
        for key in ("index", "local"):
            if body.get(key) in (None, "") and req.q(key):
                body[key] = req.q(key)
        values, errors = hy2.validate_relay_mapping_remove(body)
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors,
                            "values": {k: values.get(k) for k in ("index", "local")}})
        _require_relay_write("删除中继映射")
        from . import kernelcli
        try:
            result = hy2.relay_mapping_remove(values)
        except kernelcli.CliError as e:
            err = _relay_api_error(e, "删除中继映射")
            _audit(ctx, req, "hysteria2.relay.mapping.remove",
                   target=f"hysteria2/relay/{values.get('index') or values.get('local')}",
                   detail={"ok": False, "code": e.code})
            raise err from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"删除中继映射失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.relay.mapping.remove",
               target=f"hysteria2/relay/{values.get('index') or values.get('local')}",
               detail={"ok": True, "index": result["index"], "count": result["count"],
                       "removed": result["removed"], "backup": result["backup"],
                       "command": result["command"]})
        return result

    @router.post("/api/client/hysteria2/relay/apply", auth="admin")
    def hysteria2_relay_apply(req: Request):
        """**单独一步**：生成配置 → 写单元 → 重启 → 轮询确认 active（失败自动回滚）。

        三态对外表现：200 已生效（`generated` 里有配置摘要）/ 409 已回滚（带 `kernel_error`）/
        500 回滚失败或第一次下发就失败（带 `backup`/`manual_command`）。
        `relay.conf` 0 条映射时终态是**已停止**：200 + `state=stopped` + `final_state=inactive`。
        """
        role_mod.require_capability(hy2.relay_write_capability())
        body = req.json({})
        values, errors = hy2.validate_relay_apply(body if isinstance(body, dict) else {})
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors), {"errors": errors})
        _require_relay_write("应用中继配置")
        from . import kernelcli
        try:
            result = hy2.relay_apply(values)
        except kernelcli.CliError as e:
            err = _relay_api_error(e, "应用中继配置")
            _audit(ctx, req, "hysteria2.relay.apply", target="hysteria2/relay",
                   detail={"ok": False, "code": e.code,
                           "kernel_error": (err.detail or {}).get("kernel_error", ""),
                           "final_state": (err.detail or {}).get("final_state", "")})
            raise err from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"应用中继配置失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.relay.apply", target="hysteria2/relay",
               detail={"ok": True, "state": result["state"],
                       "applied": result["applied"], "stopped": result["stopped"],
                       "final_state": result["final_state"],
                       "generated": {k: result["generated"].get(k) for k in
                                     ("tcp", "udp", "obfs", "ech", "hop", "sha256")},
                       "command": result["command"]})
        return result

    @router.post("/api/client/hysteria2/relay/probe")
    def hysteria2_relay_probe(req: Request):
        """探测「从服务端看」的目标可达性（`kctl server relay probe`，只读）。

        结论三态：`ok`（TCP 真连上）/ `sent_only`（UDP 只证明去程包已发出）/ `unreachable`。
        **"不通"也是 200**：探测确实跑完了，只是结论是不通（前端画红色 + evidence）。
        只有参数错 / 缺 kctl 才会 4xx/5xx。
        """
        body = req.json({})
        body = body if isinstance(body, dict) else {}
        values, errors = hy2.validate_relay_probe(body)
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors,
                            "values": {k: values.get(k) for k in ("host", "port", "proto")}})
        from . import kernelcli
        try:
            result = hy2.relay_probe(values)
        except kernelcli.CliError as e:
            raise _relay_api_error(e, "探测中继目标") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"探测中继目标失败：{type(e).__name__}: {e}") from None
        return result

    @router.post("/api/client/hysteria2/relay/client-config")
    def hysteria2_relay_client_config(req: Request):
        """生成「在你电脑上跑」的**转发客户端配置**（`client-relay.yaml`，只读）。

        用户原话："选一个节点，然后再选择一个 IP 和端口……它是不是会生成一个新的客户端配置？
        我是不是还要有，就相当于多了一个新的节点？"

        回答就是这份文件：**不是给客户端 App 新增一个节点**，它是一个独立的转发进程——
        在本机开一个端口，把流量经 HY2 隧道送到"服务端视角"的目标地址。

        * 隧道那一半**原样**来自 `kctl server node export --format hysteria`
          （`reveal:true` 才带 `--reveal`：完整凭据 = 管理员操作 + 写审计）；
        * 没传 `local_port` 时用 `kctl server ports free` 让内核挑一个（只读探测）；
        * PCC 只追加末尾的 `tcpForwarding` / `udpForwarding` 段；
        * **不写任何文件、不重启任何服务、绝不调用 `server relay apply`**。
        """
        body = req.json({})
        body = body if isinstance(body, dict) else {}
        values, errors = hy2.validate_relay_client_config(body)
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors,
                            "values": {k: values.get(k) for k in
                                       ("node", "target", "proto", "local_port")}})
        if values["reveal"]:
            # 完整凭据（节点口令明文）：与 `node export --reveal` 同一口径
            ctx.auth.require_admin(req)
        ops = hy2.export_availability()
        if not ops["ops"]["export"]:
            raise ApiError(409 if ops.get("kctl") else 503, "unsupported",
                           ops["reason"] or "这台机器的 kctl 不支持 `server node export`",
                           {"ops": ops})
        from . import kernelcli
        try:
            result = hy2.relay_client_config(values)
        except kernelcli.CliError as e:
            raise _relay_api_error(e, "生成转发客户端配置") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"生成转发客户端配置失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.relay.client_config",
               target=f"hysteria2/relay/{values['node']}",
               detail={"ok": True, "node": values["node"],
                       "target": result.get("target"),
                       "proto": result.get("proto"),
                       "local_port": result.get("local_port"),
                       "local_port_source": result.get("local_port_source"),
                       "reveal": bool(values["reveal"]),
                       "masked": result.get("masked"),
                       "sha256": (result.get("sha256") or "")[:16],
                       "command": result.get("kctl", {}).get("args")})
        return result


def _register_shunt(router, ctx: Ctx) -> None:
    """出站与分流的三个写命令 + 应用（全部只透传 kctl）。"""

    @router.post("/api/client/hysteria2/shunt/outbound", auth="admin")
    def hysteria2_shunt_outbound_add(req: Request):
        """加一个 socks5 / http 出站（写 yaml 的是内核，PCC 只传参）。"""
        _require_shunt_role()
        body = req.json({})
        values, errors = hy2.validate_outbound(body if isinstance(body, dict) else {})
        if errors:
            # 校验失败**一次 kctl 都不调**：这是"用户填错了"，不是"内核拒绝了"
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors,
                            "values": {k: values.get(k) for k in ("node", "tag", "type", "addr", "port")}})
        _require_shunt_write("加出站")
        from . import kernelcli
        try:
            result = hy2.add_outbound(values)
        except kernelcli.CliError as e:
            raise _kctl_api_error(e, "写出站") from None
        except Exception as e:                   # noqa: BLE001 - 统一收敛成结构化错误
            raise ApiError(500, "internal",
                           f"写出站失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.shunt.outbound.add",
               target=f"hysteria2/{values['node']}/{values['tag']}",
               detail={"type": values["type"], "addr": values["addr"],
                       "port": values["port"], "has_user": bool(values["user"]),
                       # 只记"有没有密码"，绝不记明文
                       "has_pass": bool(values["pass"]),
                       "command": result["command"]})
        return result

    @router.post("/api/client/hysteria2/shunt/rule", auth="admin")
    def hysteria2_shunt_rule_add(req: Request):
        """加一条 ACL 分流规则（`出口(匹配器:值)`，写的是内核那一份实现）。"""
        _require_shunt_role()
        body = req.json({})
        values, errors = hy2.validate_rule(body if isinstance(body, dict) else {})
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors,
                            "values": {k: values.get(k) for k in ("node", "match", "value", "outbound")}})
        _require_shunt_write("加分流规则")
        from . import kernelcli
        try:
            result = hy2.add_rule(values)
        except kernelcli.CliError as e:
            raise _kctl_api_error(e, "写分流规则") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"写分流规则失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.shunt.rule.add",
               target=f"hysteria2/{values['node']}",
               detail={"match": values["match"], "value": values["value"],
                       "outbound": values["outbound"], "added": result["added"],
                       "command": result["command"]})
        return result

    @router.delete("/api/client/hysteria2/shunt/rule", auth="admin")
    def hysteria2_shunt_rule_delete(req: Request):
        """删一条规则（`--index` 与 `--value` 二选一；body 或 query 都收）。"""
        _require_shunt_role()
        body = req.json({})
        body = dict(body) if isinstance(body, dict) else {}
        for key in ("node", "index", "value"):
            if body.get(key) in (None, "") and req.q(key):
                body[key] = req.q(key)
        values, errors = hy2.validate_rule_delete(body)
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors,
                            "values": {k: values.get(k) for k in ("node", "index", "value")}})
        _require_shunt_write("删除分流规则")
        from . import kernelcli
        try:
            result = hy2.delete_rule(values)
        except kernelcli.CliError as e:
            raise _kctl_api_error(e, "删除分流规则") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"删除分流规则失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.shunt.rule.delete",
               target=f"hysteria2/{values['node']}",
               detail={"index": values["index"] or result["index"],
                       "value": values["value"], "rule": result["rule"],
                       "command": result["command"]})
        return result

    @router.post("/api/client/hysteria2/shunt/apply", auth="admin")
    def hysteria2_shunt_apply(req: Request):
        """**单独一步**：静态校验 → 内核预检 → 重启 → 确认 active（失败自动回滚）。

        三态对外表现：200 已生效 / 409 已回滚（带 kernel_error）/
        500 回滚失败（带 rollback_backup + manual_command）。
        """
        _require_shunt_role()
        body = req.json({})
        values, errors = hy2.validate_apply(body if isinstance(body, dict) else {})
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors), {"errors": errors})
        _require_shunt_write("应用分流配置")
        from . import kernelcli
        try:
            result = hy2.apply_shunt(values)
        except kernelcli.CliError as e:
            err = _kctl_api_error(e, "应用分流配置")
            _audit(ctx, req, "hysteria2.shunt.apply",
                   target=f"hysteria2/{values['node']}",
                   detail={"ok": False, "code": e.code,
                           "kernel_error": (err.detail or {}).get("kernel_error", "")})
            raise err from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"应用分流配置失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.shunt.apply",
               target=f"hysteria2/{values['node']}",
               detail={"ok": True, "state": result["state"], "unit": result["unit"],
                       "preflight": result["preflight"], "command": result["command"]})
        return result


def _register_node_ops(router, ctx: Ctx) -> None:
    """节点启停 / 删除（三条写命令的**唯一**路径都是 `kctl server node ...`）。

    为什么这三条要在 Web 里做：用户原话
      "我尝试创建了一个，创建成功了，但它是停止的状态，为什么？"
      "期望：建完能直接启动，并且一目了然。"
    所以：建完提示"未启动" + 一键启动（本文件 `.../node/action`），
    以及节点表上的 启动/停止/重启/删除 按钮。
    **但默认不自动启动** —— 仍然是"先看再动"（建完先看配置/端口，再手点启动）。
    """

    @router.post("/api/client/hysteria2/node/action", auth="admin")
    def hysteria2_node_action(req: Request):
        """启动 / 停止 / 重启某个节点（`kctl server node start|stop|restart --name N`）。

        返回三态（`state` 字段）：
          * `OK`            → 200，`final_state` 是内核亲眼看到的单元状态（active/inactive）
          * `START_FAILED` / `RESTART_FAILED` / `STOP_FAILED`
                           → 500，带 `kernel_error` 原文 + `log_tail` + `final_state`
          * `ROLLED_BACK`  → 409（共用状态机里"失败已回滚"那一态；节点启停不改配置，
                             目前不会出现，但一旦内核加了自动回滚就必须如实呈现）
        """
        role_mod.require_capability("nodes.manage")
        body = req.json({})
        values, errors = hy2.validate_node_action(body if isinstance(body, dict) else {})
        if errors:
            # 参数问题**一次 kctl 都不调**
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors, "values": values})
        action, node = values["action"], values["node"]
        from . import kernelcli
        try:
            result = hy2.node_action(values)
        except kernelcli.CliError as e:
            err = _node_api_error(e, action, node)
            _audit(ctx, req, f"hysteria2.node.{action}",
                   target=f"hysteria2/{node}",
                   detail={"ok": False, "code": e.code,
                           "kernel_error": (err.detail or {}).get("kernel_error", ""),
                           "final_state": (err.detail or {}).get("final_state", "")})
            raise err from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"{hy2.NODE_ACTION_LABELS.get(action, action)}节点失败："
                           f"{type(e).__name__}: {e}") from None
        _audit(ctx, req, f"hysteria2.node.{action}",
               target=f"hysteria2/{node}",
               detail={"ok": True, "state": result["state"],
                       "final_state": result["final_state"],
                       "changed": result["changed"],
                       "unit": result["unit"], "command": result["command"]})
        return result

    @router.post("/api/client/hysteria2/node/delete", auth="admin")
    def hysteria2_node_delete(req: Request):
        """删除节点（`kctl server node delete --name N`；内核先备份再删，幂等）。

        为什么单独一条而不是复用 `.../node/action`：删除是**不可逆**的破坏性操作，
        护栏参数（`confirm: "DELETE"`）与前端的影响预览只挂在它身上，混进启停里
        容易让"手滑点一下"变成删节点。
        """
        role_mod.require_capability("nodes.manage")
        body = req.json({})
        values, errors = hy2.validate_node_delete(body if isinstance(body, dict) else {})
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors, "values": values})
        node = values["node"]
        from . import kernelcli
        try:
            result = hy2.node_delete(values)
        except kernelcli.CliError as e:
            raise _kctl_api_error(e, "删除节点") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"删除节点失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.node.delete",
               target=f"hysteria2/{node}",
               detail={"removed": result["removed"], "backup": result["backup"],
                       "removed_paths": result["removed_paths"][:10],
                       "command": result["command"]})
        return result


def _require_firewall_write(what: str) -> dict:
    """写端点的公共闸门：角色 → kctl 在不在 → capabilities 里 allow|deny 是否 supported。

    与 `_require_shunt_write` 同一位置策略：**参数校验之后**调用，填错了零 kctl 调用。
    """
    role_mod.require_capability("nodes.manage")
    avail = hy2.firewall_ops_availability()
    if not avail["available"]:
        raise ApiError(503 if not avail.get("kctl") else 409,
                       "firewall_write_unavailable", avail["reason"],
                       {"kctl": avail.get("kctl") or "",
                        "ops": {a: v["supported"] for a, v in (avail.get("ops") or {}).items()},
                        "cloud_security_group": avail.get("cloud_security_group")})
    return avail


def _register_firewall(router, ctx: Ctx) -> None:
    """端口放行 / 撤销放行（`kctl server firewall allow|deny` 的薄透传）。"""

    def _run(req: Request, action: str):
        role_mod.require_capability("nodes.manage")     # client 角色先 403（不查 kctl）
        body = req.json({})
        values, errors = hy2.validate_firewall_op(
            {**(body if isinstance(body, dict) else {}), "action": action})
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors, "values": values})
        _require_firewall_write(hy2.FIREWALL_ACTION_LABELS[action])
        # 只给 node 没给 port：端口取该节点首端口（内核数据，不猜）。解析失败就是参数问题，
        # 这里直接 4xx，**一次写命令都不发**。
        port, perr = hy2.firewall_resolve_port(values)
        if perr or not port:
            raise ApiError(404 if perr.startswith("节点不存在") else 400,
                           "bad_request", perr or "拿不到端口",
                           {"errors": [perr or "拿不到端口"], "values": values})
        values["port"] = port
        from . import kernelcli
        try:
            result = hy2.firewall_apply(values)
        except kernelcli.CliError as e:
            err = _firewall_api_error(e, action, values["node"], values["port"])
            _audit(ctx, req, f"hysteria2.firewall.{action}",
                   target=f"hysteria2/{values['node'] or ('port:' + str(values['port']))}",
                   detail={"ok": False, "code": e.code,
                           "port": values["port"], "proto": values["proto"],
                           "kernel_error": (err.detail or {}).get("kernel_error", "")})
            raise err from None
        except Exception as e:                    # noqa: BLE001
            raise ApiError(500, "internal",
                           f"{hy2.FIREWALL_ACTION_LABELS[action]}失败："
                           f"{type(e).__name__}: {e}") from None
        _audit(ctx, req, f"hysteria2.firewall.{action}",
               target=f"hysteria2/{values['node'] or ('port:' + str(values['port']))}",
               detail={"ok": result.get("ok"), "state": result.get("state"),
                       "port": result.get("port"), "proto": result.get("proto"),
                       "backend": result.get("backend"),
                       "backends_active": result.get("backends_active"),
                       "changed": result.get("changed"),
                       "applied": len(result.get("applied") or []),
                       "skipped": len(result.get("skipped") or []),
                       "failed": len(result.get("failed") or []),
                       "backup": result.get("backup") or "",
                       "command": result.get("command")})
        return result

    @router.post("/api/client/hysteria2/firewall/allow", auth="admin")
    def hysteria2_firewall_allow(req: Request):
        """放行本机防火墙的端口（`kctl server firewall allow --port P --proto ...`）。

        body：`{node?, port?, proto?}` —— node 与 port 至少给一个；只给 node 时端口取
        该节点的首端口（端口跳跃时宿主侧只需要它）。proto 默认 udp（HY2 是 QUIC/UDP）。
        返回三态 + 影响预览 + 云安全组提示；**幂等**：重复放行 → `changed:false`。
        """
        return _run(req, "allow")

    @router.post("/api/client/hysteria2/firewall/deny", auth="admin")
    def hysteria2_firewall_deny(req: Request):
        """撤销放行（`kctl server firewall deny --port P --proto ...`）。

        只删带 `pcc-auto-<port>` 标记的规则：你手加的规则一条都不动（内核保证）。
        幂等：本来没有 → `changed:false` + skipped(not_present) + 200。
        """
        return _run(req, "deny")


def _register_ports(router, ctx: Ctx) -> None:
    """端口自动挑选 / 端口校验（建节点表单的两个只读辅助端点）。

    为什么由**后端**探测而不是前端猜：端口占用是"这台机器此刻的事实"
    （ss 口径 + 已有节点的 yaml 区间 + 真 bind 一次），只有跑在目标机器上的
    PCC 后端看得到；前端做的只是把结果画出来。两个端点都**只读**、都不写文件，
    真正写 /etc/hysteria 的仍然只有 `POST /api/client/hysteria2/node`。
    """

    @router.post("/api/client/hysteria2/ports/free", auth="admin")
    def hysteria2_ports_free(req: Request):
        """「填个数 → 自动挑选」：`kctl server ports free --count N`（内核唯一实现）。"""
        role_mod.require_capability("nodes.manage")
        body = req.json({})
        body = body if isinstance(body, dict) else {}
        count = hy2._int(body.get("count"))
        if not (1 <= count <= 100):
            raise ApiError(400, "bad_request",
                           f"「要几个端口」要是 1-100 的整数（内核 --hop-count 的上限就是 100），"
                           f"收到 {body.get('count')!r}")
        min_port = body.get("min")
        max_port = body.get("max")
        proto = hy2._str(body.get("proto")) or "both"
        try:
            data = hy2.find_free_ports(count, min_port or None, max_port or None, proto)
        except Exception as e:                   # noqa: BLE001 - 统一收敛成结构化错误
            from . import kernelcli
            if isinstance(e, kernelcli.CliError):
                status = KCTL_STATUS.get(e.code, 500)
                detail = {"kctl_code": e.code, "kctl_message": e.message}
                if isinstance(e.detail, dict):
                    detail.update({k: e.detail[k] for k in
                                   ("skipped", "skipped_count", "suggestion",
                                    "base", "count") if k in e.detail})
                msg = (e.message if e.code == "CONFLICT"
                       else f"自动挑选端口失败（{e.code}）：{e.message or '没有给出原因'}")
                if e.code == "UNSUPPORTED":
                    status = 409
                raise ApiError(status, e.code.lower(), msg, detail) from None
            raise ApiError(500, "internal",
                           f"自动挑选端口失败：{type(e).__name__}: {e}") from None
        return {
            "ok": True,
            "range": hy2._str(data.get("range")),
            "start": hy2._int(data.get("start")),
            "end": hy2._int(data.get("end")),
            "count": hy2._int(data.get("count")) or count,
            "scanned_ms": data.get("scanned_ms"),
            "skipped": data.get("skipped") or [],
            "skipped_count": data.get("skipped_count", 0),
            "methods": data.get("methods") or [],
            "proto": hy2._str(data.get("proto")) or proto,
            "base": data.get("base") or [],
            "avoided_node_ranges": data.get("avoided_node_ranges") or [],
            "attempts": data.get("attempts"),
            "requested": data.get("requested") or {"count": count},
        }

    @router.post("/api/client/hysteria2/ports/check", auth="admin")
    def hysteria2_ports_check(req: Request):
        """端口校验：范围、与本机已有节点的区间冲突、与真实占用冲突、与跳跃起点联动。"""
        role_mod.require_capability("nodes.manage")
        body = req.json({})
        body = body if isinstance(body, dict) else {}
        raw = body.get("port")
        if raw in (None, ""):
            raise ApiError(400, "bad_request", "缺少 port（要校验的端口）")
        try:
            port = int(str(raw).strip())
        except (TypeError, ValueError):
            raise ApiError(400, "bad_request", f"端口要是整数，收到 {raw!r}") from None
        result = hy2.check_port(port, body.get("hop_start"), body.get("hop_end"))
        return result


def _register_create(router, ctx: Ctx) -> None:

    @router.get("/api/client/hysteria2/node/certificates")
    def hysteria2_node_certificates(req: Request):
        """本机已有证书候选（给"用真证书"下拉用）。只读，不写任何文件。

        两个清单，口径是"**PCC 现在能不能把这对文件复制进 /etc/hysteria**"：
          * `candidates[]` —— 能用的（默认候选，点了就能成）；
          * `blocked[]`    —— 证书本身没问题、但当前进程读不到/复制不了的那批
            （例如 `/home/web/certs/*` 属主 web、目录 700）。**仍然列出来**并写明
            原因，前端把它们标灰——不让用户点了才发现"证书复制失败"。
        """
        from . import certs as certs_mod
        try:
            found = certs_mod.usable_certs()
        except Exception as e:                   # noqa: BLE001 - 扫描失败不该 500
            return {"candidates": [], "blocked": [],
                    "reason": f"证书扫描失败：{type(e).__name__}: {e}",
                    "scanned_at": int(time.time())}
        items = [{
            "domain": c.domain,
            "cert_path": c.cert_path,
            "key_path": c.key_path,
            "days_left": c.days_left,
            "trusted_ca": bool(c.trusted_ca),
            "self_signed": bool(c.self_signed),
            "source_dir": c.source_dir,
        } for c in found]
        try:
            blocked = certs_mod.blocked_certs()
        except Exception as e:                   # noqa: BLE001 - 标灰清单失败不该让整个下拉挂掉
            blocked = []
            scan_err = f"（不可用证书清单没读出来：{type(e).__name__}: {e}）"
        else:
            scan_err = ""
        reason = ("" if items else
                  "本机没扫到「可信且带私钥」的证书；建节点请用域名走自签")
        if scan_err:
            reason = (reason + scan_err).strip()
        return {
            "candidates": items,
            # 不可用但**列出来**的那批（前端标灰 + 显示 reason）
            "blocked": blocked,
            "reason": reason,
            "scanned_at": int(time.time()),
        }

    @router.post("/api/client/hysteria2/node", auth="admin")
    def hysteria2_node_create(req: Request):
        # 建节点是**服务端**的活：client 角色没有 nodes.manage，直接 403 说清楚，
        # 而不是让 kctl 在客户端机器上回一句 systemd/路径错误。
        role_mod.require_capability("nodes.manage")
        body = req.json({})
        values, errors = hy2.validate_create(body if isinstance(body, dict) else {})
        if errors:
            # 校验失败**不调 kctl**：这是"用户填错了"，不是"内核拒绝了"。
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors, "values": {
                               k: values.get(k) for k in ("name", "port", "domain")}})

        avail = hy2.create_availability()
        if not avail["available"]:
            raise ApiError(503 if not avail.get("kctl") else 409,
                           "create_unavailable", avail["reason"],
                           {"kctl": avail.get("kctl") or ""})

        # 旧 kctl 的降级路径：用户填了这台机器的 kctl 不认的开关（--hop / --ech /
        # --congestion / --bbr-profile）→ 明确拒绝并说清要升级什么，
        # **不静默丢弃**（否则用户以为开了端口跳跃，实际是单端口）。
        missing = hy2.unsupported_requested(values, avail)
        if missing:
            labels = "、".join(f"{m['label']}（{m['flag']}）" for m in missing)
            raise ApiError(409, "option_unsupported",
                           f"这台机器上的 kctl.sh 不支持这些建节点选项：{labels}。"
                           f"{missing[0]['reason']}",
                           {"unsupported": missing,
                            "kctl": avail.get("kctl") or "",
                            "kctl_options": avail.get("options") or []})

        try:
            result = hy2.create_node(values)
        except Exception as e:                   # noqa: BLE001 - 统一收敛成结构化错误
            from . import kernelcli
            if isinstance(e, kernelcli.CliError):
                status = KCTL_STATUS.get(e.code, 500)
                detail = {"kctl_code": e.code, "kctl_message": e.message}
                data = e.detail if isinstance(e.detail, dict) else {}
                errs = data.get("errors") if isinstance(data.get("errors"), list) else []
                if errs:
                    detail["errors"] = [str(x) for x in errs][:20]
                msg = f"内核拒绝建节点（{e.code}）：{e.message or '没有给出原因'}"
                if errs:
                    msg += "｜" + "；".join(str(x) for x in errs[:5])
                raise ApiError(status, e.code.lower(), msg, detail) from None
            raise ApiError(500, "internal", f"建节点失败：{type(e).__name__}: {e}") from None

        db = getattr(ctx, "db", None)
        if db is not None:
            db.audit(req.ctx["user"]["username"], "hysteria2.node.create",
                     target=f"hysteria2/{values['name']}",
                     ip=req.client_ip,
                     detail={"port": values["port"], "domain": values["domain"],
                             "cert": values["cert"], "obfs": bool(values["obfs"]),
                             "bandwidth": values["bandwidth"],
                             # 四个可选能力也进审计：端口跳跃/ECH 改的是内核侧防火墙与证书，
                             # 事后要能查"谁在什么时候开的"
                             "hop": values.get("hop", ""),
                             "hop_count": values.get("hop_count", 0),
                             "ech": values.get("ech", ""),
                             "ech_mode": values.get("ech_mode", ""),
                             "ech_public_name": values.get("ech_public_name", ""),
                             "ech_domain": values.get("ech_domain", ""),
                             "congestion": values.get("congestion", ""),
                             "bbr_profile": values.get("bbr_profile", ""),
                             "command": result["command"]})
        # 建完立刻刷新能力缓存之外的东西没有；但节点列表会在前端下一次 overview 里更新
        return result


def _register_doctor(router, ctx: Ctx) -> None:
    """HY2 一键体检（**纯只读**，一次调用读全 14 项）。

    用户原话："…但要有很高的防呆，而且要足够简洁。" 所以这一层只做三件事：
      1. 透传 `kctl server doctor [--name N] --json`（PCC 不认识任何检查项的实现）；
      2. 把内核的 level/fix 归一化成前端模型（同时把 unknown 的 fix 强制降级为 none）；
      3. kctl 缺失/旧版 → 200 + `available:false` + 原因（不假装"没有问题"）。
    """

    @router.get("/api/client/hysteria2/doctor")
    def hysteria2_doctor(req: Request):
        node = (req.q("node") or "").strip()
        if node and not hy2.NODE_NAME_RE.match(node):
            raise ApiError(400, "bad_request",
                           f"节点名不合法（要求 {hy2.NODE_NAME_RE.pattern}）：{node!r}")
        from . import kernelcli
        try:
            return hy2.doctor(node or None)
        except kernelcli.CliError as e:
            raise _kctl_api_error(e, "体检") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"体检失败：{type(e).__name__}: {e}") from None


def _register_share(router, ctx: Ctx) -> None:
    """单节点导出 / 订阅链接 / 中继服务端（**全部只透传 kctl**，PCC 不生成也不写配置）。

    背景（用户原话）：
      * 「能给同一份节点配置生成不同客户端的配置/拉取链接 —— 我要在 M/SB/X 里连这个 HY2 节点」
      * 「开了 ECH 只能用它自己的客户端连」（实测不成立：不带 ECH 也连得上，只是 SNI 明文；
        所以这里按"能不能携带 tls.ech"分卡片，而不是"非 hysteria 全灰"）
      * 「中继服务端这边什么都没有」（根因：内核以前没有写 relay-server.conf 的命令，
        PCC 第 1 步只能空白；现在有 `kctl server relay server set` 了）
    """

    @router.get("/api/client/hysteria2/node/export")
    def hysteria2_node_export(req: Request):
        """只读：一份节点配置 → hysteria/mihomo/sing-box/xray 片段 + 分享链接。

        `?node=&format=&host=&reveal=1`。**默认脱敏**（四份配置 + `hysteria2://` 链接里的
        口令都只留前缀）；`reveal=1` 才会让内核给完整凭据 —— 这一步是**管理员操作**
        （非 admin → 403），并写一条审计 `auth.node_export_reveal`（谁、哪个节点、哪种格式）。
        能力缺失 → 409 + ops.reason（前端置灰并显示原因），不编造配置。
        """
        values, errors = hy2.validate_node_export(
            {"node": req.q("node"), "format": req.q("format") or "all",
             "host": req.q("host"), "reveal": req.q_bool("reveal")})
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors), {"errors": errors})
        if values["reveal"]:
            # 完整凭据 = 节点口令明文：照 api_clients 的口径，非管理员直接 403 并留审计。
            ctx.auth.require_admin(req)
        ops = hy2.export_availability()
        if not ops["ops"]["export"]:
            raise ApiError(409, "unsupported", ops["reason"] or "这台机器的 kctl 不支持导出",
                           {"ops": ops})
        from . import kernelcli
        try:
            result = hy2.node_export(values, caps=None)
        except kernelcli.CliError as e:
            raise _kctl_api_error(e, "导出节点配置") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"导出节点配置失败：{type(e).__name__}: {e}") from None
        if values["reveal"]:
            _audit(ctx, req, "auth.node_export_reveal",
                   target=f"hysteria2/node/{values['node']}",
                   detail={"project": hy2.KERNEL, "node": values["node"],
                           "format": values["format"], "host": values.get("host") or "",
                           "revealed": bool(result.get("auth", {}).get("revealed"))})
        return result

    @router.post("/api/client/hysteria2/node/export", auth="admin")
    def hysteria2_node_subscriptions(req: Request):
        """写：生成**订阅/拉取链接**（每种内核一份）。

        * `scope=single`（默认）：内容只含这一个节点（`scope:"single-node"`）；
        * `scope=all`：内容 = 本机全部节点，**只聚合 mihomo / sing-box**（`scope:"all-nodes"`，
          后端逐节点 `server node export` 后只做拼接：一个顶层 `proxies:` / 合并 outbounds）。

        幂等：同节点（或全节点）同格式已发布过 → 返回原链接（`created:false`）。
        内容 = 上面 GET 导出的该格式片段，发布到用户自己的分享服务（可单独 revoke）。
        xray / hysteria 原生给 `supported:false + reason`（xray 核心没有订阅/URL 拉取机制，
        后者只认配置文件/链接），**不给假链接**。
        `ttl_hours` / `max_uses` **必填且 > 0**：`/share/<token>` 无认证，
        "不过期 + 无限次"等于一次点击发布一条永久有效的节点口令。
        """
        role_mod.require_capability(hy2.export_capability())
        body = req.json({})
        body = body if isinstance(body, dict) else {}
        values, errors = hy2.validate_node_export(body)
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors), {"errors": errors})
        sub, sub_errors = hy2.validate_subscription(body)
        if sub_errors:
            raise ApiError(400, "bad_request", "；".join(sub_errors),
                           {"errors": sub_errors,
                            "ttl_presets": hy2.SUBSCRIPTION_TTL_PRESETS,
                            "max_uses_presets": hy2.SUBSCRIPTION_MAX_USES_PRESETS})
        ops = hy2.export_availability()
        if not ops["ops"]["export"]:
            raise ApiError(409, "unsupported", ops["reason"] or "这台机器的 kctl 不支持导出",
                           {"ops": ops})
        from . import kernelcli
        try:
            result = hy2.node_subscriptions({**body, **sub}, caps=None)
        except kernelcli.CliError as e:
            raise _kctl_api_error(e, "生成订阅链接") from None
        except ValueError as e:
            raise ApiError(400, "bad_request", str(e)) from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"生成订阅链接失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.node.subscription",
               target=f"hysteria2/node/{values['node']}",
               detail={"ok": bool(result.get("available")),
                       "created": result.get("created"),
                       "ttl_hours": sub["ttl_hours"], "max_uses": sub["max_uses"],
                       "formats": {k: {"supported": v.get("supported"),
                                       "scope": v.get("scope"),
                                       "token": (v.get("token") or "")[:6] + "…"
                                       if v.get("token") else ""}
                                   for k, v in (result.get("formats") or {}).items()}})
        return result

    @router.get("/api/client/hysteria2/relay/server")
    def hysteria2_relay_server_show(req: Request):
        """只读：中继服务端（relay-server.conf）+ 关联节点的 obfs/ECH/跳跃事实。"""
        from . import kernelcli
        try:
            data = hy2.relay_server_view()
        except kernelcli.CliError as e:
            raise _kctl_api_error(e, "读取中继服务端") from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"读取中继服务端失败：{type(e).__name__}: {e}") from None
        return data

    @router.post("/api/client/hysteria2/relay/server", auth="admin")
    def hysteria2_relay_server_set(req: Request):
        """写：中继服务端（`kctl server relay server set`）。

        这是向导第 1 步从"只读展示"变成"可编辑表单"的后端：内核备份 + 原子写 + 幂等。
        **不重启**：`pending_apply:true`，还要第 3 步「应用」才生效。
        """
        role_mod.require_capability(hy2.relay_write_capability())
        body = req.json({})
        body = body if isinstance(body, dict) else {}
        values, errors = hy2.validate_relay_server_set(body)
        if errors:
            raise ApiError(400, "bad_request", "；".join(errors),
                           {"errors": errors,
                            "values": {k: values.get(k) for k in ("addr", "sni", "from_node")}})
        ops = hy2.relay_server_availability()
        if not ops["ops"]["set"]:
            raise ApiError(409, "unsupported", ops["reason"] or "这台机器的 kctl 不支持写中继服务端",
                           {"ops": ops})
        _require_relay_write("写中继服务端")
        from . import kernelcli
        try:
            result = hy2.relay_server_set(values)
        except kernelcli.CliError as e:
            err = _kctl_api_error(e, "写中继服务端")
            _audit(ctx, req, "hysteria2.relay.server.set", target="hysteria2/relay/server",
                   detail={"ok": False, "code": e.code,
                           "addr": values.get("addr"), "node": values.get("from_node")})
            raise err from None
        except Exception as e:                   # noqa: BLE001
            raise ApiError(500, "internal",
                           f"写中继服务端失败：{type(e).__name__}: {e}") from None
        _audit(ctx, req, "hysteria2.relay.server.set", target="hysteria2/relay/server",
               detail={"ok": True, "changed": result.get("changed"),
                       "addr": result.get("addr"), "node": result.get("node"),
                       "auth_set": result.get("auth_set"),
                       "backup": result.get("backup"),
                       "command": result.get("kctl")})
        return result


def register(router, ctx: Ctx) -> None:

    @router.get("/api/client/hysteria2/overview")
    def hysteria2_overview(req: Request):
        node = (req.q("node") or "").strip()
        if node and not hy2.NODE_NAME_RE.match(node):
            # 先在本机判一次，避免把可疑字符串递给子进程（kctl 自己也会拒）
            raise ApiError(400, "bad_request",
                           f"节点名不合法（要求 {hy2.NODE_NAME_RE.pattern}）：{node!r}")
        try:
            current = role_mod.current()
        except Exception:                      # noqa: BLE001 - 非法角色不该 500
            current = ""
        view = hy2.collect(role=current or None, node=node or None)
        view["requested_node"] = node
        return view

    _register_create(router, ctx)
    _register_doctor(router, ctx)
    _register_node_ops(router, ctx)
    _register_firewall(router, ctx)
    _register_ports(router, ctx)
    _register_shunt(router, ctx)
    _register_relay(router, ctx)
    _register_share(router, ctx)
