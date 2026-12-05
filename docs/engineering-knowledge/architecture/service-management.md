# 服务管理（systemd 单元与重载语义）

```text
核验日期：2026-12-04
证据：四内核仓库代码 + 真机 RN/CC 的 systemctl 实测
档案状态：已核验（单元名与状态为真机实测；重载语义为代码核验）
```

---

## 1. 单元名总表（真机实测）

| 内核 | 服务端单元 | 客户端单元 | RN 状态 | CC 状态 |
|---|---|---|---|---|
| sing-box | `sing-box.service` | `sb-client.service` | active | active |
| mihomo | `mihomo`（`mihomo.service`） | `mihomo-client.service` | active | active |
| xray | `xrayls.service` | `xray-client.service` | active | active |
| hysteria2 | `hysteria-server.service`（默认单节点）+ `hysteria-server@<节点名>.service`（实例） | `hysteria-client.service` | **`hysteria-server@rnhy2-1` active running**；`hysteria-server.service` disabled/inactive | inactive（二进制在，但未配置客户端） |
| 分享 | `proxy-share-service` | — | active | — |
| PCC 自身 | `pcc-server.service` | `pcc-client.service` | active | active |

> ⚠️ hysteria2 是唯一**多实例**内核：default 节点用 `hysteria-server.service`，
> 新建节点用官方模板实例 `hysteria-server@<name>.service`（`hy2-panel-b.sh:1412`）。
> 任何按单元名的批量操作都必须同时覆盖 `hysteria-server@*`。

## 2. 各内核的重载语义（PCC 必须知道，不能一律 restart）

| 内核 | 正常应用变更 | 是否可 reload | 说明 |
|---|---|---|---|
| sing-box | `client.sh reload`（软重载）或 `systemctl restart` | 有软重载 | `src/key` 变更后 `regen_selector` 再 reload |
| mihomo | `apply_change()` = `gen_config()` **全量重建** + `systemctl restart` | 用内核 API 可热重载，但项目脚本走 restart | `env.sh:1522 m_sync_reload` 先试 reload，失败退 restart，失败回滚 |
| xray | `xbd apply`（客户端）/ `genconfig.py --validate-with` + 重启 | 客户端由 `xbd` 决定 | 服务端 `share.sh refresh` 刷新分享内容但不重启 |
| hysteria2 | `systemctl restart hysteria-server[@name]` | 无软重载 | 校验通过才重启（`validate_node_cfg` 先行） |

**硬规则**：PCC 永远调用内核自己的「应用/重载」入口，不自己 `systemctl restart` 拼顺序 ——
因为"先重建配置再重启"的顺序是每个内核自己的约束（mihomo 的顺序错误会产生空配置运行）。

## 3. 各单元的启动约定（代码证据）

| 内核 | ExecStart 要点 | 证据 |
|---|---|---|
| sing-box | `sing-box run -C <conf>`（分片目录） | 安装器写单元 |
| mihomo | `ExecStart=<INSTALL_DIR>/mihomo -d <INSTALL_DIR>/conf`；`Restart=always`；`LimitNOFILE=1048576` | `core_install.sh:789-815` |
| xray | `xrayls -confdir <CONF_DIR>`（**不是** `-c config.json`） | 见 `conf/node.sh:577-585` 的注释：口径必须与单元一致，否则校验永远失败 |
| hysteria2 | `hysteria server -c /etc/hysteria/<node>.yaml` | `hy2-panel-b.sh` 单元生成段 |

## 4. 状态判定的坑

| 坑 | 说明 |
|---|---|
| `active` ≠ 可用 | 四个内核都出现过"单元 active 但节点不可用"（配置语义错、证书未落位、端口未放行）。必须叠加内核自己的 check。 |
| `sing-box check` 不查端口占用 | `client.sh:2088` 注释明说；端口冲突只在启动时暴露。 |
| `mihomo -t` 不加载 provider、不校验证书文件 | 见 `../cores/mihomo.md` §12 U6。 |
| xray 的 `install.sh --status` 会联网 | 它不是纯只读状态（`install.sh:682` `show_status; check_update`）。查状态应读 `VERSION`/`xrayls version`。 |
| hysteria2 卸载会 `rm -rf /etc/hysteria` | 里面含复制进来的真实证书（`hy2-panel-b.sh:2395+`）→ 任何卸载动作必须先备份。 |
| hysteria2 的「active」必须查实例单元 | `systemctl is-active hysteria-server` 在**实例模式**下会返回 inactive，而节点其实在 `hysteria-server@<name>.service` 里跑。RN 实测：默认单元 disabled/inactive，`hysteria-server@rnhy2-1` active running。PCC 的 `readers.py:646-676` 已正确处理并聚合，**不要退回只查单数单元**。 |

## 5. PCC 侧的服务动作

`manifests/projects/*.json` 里每个内核都有 `service.start/stop/restart/status`（分 role），
执行形态为 `argv`（`systemctl <op> <unit>`）。单元名来自 manifest 的 `service_name`，
如果内核改了单元名，动作会明确失败而不是静默沿用旧名。
