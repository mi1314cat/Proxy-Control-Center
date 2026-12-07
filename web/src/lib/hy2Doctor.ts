/** HY2 一键体检的前端模型（PCC 2.1）。

 *  数据源只有一个：`GET /api/client/hysteria2/doctor`（后端透传 `kctl server doctor`）。
 *  这里**不推导健康结论**，只做三件事：
 *    1. level → 文案/颜色（四个 level 与内核同源：ok / warn / error / unknown）；
 *    2. 排序与摘要文案（默认 error 在最上、ok 压底；全部正常只说一句"未发现问题"）；
 *    3. 一个极简的全局缓存（`useDoctor()`）：体检结果在「节点 / 中继与分流 / 出站与分流」
 *       三个 Tab 之间共用，节点行的健康灯与顶部体检面板用**同一份 level**，不出现两套口径。
 *
 *  防呆：unknown 永远不给修复入口（后端已强制，前端这里再判一次）。
 */
import { useSyncExternalStore } from 'react'
import { api } from './api'

export type DoctorLevel = 'ok' | 'warn' | 'error' | 'unknown' | 'info'

export type DoctorTone = 'ok' | 'warn' | 'bad' | 'neutral'

export interface DoctorLevelMeta {
  label: string
  tone: DoctorTone
  order: number
  what: string
}

/** 后端没给 levels 时的兜底（正常情况下用后端下发的同一份文案）。
 *  `info` 是**中性提示**（后端把"主机之外"的项从 warn 降级而来）：不计入「需要注意」、
 *  不产生黄色、默认折叠 —— 它讲的是云厂商侧/公网可达性，不是本机可用性问题。 */
export const DOCTOR_LEVELS: Record<DoctorLevel, DoctorLevelMeta> = {
  error: { label: '异常', tone: 'bad', order: 0, what: '这一项坏了，会直接影响连接（先修这个）' },
  warn: { label: '需要注意', tone: 'warn', order: 1, what: '还能用，但有隐患或更省事的做法（黄标不是坏）' },
  unknown: { label: '无法检查', tone: 'neutral', order: 2, what: '读不到状态，不等于正常；原因写在每一项里' },
  info: { label: '提示', tone: 'neutral', order: 3, what: '只是提示，不影响本机可用性（不计入需要注意）' },
  ok: { label: '正常', tone: 'ok', order: 4, what: '这一项没问题' },
}

export const DOCTOR_LEVEL_ORDER: DoctorLevel[] = ['error', 'warn', 'unknown', 'info', 'ok']

/** 有没有**真问题**（error / warn / unknown）。info 不算问题：它不影响本机可用性。 */
export function hasDoctorProblems(summary: DoctorSummary, total: number): boolean {
  if (!total) return false
  return (summary.error || 0) > 0 || (summary.warn || 0) > 0 || (summary.unknown || 0) > 0
}

/** 14 项体检 id → 中文短标题（内核给了 title 就用内核的；这里只是兜底/文档化的对照表）。
 *  与 `kctl server doctor` 的 14 个 id 一一对应，顺序同内核（FEATURES.zh.md §3.28 的表）。 */
export const DOCTOR_CHECK_LABELS: Record<string, string> = {
  'service.running': '服务在运行',
  'port.listening': '监听端口',
  'firewall.first_port': '首端口已放行',
  // 只说"宿主侧"：区间是否整段属于主机之外的网络策略，界面不展示（后端把这项降级成 info）
  'firewall.range_hint': '跳跃区间（宿主侧只看首端口）',
  'cert.mode': '证书模式与副本新鲜度',
  'cert.readable': '服务用户能读证书/私钥',
  'ech.config': 'ECH 配置',
  'obfs': 'obfs 混淆',
  'hop.conflict': '跳跃区间不冲突',
  'ipv6.quic': 'IPv6 / QUIC 源地址',
  'relay.state': '中继状态',
  'auth.users': '认证与用户',
  'disk.space': '磁盘空间',
  'kctl.version': '面板 / kctl 版本匹配',
}

/** 列表行标题：内核 title 优先，缺了用对照表，再缺就用 id（绝不显示空白）。 */
export function checkTitle(id: string, title?: string): string {
  return (title || '').trim() || DOCTOR_CHECK_LABELS[id] || id
}

export function levelMeta(level: string, levels?: Record<string, DoctorLevelMeta>): DoctorLevelMeta {
  const hit = (levels && levels[level]) || DOCTOR_LEVELS[level as DoctorLevel]
  return hit || DOCTOR_LEVELS.unknown
}

export function levelTone(level: string, levels?: Record<string, DoctorLevelMeta>): DoctorTone {
  return levelMeta(level, levels).tone
}

export function levelLabel(level: string, levels?: Record<string, DoctorLevelMeta>): string {
  return levelMeta(level, levels).label
}

export interface DoctorFixDispatch {
  method: string
  path: string
  body: Record<string, unknown>
  label: string
  restarts: boolean
}

export interface DoctorFix {
  kind: 'action' | 'command' | 'none'
  action: string
  params: Record<string, unknown>
  command: string
  label: string
  impact: string
  hint: string
  look_at: string
  dispatch: DoctorFixDispatch | null
  why_no_dispatch: string
}

export interface DoctorCheck {
  id: string
  level: DoctorLevel
  level_label: string
  tone: DoctorTone
  title: string
  detail: string
  evidence: Record<string, unknown>
  why: string
  docs: string
  fix: DoctorFix
  node: string
}

export interface DoctorNodeHealth {
  name: string
  level: DoctorLevel
  unit: string
  active: boolean
  state: string
  enabled: string
  reasons: string[]
}

export interface DoctorSummary {
  ok: number
  warn: number
  error: number
  unknown: number
  /** 中性提示（后端降级的"主机之外"项）：不计入「需要注意」，不影响摘要颜色 */
  info?: number
}

export interface DoctorView {
  available: boolean
  partial?: boolean
  reason?: string
  role?: string
  node?: string
  scope?: {
    mode?: string
    node?: string
    nodes?: string[]
    other_nodes?: string[]
    note?: string
    /** 显眼的一行：「节点 X」/「整机（内核口径 auto，落在 default）」 */
    label?: string
    /** 整机口径（auto / 模板 default）→ 节点级修复不派发 */
    auto?: boolean
    auto_downgraded?: boolean
    /** 后端在没选中节点时自动选了谁（first_active = 首个运行中的节点） */
    resolved_from?: string
    requested_node?: string
  }
  version?: { core?: string; panel?: string; kctl?: number }
  can_fix?: boolean
  fix_blocked_reason?: string
  summary: DoctorSummary
  total: number
  all_ok: boolean
  checks: DoctorCheck[]
  nodes: DoctorNodeHealth[]
  levels?: Record<string, DoctorLevelMeta>
  fix_actions?: Record<string, { label?: string; path?: string; method?: string; restarts?: boolean }>
  notes?: string[]
  kctl?: string
  duration_ms?: number
}

/** 体检列表排序：异常 → 注意 → 无法检查 → 正常（同级保持内核给的顺序）。
 *  用户第一眼要看到"坏的"，所以 ok 压在最底下。 */
export function sortDoctorChecks(checks: DoctorCheck[]): DoctorCheck[] {
  const rank = (l: string) => {
    const i = DOCTOR_LEVEL_ORDER.indexOf(l as DoctorLevel)
    return i < 0 ? 2 : i
  }
  return checks
    .map((c, i) => ({ c, i }))
    .sort((a, b) => (rank(a.c.level) - rank(b.c.level)) || (a.i - b.i))
    .map((x) => x.c)
}

/** 顶部一行摘要：`3 项正常 · 2 项需要注意 · 1 项异常 · 1 项无法检查`。
 *  全部正常时只回一句"未发现问题"（不铺一排绿条）。 */
export function doctorSummaryText(summary: DoctorSummary, total: number): string {
  if (!total) return '没有可体检的项'
  if (isDoctorAllHealthy(summary, total)) return '未发现问题'
  const parts: string[] = []
  if (summary.ok) parts.push(`${summary.ok} 项正常`)
  if (summary.warn) parts.push(`${summary.warn} 项需要注意`)
  if (summary.error) parts.push(`${summary.error} 项异常`)
  if (summary.unknown) parts.push(`${summary.unknown} 项无法检查`)
  return parts.join(' · ')
}

/** 其它 Tab 顶部的短徽标（只显示"要你管"的那几项）。 */
export function doctorBadgeText(summary: DoctorSummary, total: number): string {
  if (!total) return '无法体检'
  if (isDoctorAllHealthy(summary, total)) return '未发现问题'
  const parts: string[] = []
  if (summary.error) parts.push(`${summary.error} 异常`)
  if (summary.warn) parts.push(`${summary.warn} 注意`)
  if (summary.unknown) parts.push(`${summary.unknown} 无法检查`)
  return parts.join(' · ') || '未发现问题'
}

/** 一行摘要的 tone：有异常就是红，否则有注意/无法检查就是黄，否则绿。 */
export function doctorSummaryTone(summary: DoctorSummary, total: number): DoctorTone {
  if (!total) return 'neutral'
  if (summary.error) return 'bad'
  if (summary.warn || summary.unknown) return 'warn'
  return 'ok'
}

/** 除 info 之外全部通过：ok + info === total（info 不算问题，也不让摘要变黄）。 */
export function isDoctorAllHealthy(summary: DoctorSummary, total: number): boolean {
  if (!total) return false
  if ((summary.error || 0) || (summary.warn || 0) || (summary.unknown || 0)) return false
  return (summary.ok || 0) + (summary.info || 0) === total
}

/** 这个节点在体检结果里的健康灯（与面板顶部同一份 level）。 */
export function doctorLevelForNode(view: DoctorView | null | undefined, name: string): DoctorNodeHealth | null {
  if (!view || !view.available) return null
  return (view.nodes || []).find((n) => n.name === name) || null
}

/** evidence → 可直接渲染的 "键: 值" 行（对象/数组用紧凑 JSON，长列表截断）。 */
export function evidenceRows(ev: Record<string, unknown> | null | undefined): { key: string; value: string }[] {
  if (!ev || typeof ev !== 'object') return []
  const rows: { key: string; value: string }[] = []
  for (const [k, v] of Object.entries(ev)) {
    if (v === null || v === undefined) {
      rows.push({ key: k, value: '—' })
      continue
    }
    if (typeof v === 'object') {
      let text = ''
      try {
        text = JSON.stringify(v)
      } catch {
        text = String(v)
      }
      rows.push({ key: k, value: text.length > 220 ? `${text.slice(0, 220)}…` : text })
      continue
    }
    const text = String(v)
    rows.push({ key: k, value: text.length > 220 ? `${text.slice(0, 220)}…` : text })
  }
  return rows
}

/** 这一项能不能给「修复」入口。
 *  unknown 一律 false（防呆：状态都没读到，不许动手）；只有登记过 dispatch 的动作，
 *  或内核给了可直接复制的命令，才算有入口。 */
export function hasFixEntry(check: DoctorCheck): boolean {
  if (!check || check.level === 'unknown') return false
  const fix = check.fix
  if (!fix) return false
  if (fix.kind === 'action') return !!fix.dispatch
  if (fix.kind === 'command') return !!fix.command
  return false
}

/** 修复按钮的短标签（action → "修复：重启节点"；command → "查看修复命令"）。 */
export function fixEntryLabel(check: DoctorCheck): string {
  const fix = check.fix
  if (!fix) return ''
  if (fix.kind === 'action') return `修复：${fix.label || '执行'}`
  if (fix.kind === 'command') return '修复命令'
  return ''
}

/** 执行一个 action 型修复（**只走既有写端点**；真正的二次确认在弹窗里）。 */
export async function runDoctorFix(fix: DoctorFix): Promise<unknown> {
  const d = fix.dispatch
  if (!d) throw new Error('这一项没有可派发的修复入口')
  const method = (d.method || 'POST').toUpperCase()
  if (method === 'POST') return api.post<unknown>(d.path, d.body)
  if (method === 'DELETE') return api.del<unknown>(d.path, d.body)
  if (method === 'PUT') return api.put<unknown>(d.path, d.body)
  throw new Error(`不支持的修复方法：${method}`)
}

/* ------------------------------------------------------------------ 全局缓存 */

interface DoctorState {
  view: DoctorView | null
  loading: boolean
  error: string
  open: boolean
  /** 手动展开"全部正常时"的明细列表（默认不铺绿条） */
  showOk: boolean
  /** 当前选中的节点（"" = 整机口径）。体检请求与「当前体检范围」都跟它走。 */
  focus: string
  /** 当前 view 的缓存键（node + 后端版本）；写操作后置空 = 失效 */
  key: string
  /** 已被写操作标记为过期（下次 open/load 必须重拉，不许复用旧结论） */
  stale: boolean
}

let state: DoctorState = {
  view: null, loading: false, error: '', open: false, showOk: false,
  focus: '', key: '', stale: false,
}
const listeners = new Set<() => void>()

function emit() {
  for (const fn of listeners) fn()
}

function setState(patch: Partial<DoctorState>) {
  state = { ...state, ...patch }
  emit()
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

function getSnapshot(): DoctorState {
  return state
}

/** 缓存键：**node + 后端版本**（core / kctl rev）。
 *  同一节点但后端升级过、或换了节点，都不能复用旧结论。 */
export function doctorCacheKey(node: string, view: DoctorView | null): string {
  if (!view) return ''
  return `${node || ''}|${view.version?.core || ''}|${view.version?.kctl ?? 0}`
}

/** 体检范围文案：`节点 <名字>` / `整机（…）`（后端 scope.label 优先）。 */
export function doctorScopeText(view: DoctorView | null | undefined): string {
  if (!view) return ''
  const label = view.scope?.label || ''
  if (label) return label
  const node = view.scope?.node || view.node || ''
  if (view.scope?.mode === 'name' && node) return `节点 ${node}`
  return node ? `整机（落在 ${node}）` : '整机'
}

/** 缓存失效：写操作（启停 / 删除 / 放行 / apply / 建节点 / 保存中继服务端）后必须调。
 *  清掉 view（节点行的体检灯同时消失，不会出现"运行中 + 服务没在跑"并存的旧结论）
 *  并把缓存键置空，下一次 load 必定重新拉。 */
export function invalidateDoctor(): void {
  setState({ view: null, key: '', stale: true })
}

/** 写操作成功后：失效 + **立刻重拉**（不等用户手点「体检」）。 */
export function reloadDoctorAfterWrite(): void {
  invalidateDoctor()
  void refreshDoctor()
}

/** 拉一次体检（node 为空 = 整机口径，后端会先取"首个运行中的节点"）。
 *  缓存键（node + 后端版本）命中且未失效 → 直接复用，不重复打 kctl。 */
export async function loadDoctor(node?: string, opts?: { force?: boolean }): Promise<void> {
  if (state.loading) return
  const focus = node === undefined ? state.focus : node
  if (!opts?.force && state.view && !state.stale
      && state.key === doctorCacheKey(focus, state.view)) {
    return
  }
  setState({ loading: true, focus })
  try {
    const q = focus ? `?node=${encodeURIComponent(focus)}` : ''
    const view = await api.get<DoctorView>(`/api/client/hysteria2/doctor${q}`)
    setState({
      view, loading: false, error: '', focus,
      key: doctorCacheKey(focus, view), stale: false,
    })
  } catch (e) {
    setState({ loading: false, error: e instanceof Error ? e.message : String(e) })
  }
}

/** 刷新（忽略缓存） */
export function refreshDoctor(node?: string): Promise<void> {
  setState({ view: null, key: '', stale: true })
  return loadDoctor(node, { force: true })
}

/** 选中"当前体检的节点"（节点行点名字 / 「体检对象」按钮）：换节点必须重拉。 */
export function setDoctorFocus(node: string): void {
  if ((node || '') === state.focus && state.view) return
  setState({ focus: node || '', view: null, key: '', stale: true })
  void refreshDoctor(node || '')
}

export function setDoctorOpen(open: boolean): void {
  setState({ open })
  if (open && (!state.view || state.stale) && !state.loading) void loadDoctor()
}

export function toggleDoctorShowOk(showOk?: boolean): void {
  setState({ showOk: showOk === undefined ? !state.showOk : showOk })
}

/** 供「其它 Tab 的体检徽标」用：打开顶部体检面板并把它滚进视野。 */
export function openDoctorPanel(): void {
  setDoctorOpen(true)
  if (typeof document !== 'undefined') {
    const el = document.getElementById('hy2-doctor')
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }
}

export function useDoctor(): DoctorState {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
}
