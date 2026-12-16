/** Typed API client. Every request carries the session cookie + CSRF token. */
import { withBase } from './base'

export class ApiError extends Error {
  status: number
  code: string
  detail: unknown
  constructor(status: number, code: string, message: string, detail?: unknown) {
    super(message)
    this.status = status
    this.code = code
    this.detail = detail
  }
}

let csrfToken = ''
export function setCsrf(t: string) { csrfToken = t }
export function getCsrf() { return csrfToken }

/** 删节点族的**确认令牌**（后端 `_dispatch_node_delete` 认的稳定值）。
 *
 *  契约：高风险删除必须先拿一次显式确认，令牌是动作**族**的 id，不是界面上
 *  随便拼的英文（用户视角走查 P0：前端写死 `'DELETE'`、后端要 `'node.delete'`，
 *  删除因此 100% 返回 428）。非交互入口从 `node.delete` 换成
 *  `node.delete.machine` 时，这个令牌不用跟着改。
 */
export const NODE_DELETE_CONFIRM = 'node.delete'

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (csrfToken) headers['X-CSRF-Token'] = csrfToken
  const res = await fetch(withBase(path), {
    method,
    headers,
    credentials: 'same-origin',
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (res.status === 204) return {} as T
  const text = await res.text()
  let payload: any = null
  try { payload = text ? JSON.parse(text) : null } catch { payload = { raw: text } }
  if (!res.ok) {
    const err = payload?.error ?? {}
    // /api/me 的 401 由 store.refreshMe 自己处理（首屏匿名访问本来就会 401，
    // 不能在这里广播"会话已失效"——否则一进登录页就先吓用户一跳）。
    if (res.status === 401 && !path.startsWith('/api/auth') && path !== '/api/me') {
      window.dispatchEvent(new CustomEvent('pcc:unauthorized'))
    }
    throw new ApiError(res.status, err.code ?? 'error', err.message ?? `HTTP ${res.status}`, err.detail)
  }
  return payload as T
}

export const api = {
  get: <T>(p: string) => request<T>('GET', p),
  post: <T>(p: string, b?: unknown) => request<T>('POST', p, b ?? {}),
  put: <T>(p: string, b?: unknown) => request<T>('PUT', p, b ?? {}),
  patch: <T>(p: string, b?: unknown) => request<T>('PATCH', p, b ?? {}),
  // DELETE 也能带 body（分流删规则就是 `DELETE ... {node, index|value}`）；
  // 老调用方只传路径，行为不变。
  del: <T>(p: string, b?: unknown) => request<T>('DELETE', p, b),
}

/* ------------------------------------------------------------------ types */
export type Role = 'server' | 'client'

export interface Metrics {
  cpu: number | null; mem: number | null; disk: number | null
  net_rx: number | null; net_tx: number | null; load1: number | null
  uptime: number | null; ts: number
}
/** 执行方式说明：本机执行器 / SSH 远程执行器（不再有常驻 Agent） */
export interface ExecInfo {
  transport: 'local' | 'ssh'
  reachable_via: string
  detail: string
  key?: string
}
/** 组件分类（与后端 `server/pcc/categories.py` 同一份取值）。
 *  kernel = 四个代理内核 / service = 共享服务 / tunnel = 隧道（Argo）。
 *  **前端只读后端给的 category，不按 project_id 猜。** */
export type CoreCategory = 'kernel' | 'service' | 'tunnel'

export interface CoreState {
  id?: number; host_id: string; project_id: string; role: Role; installed: boolean
  /** 显式分类（`/api/cores` 每行都带；老接口没有时前端按 categoryOf() 兜底） */
  category?: CoreCategory | string
  /** 分类的中文标签（内核 / 共享服务 / 隧道） */
  category_label?: string
  project_version: string | null; engine_version: string | null
  service_name: string | null; service_status: string | null
  install_dir: string | null; config_path: string | null
  node_count: number; config_valid: boolean | null
  protocols: string[] | string | null; last_check: number | null
  last_error: string | null
  /** 中性说明（不是错误）：例如 HY2 多节点下"默认单元没跑、实例单元在跑"。
   *  与 last_error 分开渲染：这条按「说明」显示，不按告警显示。 */
  status_note?: string | null
  /** systemd 单元名（与 service_name 同源；HY2 客户端是 hysteria-client.service） */
  unit?: string | null
  /** 开机自启：true / false / null(=这台机器判不了，别猜) */
  enabled?: boolean | null
  /** 「局域网接入」监听：`socks5=127.0.0.1:26542;http=127.0.0.1:26543`（HY2 客户端） */
  listen?: string | null
  listen_ports?: Record<string, string> | null
  /** 当前公网域名：**只有隧道项目（argo）**会填，四个内核恒为 null。
   *  域名唯一真源是 argo 的 `kctl status`；这里只是最近一次探测的读数。 */
  domain?: string | null
  /** 健康度四态（后端 readers.health_state）：ok / failed / half_installed / unknown。
   *  `installed` 只说明"进不进工作区"，说不清"这套安装是不是完整"——半安装/失败靠它。 */
  state_health?: 'ok' | 'failed' | 'half_installed' | 'unknown' | string | null
  /** health 为什么是这个值（后端原话；空的 = 正常） */
  health_reason?: string | null
}

/** 「上次操作没做完」：PTY 动作的持久登记（`GET /api/actions/unfinished`）。
 *
 *  会话是内存对象，刷新就没了；一行登记让页面在刷新后仍能说清"上次卸载没做完"。
 */
export interface UnfinishedAction {
  id: string
  host_id: string
  project_id: string
  role: string | null
  action_id: string
  title: string | null
  session_id: string | null
  state: 'in_progress' | 'done' | 'failed' | 'interrupted' | string
  reason: string | null
  exit_code: number | null
  /** 开始时间（秒） */
  started_at: number
  ended_at: number | null
  /** 服务端控制台是否还在跑（true = 只是刷新了页面，不是真断线） */
  running: boolean
  /** 该项目当前的内核健康度（后端已 join cores，可能为 null） */
  core?: { installed: number | boolean; service_status: string | null
    state_health: string | null; health_reason: string | null; unit: string | null } | null
}
export interface Host {
  id: string; name: string; kind: 'local' | 'remote'; enabled: boolean
  online: boolean; os: string | null; arch: string | null; address: string | null
  ipv4: string | null; ipv6: string | null
  transport?: 'local' | 'ssh'; ssh_user?: string | null; ssh_port?: number | null
  ssh_key?: string | null; scripts_base?: string | null; last_scan_at?: number | null
  exec?: ExecInfo | null; cores: CoreState[]; online_reason?: string | null
  metrics: Metrics | null; node_total?: number
  notes?: string | null; created_at?: number; updated_at?: number
  pending_tasks?: number
}
export interface NodeRow {
  id: string; host_id: string; host_name?: string; project_id: string
  role: Role; node_key: string; name: string; protocol: string | null
  transport: string | null; security: string | null; address: string | null
  port: number | null; status: string | null; config_state: string | null
  share_state: string | null; source_config_ref: string | null
  extra?: Record<string, unknown> | string | null; created_at: number; updated_at: number
  /** 后端判定：这个节点现在能不能在 PCC 里**非交互**删除（审计 P0-1/P0-3）。
   *  false 时前端把删除按钮换成 native_delete 的「打开原生菜单删除（需终端）」。 */
  delete_available?: boolean
  delete_reason?: string
  native_delete?: { action_id: string; label: string; title?: string } | null
}

/** 单个节点的客户端配置中的一种形态。
 *
 *  内容来自内核自己写出的产物（`server/pcc/node_client.py` 只按 name/tag 过滤），
 *  前端只负责展示/复制，**不解析也不改写**。 */
export interface NodeClientFormat {
  id: string
  label: string
  language: 'text' | 'yaml' | 'json' | string
  content: string
  /** 本内核格式 / Mihomo 格式 / 只作展示的额外格式（后端 node_client 给） */
  role?: 'native' | 'mihomo' | 'extra' | string
  /** 产物来源（文件名 / 内核产物集合），仅用于说明"从哪读到的" */
  source?: string
  /** 内容超过后端上限（256KB）被截断；此时不能当成可直接导入的完整配置 */
  truncated?: boolean
  bytes?: number
}

/** `GET /api/nodes/{id}/client-config` 与创建回执里的 `client`。
 *
 *  `ok:false` 是"这次读不到"（产物还没生成/解析不了），不是节点不存在；
 *  此时 `formats` 为空，页面必须原样显示 `reason`，不能拿别的节点顶替。 */
export interface NodeClientConfig {
  ok: boolean
  project?: string
  node?: string | null
  formats?: NodeClientFormat[]
  reason?: string
  truncated?: boolean
}

/** `POST /api/nodes/{id}/shares` 的单条产物。 */
export interface NodeShareLink {
  format: 'native' | 'mihomo'
  label: string
  url: string
  expires_at?: number | null
  max_uses?: number | null
}

/** `POST /api/nodes/{id}/shares` 的回执（时间/次数 > 0，不提供永久/不限）。 */
export interface NodeShareResult {
  ok: boolean
  /** 单节点分享 = 节点名；聚合分享 = 面向用户的范围说明（全部/已选 N 个节点） */
  node: string
  project: string
  ttl_hours: number
  max_uses: number
  shares: NodeShareLink[]
  /** 聚合分享才有：`all` = 当前内核全部节点；`node` = 选中的节点。
   *  旧单节点接口不返回这两个字段（界面按 `result.node` 兼容显示）。 */
  scope?: 'all' | 'node'
  node_count?: number
  /** Share-Service 的实际端口（链接要拼在它上面） */
  share_port?: string
}

/** `/api/shares/live` 的一条（真实数据来自 Share-Service）。 */
export interface LiveShareRow {
  share_id: string
  token: string
  token_masked: string
  provider: string
  project_id?: string
  type: string
  meta: Record<string, unknown>
  node?: string
  protocol?: string
  format?: string
  url: string
  state: string
  created_at?: number | null
  expires_at?: number | null
  max_uses?: number | null
  used_count?: number | null
  content_bytes?: number | null
}

export interface ShareRow {
  id: string; share_id: string; host_id: string; host_name?: string
  project_id: string; role: string | null; node_id: string | null
  protocol: string | null; token_id: string | null; url: string | null
  sub_url: string | null; state: string; max_uses: number | null
  used_count: number | null; expires_at: number | null; created_at: number
}
export interface TaskRow {
  id: string; host_id: string | null; host_name?: string | null
  project_id: string | null; role: string | null; action: string
  title: string; state: string; progress: number; exit_code: number | null
  error: string | null; result?: unknown; params?: unknown
  created_by?: string | null; created_at: number
  started_at: number | null; ended_at: number | null
}
/** 影响预览：卸载/高危动作在确认前展示"会删什么 / 保留什么"。
 *  内容逐条来自内核自己的卸载脚本，PCC 只做展示，不做推断。 */
export interface ActionImpact {
  deletes?: string[]
  keeps?: string[]
}
export interface ActionDef {
  id: string; project_id: string; role: Role | 'any'; title: string
  description: string; risk: 'low' | 'medium' | 'high' | 'critical'
  group: string; scope: string; requires_backup: boolean
  requires_confirm: boolean; confidence: string; timeout: number
  params: Record<string, ParamDef>
  impact?: ActionImpact
  /** 执行方式（后端 `to_public()` 只给这一位）：`pty` = 必须在网页终端里点。
   *  前端据此优先选"非交互"动作，不再按 id 猜。 */
  exec_kind?: string
  /** 清单声明的内核能力 + 内核自己的判定结果（可选，兼容老后端） */
  requires_capability?: string
  supported?: boolean
  unsupported_reason?: string
}
export interface ParamDef {
  kind: string; required?: boolean; values?: string[]
  default?: unknown; min?: number; max?: number; maxlen?: number
  multiple?: boolean
  presets?: Record<string, string>
  hint?: string
}
export interface ProjectDef {
  /** kernel = 代理内核；service = 独立服务（分享服务）；tunnel = 隧道管理（Argo） */
  id: string; name: string; kind: 'kernel' | 'service' | 'tunnel'
  /** 组件分类（显式）：内核 / 共享服务 / 隧道。分块与计数只认它。 */
  category: CoreCategory
  category_label: string
  repository: string; accent: string
  summary: string; notes: string
  roles: Record<Role, {
    supported: boolean; service_name: string | null; config_path: string | null
    install_dir: string | null; protocols: string[]; notes: string
  }>
  capabilities: Record<string, { status?: string; invoke?: string; note?: string; defect?: string }>
  version_detection: Record<string, string>
  protocols: Record<string, string[]>
  actions: ActionDef[]
}

/* ------------------------------------------------------------------ helpers */
export function timeAgo(ts: number | null | undefined): string {
  if (!ts) return '—'
  const d = Math.floor(Date.now() / 1000 - ts)
  if (d < 0) return '刚刚'
  if (d < 60) return `${d} 秒前`
  if (d < 3600) return `${Math.floor(d / 60)} 分钟前`
  if (d < 86400) return `${Math.floor(d / 3600)} 小时前`
  return `${Math.floor(d / 86400)} 天前`
}
export function fmtTime(ts: number | null | undefined): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}
export function fmtBytes(n: number | null | undefined): string {
  if (n == null) return '—'
  const u = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let v = n, i = 0
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++ }
  return `${v.toFixed(i ? 1 : 0)} ${u[i]}`
}
export function fmtDuration(s: number | null | undefined): string {
  if (s == null) return '—'
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  if (d) return `${d}天 ${h}小时`
  if (h) return `${h}小时 ${m}分`
  return `${m}分`
}
export const STATE_LABEL: Record<string, string> = {
  active: '运行中', inactive: '已停止', failed: '失败', 'n/a': '—',
  enabled: '已启用', dead: '已停止', activating: '启动中',
}

/* ------------------------------------------------------------------ MCP */
/** MCP 的三档 scope（实现侧沿用 `ro / rw / admin`，见设计文档 §2.4.1）。
 *  **`admin` 是 MCP 自己的最高档，与网页登录用户的 admin 角色不是一回事**；
 *  它只是"语义上允许"，真正执行高危工具还要求令牌处于武装时间窗内。 */
export type McpScope = 'ro' | 'rw' | 'admin'

/** 一条 MCP 令牌的展示字段。服务端**永远不把 secret / 哈希**放进这个结构，
 *  明文只在创建与轮换的响应里出现一次。 */
export interface McpToken {
  id: string
  name: string
  /** 前缀（`pccmcp_` + 6 位），只够在日志里认出是哪一条 */
  prefix: string
  scopes: McpScope[]
  admin_scope: boolean
  disabled: boolean
  created_by: string
  created_at: number
  last_used_at: number | null
  /** 已脱敏：IPv4 只留前两段 */
  last_used_ip: string
  note: string
  armed_until: number | null
  /** 武装窗口剩余秒数（0 = 未武装或已过期） */
  armed_remaining_s: number
  /** 现有 `mcp_tokens` 表没有 expires_at / role / allowed_cidrs 列（本轮不做迁移），
   *  所以这三个能力如实回 false；页面据此写"当前不支持"，不做假输入框。 */
  expiry_supported: boolean
  role_bound: boolean
  cidr_restricted: boolean
}

/** 创建 / 轮换的响应：`secret` 是唯一一次出现的明文。 */
export interface McpTokenSecret {
  ok: boolean
  id: string
  name: string
  prefix: string
  scopes: McpScope[]
  secret: string
  warning: string
  created_at?: number
}

/** 工具清单来自服务端 `TOOLS` 注册表（唯一真源，前端不复制第二份）。 */
export interface McpTool {
  name: string
  scope: McpScope
  risk: string
  confirm: boolean
  roles: string[]
  /** 当前实例角色下 `tools/list` 里会不会出现它 */
  available_here: boolean
  description: string
}

export interface McpStatus {
  ok: boolean
  endpoint: { path: string; url: string; method: string; transport: string; auth_header: string }
  base_path: string
  /** false = 没有任何未禁用令牌，端点按设计直接 404 */
  enabled: boolean
  tokens: { total: number; enabled: number; armed: number }
  armed: { id: string; name: string; armed_until: number; armed_remaining_s: number; disabled: boolean }[]
  arm: { default_minutes: number; max_minutes: number; scope: string; command: string; note: string }
  rate_limit: Record<string, { limit: number; window_s: number }>
  scope_note: string
  tools: McpTool[]
}

/** 一行调用日志（`mcp_calls`）。IP 在服务端就脱敏，前端拿不到完整地址。 */
export interface McpCall {
  id: number
  ts: number
  call_id: string | null
  token_id: string | null
  token_name: string | null
  tool: string
  scope_used: string
  target: string | null
  result: string
  error_code: string | null
  duration_ms: number | null
  ip_masked: string
}

/* ------------------------------------------------------------------ pull */
export interface PullKey {
  id: string; label: string; state: 'building' | 'ready' | 'used' | 'revoked' | 'failed'
  host_id: string | null; kernels: string[]; error: string | null
  created_by: string | null; created_at: number; ready_at: number | null
  used_at: number | null; used_ip: string | null; used_by: string | null
}
export interface PullLogEntry {
  id: number; ts: number; key_id: string | null; label: string | null
  ip: string | null; ua: string | null; kernels: string | null
  bytes: number | null; result: string; detail: string | null
}
export const KERNELS = ['xray', 'mihomo', 'sing-box', 'hysteria2'] as const
/** 聚合通道：把四个内核**各自已经写好的** mihomo 兼容产物合并成一份客户端配置。
 *  它不是内核（没有安装目录、没有服务单元），所以**不进 `KERNELS`** ——
 *  内核管理 / 客户端应用那些页面只认真正的四个内核。 */
export const MIHOMO_ALL = 'mihomo-all'
/** 订阅页可签发的通道 = 四内核 + 聚合。`Subscriptions` 的通道勾选/统计一律用它。 */
export const SUB_CHANNELS = [...KERNELS, MIHOMO_ALL] as const
/** 四内核的显示名：**真源在 `coreCards.ts`**（零依赖模块，测试用 node 直接 import）。
 *  这里只是 re-export，保持 `KERNEL_LABEL` 这个既有名字不被各页面改一遍。 */
export { KERNEL_NAMES as KERNEL_LABEL, KERNEL_PRODUCT, kernelFullName } from './coreCards'
import { KERNEL_NAMES as _KERNEL_NAMES } from './coreCards'
// 同一个模块里也要能直接用（下面的 helper 与常量表达式会引用）
const KERNEL_LABEL = _KERNEL_NAMES

/* ------------------------------------------------------------------ subscription */
/** 通道在**客户端**能不能被导入（服务端有产物 ≠ 客户端能消费）。
 *  hysteria2 目前是 server_only：内核没有订阅/导入概念，只能在其面板里手工导入。 */
export interface ChannelClientImport {
  supported: boolean
  via?: string
  server_only?: boolean
  reason?: string
  hint?: string
}

export interface ChannelSkipped {
  file?: string
  node?: string
  reason: string
}

export interface ChannelStatus {
  available: boolean
  format: string
  bytes: number
  count: number
  reason: string
  /** 导不出来的节点（不静默少）：每条都带原因 */
  skipped?: ChannelSkipped[]
  skipped_count?: number
  /** 节点总数（导出的 + skipped） */
  total?: number
  /** 来源：普通通道是产物文件名；`mihomo-all` 是实际参与聚合的内核 id */
  sources?: string[]
  /** 聚合通道缺哪些内核（UI 必须如实展示，不假成功） */
  missing_kernels?: string[]
  /** 本次读取/聚合时间（unix 秒） */
  generated_at?: number | null
  /** 产物文件最近一次修改时间（聚合通道用；没有就退回 generated_at） */
  updated_at?: number | null
  client_import?: ChannelClientImport
}

export interface SubKernelStat {
  fetch_count: number
  last_fetch_at: number | null
  last_bytes: number | null
}

export interface SubscriptionRow {
  id: string
  label: string
  token_hint: string
  masked_url: string
  state: 'active' | 'disabled' | 'revoked' | 'expired' | 'quota_exhausted'
  kernels: string[]
  expires_at: number | null
  max_syncs: number
  sync_count: number
  created_at: number
  updated_at: number
  revoked_at: number | null
  note: string
  kernel_stats: Record<string, SubKernelStat>
}

/* ------------------------------------------------------------------ dashboard */
export type PccRole = 'server' | 'client'

export interface ResourceSnapshot {
  cpu: number | null; cpu_count: number | null
  load1: number | null; load5: number | null; load15: number | null
  mem: number | null; mem_used_mb: number | null; mem_total_mb: number | null
  swap_used_mb: number | null; swap_total_mb: number | null
  disk: number | null; disk_used_gb: number | null; disk_total_gb: number | null
  disk_free_gb: number | null
  net_rx: number | null; net_tx: number | null
  net_rx_rate: number | null; net_tx_rate: number | null
  uptime: number | null
}

export interface DashboardCore {
  project_id: string; role: PccRole; installed: boolean
  /** 组件分类（内核 / 共享服务 / 隧道）与标签 */
  category?: CoreCategory | string
  category_label?: string
  /** 隧道项目（argo）的当前域名；四内核为空串 */
  domain?: string
  service_status: string; config_valid: boolean | null
  project_version: string; engine_version: string
  node_count: number; last_check: number | null; error: string
}

/** 隧道（Argo / cloudflared）的只读全景：`GET /api/tunnel/status`。
 *  字段全部来自 argo 自己的 `kctl status/version/capabilities`，PCC 只转述。
 *  未安装时 `installed=false` + `reason`，界面必须**如实**显示"没装"，
 *  而不是画一张全是 `—` 的卡（那会让人以为隧道坏了）。 */
export interface TunnelStatus {
  schema: number; project: string; kctl: string
  installed: boolean
  running: boolean | null
  state: 'running' | 'stopped' | 'not-installed' | 'unknown' | string
  domain: string | null
  url: string | null
  mode: string | null
  stale: boolean | null
  domain_age_s: number | null
  uptime_s: number | null
  reconnects: number | null
  unit: string
  unit_state: string | null
  supervisor: string | null
  cloudflared: { installed?: boolean; version?: string | null; path?: string | null }
  last_error: { code?: string; message?: string; ts?: string | null } | null
  sync: { updated_at?: string; domain?: string | null; target?: string
    changed?: boolean; path?: string } | null
  next_retry_in: number | null
  capabilities: Record<string, unknown>
  supported: Record<string, { supported: boolean; reason?: string; [k: string]: unknown }>
  journal: Array<{ ts?: string; event?: string; message?: string; from?: string; to?: string }>
  reason: string | null
  subscription?: { target: string; path: string; note: string }
  version?: string | null
}

/* ------------------------------------------------------------------ argo */
/** `GET/POST /api/argo/login` 与 `overview.login` 的统一形状（后端白名单字段）。
 *  `url` 是一次性授权凭据：只在 `state=waiting` 时有值，前端不持久化、不进 toast。 */
export interface ArgoLoginStatus {
  ok: boolean
  available: boolean
  reason: string
  state: 'none' | 'waiting' | 'done' | 'failed' | 'expired' | string
  url: string | null
  expires_in: number | null
  timeout_s: number | null
  cert: { path: string | null; present: boolean; validated: boolean }
  account: string | null
  zone: string | null
  code: string
  message: string
}

/** `overview.domain_memory` / `GET /api/argo/domain-memory`：只是预填记忆，
 *  不覆盖 argo 的域名真值。 */
export interface ArgoDomainMemory {
  key: string
  account: string | null
  zone: string | null
  root_domain: string | null
  last_hostname: string | null
  updated_at: string | null
  source: string
}

/** `POST /api/argo/named` 回执：create 成功但 start 失败是 200 + partial=true。 */
export interface ArgoNamedResult {
  ok: boolean
  created: boolean
  reused: boolean
  started: boolean
  partial: boolean
  tunnel: {
    name: string
    hostname: string
    tunnel_id: string | null
    origin: { port: number | null; proto: string | null; host: string | null }
  }
  message: string
  warnings: { code: string; message: string }[]
}

export interface DashboardAlert {
  level: string; kind: string; project_id?: string; role?: string; message: string
}

export interface Dashboard {
  role: PccRole
  host: {
    id: string; name: string; os: string; arch: string
    kernel: string; ipv4: string; ipv6: string
  }
  resources: ResourceSnapshot
  cores: DashboardCore[]
  /** 按分类的统计：内核 N / 共享服务 M / 隧道 K（分开写，不再合并成一个数）。
   *  total 来自清单（没扫描也不会变 0），installed/running 来自本机快照。 */
  core_counts?: Record<CoreCategory, {
    label: string; total: number; installed: number; running: number
  }>
  share_service: { ok: boolean; reason?: string; detail?: unknown } | null
  alerts: DashboardAlert[]
  recent_errors: TaskRow[]
  collected_at: number
}


/* ------------------------------------------------------------------ 站点与账户 */
export type ThemeMode = 'light' | 'dark' | 'system'

export interface ContrastReport {
  ok: boolean
  ratio: number
  on_primary_white: number
  warning: string | null
  suggestion: string | null
}

export interface LogoMeta { file: string; size: number; mime: string }

/** 外观（主色/主题模式/品牌/logo/登录页氛围）。色值由后端算，前端只落 CSS 变量。 */
export interface Appearance {
  primary: string
  primary_hex: string
  mode: ThemeMode
  brand: string
  tagline: string
  login_ambient: boolean
  logo_url: string | null
  logo: LogoMeta | null
  vars: Record<'light' | 'dark', Record<string, string>>
  contrast: ContrastReport
  palettes?: { id: string; label: string; hex: string; dark_hex: string }[]
}

export interface SiteInfo {
  title: string
  subtitle: string
  public_url?: string
  appearance: Appearance
}
export interface Avatar { preset: string; text: string }
export interface ProfileResp {
  username: string
  role: string
  avatar: Avatar
  avatars: string[]
}
