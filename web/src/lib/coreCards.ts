/** 「内核管理」页与「安装缺失」面板的**唯一**一份卡模型。
 *
 *  为什么抽成无依赖的纯 TS 模块（和 `consoleNav.ts` / `hy2Egress.ts` 同一个理由）：
 *  用户报告过两个都由"前端自己过滤"造成的 bug——
 *    1. 内核少 → 页面看着空：HY2 那张卡以前是 `installed ? 渲染 : null`，
 *       未安装时**整张卡消失**，四个内核只剩三个（甚至看起来一个都没有）。
 *    2. 「安装缺失」里看不到缺失项：面板的 `MANAGED` 只写死三个内核，
 *       HY2 从来不在里面；三个都装好时列表为空但只有一句"没有缺失的内核"，
 *       用户无法判断"是都装好了"还是"这里不显示"。
 *
 *  所以规则写在这个模块里，页面只负责画：**四个内核永远都在**，
 *  每张卡都给出「已安装 / 未安装」+ 入口（进入工作区 / 安装），
 *  全部已安装时给一句明确的话，而不是留白。
 *
 *  没有任何 React / DOM 依赖 → 测试可以直接用 node import 它跑真值断言
 *  （`tests/test_core_cards.py`）。
 */
import type { CoreState, Role } from './api'

/** 四个内核的固定顺序（与 README / 导航一致，不随"装没装"变化）。 */
export const KERNEL_ORDER = ['xray', 'mihomo', 'sing-box', 'hysteria2'] as const
export type KernelId = (typeof KERNEL_ORDER)[number]

/** 四内核的中文名。放这里而不是各页面各写一份 `KERNEL_LABEL[k] ?? k`。 */
export const KERNEL_NAMES: Record<string, string> = {
  xray: 'Xray',
  mihomo: 'Mihomo',
  'sing-box': 'Sing-box',
  hysteria2: 'Hysteria2',
}

/** 卡片上「入口」只有两种：能进工作区，或只能去装。 */
export type CoreEntry = 'workspace' | 'install'

export interface CoreCard {
  /** 内核 id（= 项目 id，路由 `/cores/<id>` 用它） */
  id: string
  name: string
  installed: boolean
  /** 卡片上「内核版本」显示的那个值 = `shortVersion(engine_version) || project_version`。
   *
   *  **口径统一（用户/审阅提过两次）**：四个内核的「内核版本」一律取**内核二进制**的版本；
   *  项目自己的版本（xray-browser-dialer 的 `2.8.17`、mihomo 的提交哈希 `52f8a1b…`）
   *  单独用 `projectVersion` 显示，两条信息不混在一个格里。
   *  这样 HY2 客户端也能显示 `v2.12.3`（它只有 `engine_version`，没有项目版本）。 */
  version: string
  /** 内核二进制版本（原样，`/usr/local/bin/hysteria version` 这类来源） */
  engineVersion: string
  /** 内核项目自身版本（原样；HY2 客户端通常为空） */
  projectVersion: string
  /** systemd 服务状态原文（active / inactive / failed / n/a …） */
  serviceStatus: string
  /** 服务单元名（HY2 客户端是 hysteria-client.service） */
  unit: string
  /** 开机自启：true / false / null(=这台机器判不了，别猜) */
  enabled: boolean | null
  /** 是否正在跑（active/running/enabled 视为在跑） */
  running: boolean
  nodeCount: number
  /** 入口：装了 → 进工作区；没装 → 去安装（即便没有装的动作也仍然给"安装"入口） */
  entry: CoreEntry
  /** 一句话状态（给人看的，不是给程序看的） */
  stateLabel: string
  /** 局域网接入（只有 HY2 客户端有）：`socks5=127.0.0.1:26542;http=…` */
  listen: string
  /** HY2 客户端才有的「单协议 · 无客户端订阅」标记 */
  singleProtocol: boolean
}

/** 把后端 `/api/cores` 的行按**当前角色**索引成 `{内核id: 行}`。
 *  没有对应行的内核不在 map 里 —— 调用方必须用 `buildCoreCards` 拿到四个。
 *  同一内核重复行（多主机）时以先到的为准：内核管理页只画本机。 */
export function indexCores(cores: CoreState[] | null | undefined, role: Role): Map<string, CoreState> {
  const m = new Map<string, CoreState>()
  for (const c of cores ?? []) {
    if (!c || c.role !== role) continue
    if (!m.has(c.project_id)) m.set(c.project_id, c)
  }
  return m
}

function runningOf(status: string): boolean {
  return ['active', 'running', 'enabled'].includes((status || '').toLowerCase())
}

/** 从 `hysteria version` / `xray version` 这类输出里取出版本号本身。
 *
 *  真实样本（CC 上取的）：
 *    * `"v2.12.3"`                                                → `v2.12.3`
 *    * `"1.19.34"`                                                → `1.19.34`
 *    * `"Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 …"`  → `26.3.27`
 *  取不到就原样返回（**不编造版本号**）。
 */
export function shortVersion(raw: string | null | undefined): string {
  const s = String(raw ?? '').trim()
  if (!s) return ''
  const m = s.match(/v?\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.\-]+)?/)
  return m ? m[0] : s
}

/** 这台主机需不需要清点一次？
 *
 *  为什么必须有这个判断：`GET /api/cores` 读的是**数据库快照**，不是实时探测。
 *  只有 `POST /api/hosts/{id}/scan` 会刷新它。所以页面进来不扫一次的话，用户看到的
 *  永远是上次的旧状态 —— 这正是"HY2 明明装了却显示未安装"在真机上一直不变的原因
 *  （探测修好了，但没人触发清点）。`maxAgeSec` 内扫过就不再重复扫，避免反复进出页面打爆。
 */
export function needsScan(lastScanAt: number | null | undefined,
                          nowMs: number = Date.now(),
                          maxAgeSec = 120): boolean {
  if (!lastScanAt || !Number.isFinite(lastScanAt)) return true
  const ageSec = nowMs / 1000 - Number(lastScanAt)
  if (!Number.isFinite(ageSec)) return true
  return ageSec > maxAgeSec || ageSec < 0
}

/** 页面加载时要不要真的去清点一次？
 *
 *  `needsScan()` 只看快照年龄，会带来一个可观察性问题：如果快照恰好很新（比如
 *  别处刚扫过），用户"进入页面"时它就不扫了 —— 看起来就像"自动清点"没生效。
 *  所以再叠一层**会话节流**：本浏览器会话 N 秒内自己扫过一次就跳过，否则照扫。
 *  结果：同一会话里第一次进页面一定扫一次；来回切页面不会反复打探。
 *
 *  @param lastScanAt  主机快照时间（`hosts.last_scan_at`，秒）
 *  @param lastAutoMs  本次会话上次自动清点的时间（毫秒，来自 sessionStorage）
 */
export function shouldAutoScan(lastScanAt: number | null | undefined,
                               lastAutoMs: number | null | undefined,
                               nowMs: number = Date.now(),
                               maxAgeSec = 120): boolean {
  const marked = Number.isFinite(lastAutoMs) && Number(lastAutoMs) > 0
  // 本会话刚扫过 → 不打第二轮探测
  if (marked && nowMs - Number(lastAutoMs) < maxAgeSec * 1000) return false
  // 本会话还没扫过 → **一定扫一次**（"进页面自动清点"必须能被用户看见）
  if (!marked) return true
  // 本会话扫过但已经超过 maxAge → 按快照年龄决定
  return needsScan(lastScanAt, nowMs, maxAgeSec)
}

/** **四个内核永远都在**：没有探测行的内核按"未安装"渲染，而不是被过滤掉。 */
export function buildCoreCards(
  cores: CoreState[] | null | undefined,
  role: Role,
  opts: { versionFallback?: boolean } = {},
): CoreCard[] {
  const byKernel = indexCores(cores, role)
  return KERNEL_ORDER.map((id) => {
    const core = byKernel.get(id)
    const installed = Boolean(core?.installed)
    const serviceStatus = core?.service_status ?? ''
    const engineVersion = core?.engine_version || ''
    const projectVersion = core?.project_version || ''
    // 口径：内核版本 = 二进制版本（短化后）；没有二进制版本才退回项目版本
    const version = opts.versionFallback === false
      ? projectVersion
      : (shortVersion(engineVersion) || projectVersion)
    const enabled = core?.enabled === undefined ? null : core.enabled
    return {
      id,
      name: KERNEL_NAMES[id] ?? id,
      installed,
      version,
      engineVersion,
      projectVersion,
      serviceStatus,
      unit: core?.unit || core?.service_name || '',
      enabled,
      running: installed && runningOf(serviceStatus),
      nodeCount: core?.node_count ?? 0,
      entry: installed ? 'workspace' : 'install',
      stateLabel: installed
        ? (runningOf(serviceStatus) ? '已安装 · 运行中' : '已安装 · 未运行')
        : '未安装',
      listen: core?.listen || '',
      singleProtocol: id === 'hysteria2',
    }
  }) as CoreCard[]
}

/** 「安装缺失」= 未安装的那几个。**永远返回数组**，不返回 undefined。 */
export function missingCores(cards: CoreCard[]): CoreCard[] {
  return (cards ?? []).filter((c) => !c.installed)
}

/** 全部已安装？—— 用来决定显示"全部已安装"还是"缺少 N 个"。 */
export function allInstalled(cards: CoreCard[]): boolean {
  if (!Array.isArray(cards) || cards.length === 0) return false
  return cards.every((c) => c.installed)
}

/** 安装面板标题右侧那句**必须存在**的话（以前这里是空白/含糊的）。
 *  - 全装好 → "全部已安装"（并说清楚是这四个）
 *  - 有缺的 → "缺少 N 个：A、B"
 */
export function installSummary(cards: CoreCard[]): string {
  const list = cards ?? []
  if (allInstalled(list)) {
    const names = list.map((c) => c.name).join(' / ')
    return `全部已安装（${names}）`
  }
  if (list.length === 0) return '没有可安装的内核'
  const miss = missingCores(list)
  if (miss.length === 0) return '全部已安装'
  return `缺少 ${miss.length} 个内核：${miss.map((c) => c.name).join('、')}`
}

/** HY2 客户端的「局域网接入」：把 `socks5=127.0.0.1:26542;http=…` 解析成可渲染的行。
 *
 *  解析口径与后端 `readers._hy2_client_listen()` 同源：`;` 分隔条目、`=` 分左右。
 *  解析不了的条目直接丢掉（宁可少一行，也不显示一行假端口）。
 */
export interface ListenRow {
  /** socks5 | http（原样保留大小写，展示时再统一） */
  kind: string
  /** host:port 原样 */
  address: string
  host: string
  port: number | null
}

export function parseHy2ClientListen(listen: string | null | undefined): ListenRow[] {
  const out: ListenRow[] = []
  for (const part of String(listen ?? '').split(';')) {
    const s = part.trim()
    if (!s || !s.includes('=')) continue
    const i = s.indexOf('=')
    const kind = s.slice(0, i).trim()
    const address = s.slice(i + 1).trim()
    if (!kind || !address) continue
    const p = address.lastIndexOf(':')
    const host = p >= 0 ? address.slice(0, p) : ''
    const portText = p >= 0 ? address.slice(p + 1) : ''
    const port = /^\d+$/.test(portText) ? Number(portText) : null
    out.push({ kind, address, host, port })
  }
  return out
}

/** 「局域网接入」一行的可读文案：`SOCKS5 127.0.0.1:26542`。 */
export function listenRowLabel(row: ListenRow): string {
  return `${(row.kind || '').toUpperCase()} ${row.address}`
}

/** 把监听地址换成"局域网内其它设备该填的地址"：监听在 127.0.0.1 时提醒只本机可用。 */
export function lanShareHint(rows: ListenRow[]): string {
  if (!rows.length) return '配置里没有读到 socks5 / http 监听端口。'
  const localOnly = rows.every((r) => r.host === '127.0.0.1' || r.host === '::1' || r.host === '')
  return localOnly
    ? '只监听本机（127.0.0.1）：只有这台机器上的软件能用这些端口；局域网其它设备连不上。'
    : '监听在非回环地址上：同一局域网内的设备可以用这台机器的地址 + 上面端口。'
}
