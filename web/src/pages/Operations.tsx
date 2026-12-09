import React, { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, Download, Eraser, FileText, HardDrive, ListChecks, Network,
  RefreshCw, Search, ShieldAlert, Terminal,
} from 'lucide-react'
import { api, fmtBytes, fmtTime, timeAgo, type TaskRow } from '../lib/api'
import { withBase } from '../lib/base'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, Help, KV, LoadingState, Modal, PageHeader, Progress,
  ProjectMark, Spinner, Tabs, useToast,
} from '../components/ui'
import { TaskDrawer, TaskStateBadge } from '../components/ActionRunner'

const STATES = ['all', 'running', 'succeeded', 'failed', 'queued', 'cancelled']
const STATE_LABELS: Record<string, string> = { all: '全部', running: '进行中', succeeded: '成功', failed: '失败', queued: '排队', cancelled: '已取消' }

type TabKey = 'tasks' | 'oplog' | 'installlogs' | 'kernellogs' | 'lan'

const TABS: { id: TabKey; label: React.ReactNode }[] = [
  { id: 'tasks', label: '任务' },
  { id: 'oplog', label: '操作日志' },
  { id: 'installlogs', label: '安装日志' },
  { id: 'kernellogs', label: '内核日志' },
  { id: 'lan', label: '局域网入口' },
]

/**
 * 运维中心。
 *
 * 原来这一页只有「任务」列表。用户提了三件事，这里落成三个新标签页：
 *
 *  A) **操作日志**："我点了什么、它报了什么" —— 谁/时间/内核/动作/参数摘要（脱敏）/
 *     结果/错误原文前 N 行/耗时，可按内核·动作·结果·时间筛选、按用户名搜索、导出 CSV/JSON。
 *     保留策略（7 天一循环之类）在「系统设置」里配，这一页只显示当前占用。
 *  B) **内核日志**：四个内核的日志来源盘点（journald / 自己的文件）、尾部读取、下载、
 *     以及清空（危险动作：二次确认 + 影响说明 + 建议先下载）。
 *  C) **局域网入口**：端口优先来自**真实监听**（ss），配置文件只兜底；没装就如实说
 *     "未安装"并给安装入口（只给入口，PCC 不执行安装）。
 *  D) **安装日志**：用户问"从我们安装开始就有那个日志吗？还是说我要进到 WEB 界面
 *     才会有？" → install.sh 第一步就写文件日志，装完并进操作日志（来源=安装/更新）。
 *     这一页列历史安装/更新日志文件、摘要与失败步骤，并可下载原文（≤1 MiB 截断）。
 */
export default function Operations() {
  const [tab, setTab] = useState<TabKey>('tasks')
  return (
    <div className="space-y-4">
      <PageHeader
        title="运维中心"
        subtitle="任务历史、操作日志、内核日志与本机局域网入口"
      />
      <Tabs tabs={TABS} value={tab} onChange={setTab} />
      {tab === 'tasks' && <TasksPanel />}
      {tab === 'oplog' && <OplogPanel />}
      {tab === 'installlogs' && <InstallLogsPanel />}
      {tab === 'kernellogs' && <KernelLogsPanel />}
      {tab === 'lan' && <LanPanel />}
    </div>
  )
}

/* ================================================================== 任务（原有） */
function TasksPanel() {
  const { projects, hosts } = useStore()
  const [rows, setRows] = useState<TaskRow[]>([])
  const [counts, setCounts] = useState<Record<string, number>>({})
  const [loading, setLoading] = useState(true)
  const [state, setState] = useState('all')
  const [q, setQ] = useState('')
  const [hostId, setHostId] = useState('')
  const [projectId, setProjectId] = useState('')
  const [taskId, setTaskId] = useState<string | null>(null)

  const load = async () => {
    setLoading(true)
    try {
      const qs = new URLSearchParams({ limit: '200' })
      if (state === 'running') qs.set('states', 'queued,dispatched,running')
      else if (state !== 'all') qs.set('state', state)
      if (hostId) qs.set('host_id', hostId)
      if (projectId) qs.set('project_id', projectId)
      if (q.trim()) qs.set('q', q.trim())
      const r = await api.get<{ tasks: TaskRow[]; counts: Record<string, number> }>(`/api/tasks?${qs}`)
      setRows(r.tasks ?? []); setCounts(r.counts ?? {})
    } finally { setLoading(false) }
  }

  useEffect(() => { void load() }, [state, hostId, projectId])

  // live refresh while something is running
  useEffect(() => {
    const t = setInterval(() => {
      if (rows.some((r) => ['queued', 'dispatched', 'running'].includes(r.state))) void load()
    }, 5000)
    return () => clearInterval(t)
  }, [rows])

  const runningCount = (counts.queued ?? 0) + (counts.dispatched ?? 0) + (counts.running ?? 0)

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        <Mini label="总任务" value={Object.values(counts).reduce((a, b) => a + b, 0)} />
        <Mini label="进行中" value={runningCount} tone="info" />
        <Mini label="成功" value={counts.succeeded ?? 0} tone="ok" />
        <Mini label="失败" value={counts.failed ?? 0} tone="bad" />
        <Mini label="超时/取消" value={(counts.timeout ?? 0) + (counts.cancelled ?? 0)} tone="warn" />
      </div>

      <Card>
        <div className="flex flex-col gap-2 p-3 lg:flex-row lg:items-center">
          <div className="flex gap-1 rounded-lg border border-line p-0.5">
            {STATES.map((s) => (
              <button key={s} onClick={() => setState(s)}
                className={clsx('rounded-md px-2 py-1 text-[11.5px] font-medium transition-colors',
                  state === s ? 'bg-accent/15 text-accent' : 'text-muted hover:text-ink')}>
                {STATE_LABELS[s]}
              </button>
            ))}
          </div>
          <div className="relative flex-1">
            <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" />
            <input className="input pl-8" placeholder="搜索任务标题 / 动作 / ID"
              value={q} onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') void load() }} />
          </div>
          <select className="input w-auto" value={hostId} onChange={(e) => setHostId(e.target.value)}>
            <option value="">全部主机</option>
            {hosts.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
          </select>
          <select className="input w-auto" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">全部内核</option>
            {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          <button className="btn-outline btn-sm" onClick={() => void load()} disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />}
          </button>
        </div>
      </Card>

      <Card>
        {loading && rows.length === 0 ? (
          <LoadingState label="正在读取任务…" />
        ) : rows.length === 0 ? (
          <EmptyState icon={<ListChecks size={18} />} title="没有任务"
            hint="所有安装、更新、节点创建与分享操作都会记录在这里。" />
        ) : (
          <div className="table-wrap">
            <table className="w-full min-w-[980px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th">任务</th>
                  <th className="th">主机</th>
                  <th className="th">项目 / 角色</th>
                  <th className="th">动作</th>
                  <th className="th">进度</th>
                  <th className="th">状态</th>
                  <th className="th">开始</th>
                  <th className="th">耗时</th>
                  <th className="th">操作人</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.id} className="row cursor-pointer" onClick={() => setTaskId(t.id)}>
                    <td className="td max-w-[18rem]">
                      <div className="truncate text-[12.5px] font-medium">{t.title}</div>
                      <div className="truncate font-mono text-[10px] text-muted">{t.id}</div>
                    </td>
                    <td className="td text-[11.5px]">{t.host_name ?? t.host_id ?? '—'}</td>
                    <td className="td">
                      {t.project_id ? (
                        <div className="flex items-center gap-1.5">
                          <ProjectMark projectId={t.project_id} size="sm" />
                          <span className="text-[11px]">{t.project_id}</span>
                          {t.role && <Badge tone={t.role === 'server' ? 'accent' : 'info'}>
                            {t.role === 'server' ? 'S' : 'C'}</Badge>}
                        </div>
                      ) : <span className="text-[11px] text-muted">—</span>}
                    </td>
                    <td className="td font-mono text-[10.5px] text-muted">{t.action}</td>
                    <td className="td w-24"><Progress value={t.progress ?? 0} /></td>
                    <td className="td"><TaskStateBadge state={t.state} /></td>
                    <td className="td text-[10.5px] text-muted">
                      {t.started_at ? timeAgo(t.started_at) : timeAgo(t.created_at)}
                    </td>
                    <td className="td font-mono text-[10.5px] text-muted">
                      {t.ended_at && t.started_at ? `${Math.round(t.ended_at - t.started_at)}s` : '—'}
                    </td>
                    <td className="td text-[10.5px] text-muted">{t.created_by ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <TaskDrawer taskId={taskId} onClose={() => { setTaskId(null); void load() }} />
    </div>
  )
}

/* ================================================================== 操作日志 */
interface OplogItem {
  id: number; ts: number; kind: string; ref: string; task_id: string | null
  actor: string; host_id: string; project_id: string; role: string
  action: string; phase: string; params: unknown; result: string
  error_head: string; duration_ms: number | null; ip: string; detail: unknown
  result_label?: string
}
interface OplogResp {
  items: OplogItem[]; total: number; limit: number; offset: number
  facets: { kernels: string[]; actions: string[]; results: string[]; actors: string[]
    sources?: string[]; source_labels?: Record<string, string> }
}
interface OplogStats {
  rows: number; errors: number; bytes: number; avg_row_bytes: number
  db_size: number; max_rows: number; estimate_at_cap: number | null
  oldest: number | null; newest: number | null; note: string
  settings: { retention_days: number; error_retention_days: number; max_rows: number }
}

const RESULT_TONE: Record<string, 'ok' | 'bad' | 'warn' | 'info' | 'neutral'> = {
  ok: 'ok', failed: 'bad', timeout: 'warn', rollback: 'warn',
  cancelled: 'neutral', running: 'info', queued: 'info',
}
const RESULT_TEXT: Record<string, string> = {
  ok: '成功', failed: '失败', timeout: '超时', rollback: '回滚',
  cancelled: '取消', running: '进行中', queued: '排队',
}
//: 来源筛选：op = 面板操作（任务 + 审计），install/update = install.sh 的安装日志记录
const SOURCE_OPTIONS = [
  { value: '', label: '全部来源' },
  { value: 'op', label: '操作' },
  { value: 'install', label: '安装' },
  { value: 'update', label: '更新' },
]
const INSTALL_KINDS = new Set(['install', 'update'])

const RANGE_OPTIONS = [
  { value: '1h', label: '近 1 小时' },
  { value: '24h', label: '近 24 小时' },
  { value: '7d', label: '近 7 天' },
  { value: '30d', label: '近 30 天' },
  { value: '', label: '全部时间' },
]

function OplogPanel() {
  const { push } = useToast()
  const [data, setData] = useState<OplogResp | null>(null)
  const [stats, setStats] = useState<OplogStats | null>(null)
  const [loading, setLoading] = useState(true)
  const [kernel, setKernel] = useState('')
  const [action, setAction] = useState('')
  const [result, setResult] = useState('')
  const [actor, setActor] = useState('')
  const [q, setQ] = useState('')
  const [range, setRange] = useState('24h')
  const [source, setSource] = useState('')
  const [openId, setOpenId] = useState<number | null>(null)

  const qs = useMemo(() => {
    const p = new URLSearchParams({ limit: '200' })
    if (kernel) p.set('kernel', kernel)
    if (action) p.set('action', action)
    if (result) p.set('result', result)
    if (actor.trim()) p.set('actor', actor.trim())
    if (q.trim()) p.set('q', q.trim())
    if (range) p.set('range', range)
    if (source) p.set('source', source)
    return p
  }, [kernel, action, result, actor, q, range, source])

  const load = async () => {
    setLoading(true)
    try {
      setData(await api.get<OplogResp>(`/api/oplog?${qs}`))
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [qs])
  useEffect(() => {
    void api.get<OplogStats>('/api/oplog/stats').then(setStats).catch(() => {})
  }, [])

  const exportAs = (format: 'csv' | 'json') => {
    const p = new URLSearchParams(qs)
    p.set('format', format)
    p.set('limit', '2000')
    const a = document.createElement('a')
    a.href = withBase(`/api/oplog/export?${p}`)
    a.rel = 'noopener'
    document.body.appendChild(a)
    a.click()
    a.remove()
    push('ok', `已导出 ${format.toUpperCase()}（最多 2000 条，内容已脱敏）`)
  }

  const facets = data?.facets
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Mini label="日志行数" value={stats?.rows ?? 0} />
        <Mini label="其中错误/回滚" value={stats?.errors ?? 0} tone="bad" />
        <Mini label="估算占用" text={stats ? fmtBytes(stats.bytes) : '—'} />
        <Mini label="保留策略" text={stats
          ? (stats.settings.retention_days ? `${stats.settings.retention_days} 天` : '永久')
          : '—'} />
      </div>

      <Card>
        <div className="flex flex-col gap-2 p-3 lg:flex-row lg:flex-wrap lg:items-center">
          <select className="input w-auto" value={source} onChange={(e) => setSource(e.target.value)}>
            {SOURCE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
          <select className="input w-auto" value={kernel} onChange={(e) => setKernel(e.target.value)}>
            <option value="">全部内核</option>
            {(facets?.kernels ?? []).map((k) => <option key={k} value={k}>{k}</option>)}
          </select>
          <select className="input w-auto" value={action} onChange={(e) => setAction(e.target.value)}>
            <option value="">全部动作</option>
            {(facets?.actions ?? []).map((a) => <option key={a} value={a}>{a}</option>)}
          </select>
          <select className="input w-auto" value={result} onChange={(e) => setResult(e.target.value)}>
            <option value="">全部结果</option>
            <option value="ok">成功</option>
            <option value="error">错误（失败/超时/回滚）</option>
            {(facets?.results ?? []).filter((r) => r !== 'ok').map((r) => (
              <option key={r} value={r}>{RESULT_TEXT[r] ?? r}</option>
            ))}
          </select>
          <select className="input w-auto" value={range} onChange={(e) => setRange(e.target.value)}>
            {RANGE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
          <div className="relative min-w-[10rem] flex-1">
            <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" />
            <input className="input pl-8" placeholder="按用户名搜索（如 admin）"
              value={actor} onChange={(e) => setActor(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') void load() }} />
          </div>
          <div className="relative min-w-[10rem] flex-1">
            <input className="input" placeholder="关键字（动作/参数/错误原文）"
              value={q} onChange={(e) => setQ(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') void load() }} />
          </div>
          <button className="btn-outline btn-sm" onClick={() => void load()} disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />}
          </button>
          <button className="btn-outline btn-sm" onClick={() => exportAs('csv')}>
            <Download size={13} /> CSV
          </button>
          <button className="btn-outline btn-sm" onClick={() => exportAs('json')}>
            <Download size={13} /> JSON
          </button>
        </div>
      </Card>

      <Card>
        {loading && (!data || data.items.length === 0) ? (
          <LoadingState label="正在读取操作日志…" />
        ) : !data || data.items.length === 0 ? (
          <EmptyState icon={<FileText size={18} />}
            title="没有匹配的操作日志"
            hint="这里的每一行都来自真实的 tasks / audit 记录（参数已脱敏）。" />
        ) : (
          <div className="table-wrap">
            <table className="w-full min-w-[1000px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th w-32">时间</th>
                  <th className="th">操作人</th>
                  <th className="th">内核</th>
                  <th className="th">动作</th>
                  <th className="th">阶段</th>
                  <th className="th">结果</th>
                  <th className="th">耗时</th>
                  <th className="th">参数摘要 / 错误</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((item) => {
                  const open = openId === item.id
                  return (
                    <React.Fragment key={item.id}>
                      <tr className="row cursor-pointer" onClick={() => setOpenId(open ? null : item.id)}>
                        <td className="td font-mono text-[10.5px] text-muted">{fmtTime(item.ts)}</td>
                        <td className="td text-[11.5px]">{item.actor || '—'}</td>
                        <td className="td text-[11px]">
                          {item.project_id
                            ? <span className="inline-flex items-center gap-1">
                                <ProjectMark projectId={item.project_id} size="sm" />{item.project_id}
                              </span>
                            : <span className="text-muted">—</span>}
                        </td>
                        <td className="td font-mono text-[10.5px]">
                          {item.action}
                          {INSTALL_KINDS.has(item.kind) && (
                            <div className="mt-0.5"><Badge tone="info">
                              {item.kind === 'update' ? '更新记录' : '安装记录'}</Badge></div>
                          )}
                        </td>
                        <td className="td text-[10.5px] text-muted">
                          {item.phase === 'start' ? '开始' : item.phase === 'finish' ? '结束' : '单点'}
                        </td>
                        <td className="td">
                          <Badge tone={RESULT_TONE[item.result] ?? 'neutral'}>
                            {item.result_label || RESULT_TEXT[item.result] || item.result}
                          </Badge>
                        </td>
                        <td className="td font-mono text-[10.5px] text-muted">
                          {item.duration_ms != null ? `${(item.duration_ms / 1000).toFixed(1)}s` : '—'}
                        </td>
                        <td className="td max-w-[26rem]">
                          <div className="truncate text-[10.5px] text-muted">
                            {item.error_head ? item.error_head.split('\n')[0]
                              : typeof item.params === 'string' ? item.params
                                : JSON.stringify(item.params ?? '') || '—'}
                          </div>
                          {item.error_head && <Badge tone="bad">有错误原文</Badge>}
                        </td>
                      </tr>
                      {open && (
                        <tr>
                          <td className="td bg-elevated/30" colSpan={8}>
                            {INSTALL_KINDS.has(item.kind) && (
                              <InstallSummaryBlock params={asInstallParams(item.params)} />
                            )}
                            <div className="grid gap-2 lg:grid-cols-2">
                              <div>
                                <div className="label">参数摘要（脱敏后）</div>
                                <pre className="code-block mt-1 max-h-56 overflow-auto rounded-lg p-2 font-mono text-[10.5px] leading-relaxed">
{typeof item.params === 'string' ? item.params : JSON.stringify(item.params, null, 2)}
                                </pre>
                              </div>
                              <div>
                                <div className="label">错误原文（前 10 行）</div>
                                <pre className={clsx('code-block mt-1 max-h-56 overflow-auto rounded-lg p-2 font-mono text-[10.5px] leading-relaxed',
                                  item.error_head && 'tone-danger')}>
{item.error_head || '无'}
                                </pre>
                              </div>
                            </div>
                            <div className="mt-2 flex flex-wrap gap-3 text-[10.5px] text-muted">
                              <span>任务：<span className="mono">{item.task_id || '—'}</span></span>
                              <span>来源：<span className="mono">{item.kind}</span></span>
                              <span>IP：<span className="mono">{item.ip || '—'}</span></span>
                              <span>ref：<span className="mono">{item.ref}</span></span>
                              <span>说明：{String(item.detail ?? '') || '—'}</span>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        {data && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-3 py-2 text-[10.5px] text-muted">
            <span>共 {data.total} 条，显示最近 {data.items.length} 条（导出上限 2000）</span>
            <span>
              保留策略在 <Link to="/settings" className="text-accent hover:underline">系统设置 → 日志保留</Link> 里调整
            </span>
          </div>
        )}
      </Card>
    </div>
  )
}

/* ================================================================== 安装/更新记录摘要 */
interface KctlLine { project: string; result: string; dest: string; message?: string }
interface StepLine { step: string; result: string; duration_ms?: number | null; msg?: string }
interface InstallParams {
  source?: string; mode?: string; role?: string; version?: string; commit?: string
  bind?: string; bind_scope?: string; entry_url?: string; unit?: string
  data_dir?: string; log_id?: string; log_path?: string; log_file?: string
  failed_step?: string; exit_code?: number | null; result?: string
  kctl?: KctlLine[]; steps?: StepLine[]; system?: Record<string, string>
  hints?: string[]
}

/** 参数摘要里带 log_id/log_path 的才当安装/更新记录渲染（其余照旧显示 JSON）。 */
function asInstallParams(params: unknown): InstallParams {
  if (!params || typeof params !== 'object') return {}
  const p = params as Record<string, unknown>
  if (!p.log_id && !p.log_path) return {}
  return p as InstallParams
}

function InstallSummaryBlock({ params }: { params: InstallParams }) {
  const kctl = params.kctl ?? []
  const steps = params.steps ?? []
  return (
    <div className="mb-2 rounded-lg border border-line bg-elevated/40 p-2.5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]">
        <Badge tone="info">安装/更新记录</Badge>
        <span><span className="text-muted">角色 </span><span className="mono">{params.role || '—'}</span></span>
        <span><span className="text-muted">版本 </span><span className="mono">{params.version || '—'}</span></span>
        <span><span className="text-muted">commit </span>
          <span className="mono">{(params.commit || '—').slice(0, 12)}</span></span>
        <span><span className="text-muted">监听 </span>
          <span className="mono">{params.bind || '—'}{params.bind_scope ? `（${params.bind_scope}）` : ''}</span></span>
        {params.failed_step
          ? <Badge tone="bad">失败步骤 {params.failed_step}</Badge>
          : <Badge tone="ok">没有失败步骤</Badge>}
        {params.exit_code != null && (
          <Badge tone={params.exit_code === 0 ? 'ok' : 'bad'}>退出码 {params.exit_code}</Badge>)}
      </div>
      {params.entry_url && (
        <div className="mt-1 text-[10.5px] text-muted">Web 入口：
          <span className="mono">{params.entry_url}</span></div>)}
      {kctl.length > 0 && (
        <div className="mt-1.5 text-[10.5px]">
          <div className="text-muted">kctl 分发结果（四核各一行）</div>
          {kctl.map((k) => (
            <div key={k.project} className="font-mono">
              {k.project}：{k.result}{k.dest ? `  ${k.dest}` : ''}
            </div>
          ))}
        </div>
      )}
      {steps.length > 0 && (
        <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[10.5px]">
          {steps.map((s) => (
            <span key={s.step}
              className={s.result === 'ok' ? 'text-muted' : 'tone-danger'}>
              {s.step}{s.duration_ms != null ? ` ${s.duration_ms}ms` : ''}
              {s.result !== 'ok' ? `（${s.result}）` : ''}
            </span>
          ))}
        </div>
      )}
      {params.log_id && (
        <a className="btn-outline btn-sm mt-2 inline-flex"
          href={withBase(`/api/oplog/install-logs/${encodeURIComponent(params.log_id)}`)}
          rel="noopener">
          <Download size={12} /> 下载完整安装日志
        </a>
      )}
      {params.log_path && (
        <div className="mt-1 break-all font-mono text-[10px] text-muted">{params.log_path}</div>)}
    </div>
  )
}

/* ================================================================== 安装日志 */
interface InstallLogItem {
  id: string; name: string; path: string; bytes: number; mtime: number
  mode: string; role: string; version: string; commit: string
  result: string; result_label: string; failed_step: string
  started_at: number | null; finished_at: number | null
  duration_ms: number | null; steps: number; kctl: KctlLine[]
  download_url: string
}
interface InstallLogsResp {
  dir: string; items: InstallLogItem[]; count: number; total_files: number
  limit: number; keep: number; note: string
}
interface InstallLogDetail {
  id: string; name: string; path: string; bytes: number
  returned_bytes: number; truncated: boolean; text: string; note: string
  filename: string; summary?: InstallParams
}

function InstallLogsPanel() {
  const { push } = useToast()
  const [data, setData] = useState<InstallLogsResp | null>(null)
  const [loading, setLoading] = useState(true)
  const [open, setOpen] = useState<InstallLogDetail | null>(null)
  const [busyId, setBusyId] = useState('')

  const load = async () => {
    setLoading(true)
    try {
      setData(await api.get<InstallLogsResp>('/api/oplog/install-logs?limit=50'))
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [])

  const showDetail = async (id: string) => {
    setBusyId(id)
    try { setOpen(await api.get<InstallLogDetail>(`/api/oplog/install-logs/${encodeURIComponent(id)}`)) }
    catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setBusyId('') }
  }

  const items = data?.items ?? []
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title="安装 / 更新日志" icon={<FileText size={13} />}
          subtitle={data?.note || 'install.sh 第一步就开始记录；装完会并进操作日志'} />
        <div className="flex flex-wrap items-center gap-2 px-4 py-2 text-[10.5px] text-muted">
          <span>目录：<span className="mono">{data?.dir || '—'}</span></span>
          <span>共 {data?.total_files ?? 0} 份（单独保留最近 {data?.keep ?? 20} 份）</span>
          <button className="btn-outline btn-sm ml-auto" onClick={() => void load()} disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />} 刷新
          </button>
        </div>
        {loading && items.length === 0 ? (
          <LoadingState label="正在读取安装/更新日志…" />
        ) : items.length === 0 ? (
          <EmptyState icon={<FileText size={18} />}
            title="还没有安装/更新日志"
            hint="下一次用 install.sh 安装或更新（--mode update）就会生成，失败也会有。" />
        ) : (
          <div className="table-wrap">
            <table className="w-full min-w-[900px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th w-36">时间</th>
                  <th className="th">结果</th>
                  <th className="th">模式</th>
                  <th className="th">角色 / 版本</th>
                  <th className="th">失败步骤</th>
                  <th className="th">阶段 / kctl</th>
                  <th className="th">大小</th>
                  <th className="th">文件</th>
                </tr>
              </thead>
              <tbody>
                {items.map((it) => (
                  <tr key={it.id} className="row cursor-pointer" onClick={() => void showDetail(it.id)}>
                    <td className="td font-mono text-[10.5px] text-muted">
                      {it.started_at ? fmtTime(it.started_at) : fmtTime(it.mtime)}
                    </td>
                    <td className="td">
                      <Badge tone={it.result === 'ok' ? 'ok' : 'bad'}>
                        {it.result_label || it.result}
                      </Badge>
                    </td>
                    <td className="td text-[11px]">{it.mode === 'update' ? '更新' : it.mode === 'install' ? '安装' : (it.mode || '—')}</td>
                    <td className="td text-[11px]">
                      {it.role || '—'} <span className="text-muted">v{it.version || '?'}</span>
                    </td>
                    <td className="td text-[10.5px]">
                      {it.failed_step ? <span className="tone-danger">{it.failed_step}</span>
                        : <span className="text-muted">—</span>}
                    </td>
                    <td className="td text-[10.5px] text-muted">
                      {it.steps} 个阶段 / {it.kctl.length} 核 kctl
                    </td>
                    <td className="td font-mono text-[10.5px]">{fmtBytes(it.bytes)}</td>
                    <td className="td max-w-[20rem]">
                      <div className="truncate font-mono text-[10px]">{it.id}</div>
                      {busyId === it.id && <Spinner />}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Modal open={!!open} onClose={() => setOpen(null)} width="xl"
        title={<span className="inline-flex items-center gap-1.5">
          <FileText size={14} /> {open?.name || '安装日志'}</span>}
        footer={<>
          <button className="btn-outline btn-sm" onClick={() => setOpen(null)}>关闭</button>
          {open && (
            <a className="btn-primary btn-sm inline-flex" rel="noopener"
              href={withBase(`/api/oplog/install-logs/${encodeURIComponent(open.id)}`)}>
              <Download size={13} /> 下载原文
            </a>
          )}
        </>}>
        {open && (
          <div className="space-y-3">
            <InstallSummaryBlock params={open.summary ?? {}} />
            <div className="text-[10.5px] text-muted">{open.note}</div>
            <pre className="code-block max-h-[52vh] overflow-auto rounded-lg p-2 font-mono text-[10.5px] leading-relaxed">
{open.text || '（空）'}
            </pre>
          </div>
        )}
      </Modal>
    </div>
  )
}

/* ================================================================== 内核日志 */
interface LogSource {
  id: string; kind: 'journal' | 'file'; unit: string; path: string; label: string
  size: number | null; mtime: number | null; exists: boolean; status: string
  clear: string; note: string
  rotation: { configured: boolean; files: string[]; suggested: boolean; note?: string }
  cleared_at?: number | null
}
interface KernelLogsResp {
  kernels: Record<string, { kernel: string; label: string; sources: LogSource[]
    installed: boolean; bytes: number; note: string }>
  journal: { ok: boolean; bytes: number; text: string; system_max_use: string
    storage: string; bounded: boolean; why: string; safe_option: string
    per_unit_vacuum_supported: boolean }
  capabilities: Record<string, boolean>
  vacuum: { commands: string[]; recommended: string; impact: string[] }
  role: string
}
interface TailResp {
  kernel: string; source: LogSource | null
  lines: { ts: string; host: string; ident: string; pid: number; message: string }[]
  ok: boolean; note?: string; command?: string; error?: string
  cleared_at?: number | null; truncated?: boolean; size?: number
}

const LINE_OPTIONS = [100, 200, 500, 1000, 2000]

function KernelLogsPanel() {
  const { push } = useToast()
  const [inv, setInv] = useState<KernelLogsResp | null>(null)
  const [kernel, setKernel] = useState('')
  const [sourceId, setSourceId] = useState('')
  const [lines, setLines] = useState(200)
  const [tail, setTail] = useState<TailResp | null>(null)
  const [loading, setLoading] = useState(false)
  const [clearing, setClearing] = useState<{ source: LogSource } | null>(null)
  // 危险操作确认：勾选框 + 主按钮（后端仍要求 confirm=来源 id，由前端自动填，
  // 用户只点一次；不再让人手打 CLEAR / 来源 id）
  const [ackClear, setAckClear] = useState(false)
  const [busy, setBusy] = useState(false)

  const loadInv = async () => {
    try {
      const r = await api.get<KernelLogsResp>('/api/kernels/logs')
      setInv(r)
      const first = Object.values(r.kernels).find((k) => k.sources.length > 0)
      if (!kernel && first) setKernel(first.kernel)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }
  useEffect(() => { void loadInv() }, [])

  const sources = kernel ? (inv?.kernels[kernel]?.sources ?? []) : []

  const loadTail = async () => {
    if (!kernel) return
    setLoading(true)
    try {
      const p = new URLSearchParams({ lines: String(lines) })
      if (sourceId) p.set('source', sourceId)
      setTail(await api.get<TailResp>(`/api/kernels/logs/${encodeURIComponent(kernel)}?${p}`))
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setLoading(false) }
  }
  useEffect(() => { void loadTail() }, [kernel, sourceId, lines])

  const download = () => {
    const p = new URLSearchParams({ lines: '2000' })
    if (sourceId) p.set('source', sourceId)
    const a = document.createElement('a')
    a.href = withBase(`/api/kernels/logs/${encodeURIComponent(kernel)}/download?${p}`)
    a.rel = 'noopener'
    document.body.appendChild(a)
    a.click()
    a.remove()
    push('ok', '已开始下载（单次上限 1 MiB，超出会标注截断）')
  }

  const doClear = async (dryRun: boolean) => {
    if (!clearing) return
    setBusy(true)
    try {
      const r = await api.post<{ ok: boolean; note?: string }>(
        `/api/kernels/logs/${encodeURIComponent(kernel)}/clear`,
        { source: clearing.source.id, confirm: clearing.source.id, dry_run: dryRun, backup: true })
      push('ok', r.note || (dryRun ? '预览完成' : '已处理'))
      if (!dryRun) {
        setClearing(null); setAckClear(false)
        await loadInv(); await loadTail()
      }
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  const journal = inv?.journal
  const confirmOk = !!clearing && ackClear
  return (
    <div className="space-y-4">
      {journal && (
        <Card>
          <CardHeader title="journald 总占用" icon={<HardDrive size={13} />}
            subtitle="journalctl 全局占用；面板不替你执行 vacuum" />
          <div className="grid gap-2 p-4 sm:grid-cols-3">
            <KV k="占用" v={fmtBytes(journal.bytes)} />
            <KV k="上限（SystemMaxUse）" v={journal.system_max_use || '未设置（只受磁盘比例约束）'} mono />
            <KV k="存储方式" v={journal.storage || '默认（persistent）'} mono />
          </div>
          <div className="space-y-1 border-t border-line/70 px-4 py-2 text-[10.5px] leading-relaxed text-muted">
            <div className="flex gap-1.5"><AlertTriangle size={12} className="mt-0.5 shrink-0" />
              <span>{journal.why}</span></div>
            <div className="flex gap-1.5"><ShieldAlert size={12} className="mt-0.5 shrink-0" />
              <span>{journal.safe_option}</span></div>
          </div>
        </Card>
      )}

      <Card>
        <div className="flex flex-col gap-2 p-3 lg:flex-row lg:items-center">
          <select className="input w-auto" value={kernel} onChange={(e) => setKernel(e.target.value)}>
            <option value="">选择内核</option>
            {Object.values(inv?.kernels ?? {}).map((k) => (
              <option key={k.kernel} value={k.kernel}>
                {k.label}（{k.sources.length} 个来源）
              </option>
            ))}
          </select>
          <select className="input w-auto min-w-[16rem]" value={sourceId}
            onChange={(e) => setSourceId(e.target.value)}>
            <option value="">默认来源</option>
            {sources.map((s) => (
              <option key={s.id} value={s.id}>{s.label}</option>
            ))}
          </select>
          <select className="input w-auto" value={lines}
            onChange={(e) => setLines(Number(e.target.value))}>
            {LINE_OPTIONS.map((n) => <option key={n} value={n}>最近 {n} 行</option>)}
          </select>
          <button className="btn-outline btn-sm"
            onClick={() => { void loadInv(); void loadTail() }} disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />} 刷新
          </button>
          <button className="btn-outline btn-sm" onClick={download} disabled={!kernel}>
            <Download size={13} /> 下载
          </button>
          <button className="btn-danger-ghost btn-sm" onClick={() => {
            const src = sources.find((s) => s.id === sourceId) || sources[0]
            if (!src) { push('err', '没有可清空的日志来源'); return }
            setClearing({ source: src }); setAckClear(false)
          }} disabled={!sources.length}>
            <Eraser size={13} /> 清空
          </button>
        </div>

        <div className="border-t border-line/70">
          <table className="w-full min-w-[820px]">
            <thead className="bg-elevated/40">
              <tr>
                <th className="th">日志来源</th>
                <th className="th">类型</th>
                <th className="th">大小</th>
                <th className="th">最后写入</th>
                <th className="th">轮转</th>
                <th className="th">能清空吗</th>
              </tr>
            </thead>
            <tbody>
              {sources.length === 0 && (
                <tr><td data-keep className="td text-[11px] text-muted" colSpan={6}>
                  本机没有找到它的日志来源（可能没安装，或它不写日志）
                </td></tr>
              )}
              {sources.map((s) => (
                <tr key={s.id} className={clsx('row cursor-pointer',
                  sourceId === s.id && 'bg-accent/5')}
                  onClick={() => setSourceId(s.id)}>
                  <td className="td max-w-[22rem]">
                    <div className="truncate font-mono text-[10.5px]">{s.label}</div>
                    {s.note && <div className="truncate text-[10px] tone-warn">{s.note}</div>}
                  </td>
                  <td className="td text-[10.5px]">
                    <Badge tone={s.kind === 'journal' ? 'info' : 'neutral'}>
                      {s.kind === 'journal' ? 'journald' : '文件'}
                    </Badge>
                  </td>
                  <td className="td font-mono text-[10.5px]">
                    {s.size != null ? fmtBytes(s.size) : '—'}
                  </td>
                  <td className="td text-[10.5px] text-muted">
                    {s.mtime ? timeAgo(s.mtime) : '—'}
                  </td>
                  <td className="td text-[10.5px]">
                    {s.kind === 'journal'
                      ? <Badge tone="neutral">journald 管理</Badge>
                      : s.rotation.configured
                        ? <Badge tone="ok">有</Badge>
                        : <Badge tone="warn">无（只涨不缩）</Badge>}
                  </td>
                  <td data-keep className="td text-[10.5px]">
                    {s.clear === 'truncate'
                      ? <span>可以（先备份再清空文件）</span>
                      : <span>只能视图级清空</span>}
                    {s.cleared_at ? (
                      <div className="text-[10px] text-muted">
                        上次清空：{fmtTime(s.cleared_at)}
                      </div>) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card>
        <CardHeader title="最近日志" icon={<Terminal size={13} />}
          subtitle={tail?.command || '读取来源的尾部'} />
        {tail?.note && (
          <div className="border-b border-line/70 px-4 py-2 text-[10.5px] leading-relaxed tone-warn">
            {tail.note}
          </div>
        )}
        {tail?.error && (
          <div className="border-b border-line/70 px-4 py-2 text-[10.5px] tone-danger">
            {tail.error}
          </div>
        )}
        <pre className="max-h-[26rem] overflow-auto p-3 font-mono text-[10.5px] leading-relaxed">
{(tail?.lines ?? []).map((row) => row.ts
  ? `${row.ts} ${row.ident}${row.pid ? `[${row.pid}]` : ''}: ${row.message}`
  : row.message).join('\n') || '（没有日志行）'}
        </pre>
      </Card>

      <Modal open={!!clearing} onClose={() => { setClearing(null); setAckClear(false) }}
        title={<span className="inline-flex items-center gap-1.5 text-danger">
          <AlertTriangle size={14} /> 清空日志（危险操作）</span>}
        footer={<>
          <button className="btn-outline btn-sm" onClick={() => setClearing(null)}>取消</button>
          <button className="btn-outline btn-sm" disabled={busy || !clearing}
            onClick={() => void doClear(true)}>先预览</button>
          <button className="btn-primary btn-sm" disabled={busy || !confirmOk}
            onClick={() => void doClear(false)}>
            {busy ? <Spinner /> : null} 确认清空
          </button>
        </>}>
        {clearing && (
          <div className="space-y-3 text-[11.5px] leading-relaxed">
            <KV k="来源" v={clearing.source.label} mono />
            <KV k="类型" v={clearing.source.kind === 'journal' ? 'journald（系统日志）' : '文件日志'} />
            <KV k="当前大小" v={clearing.source.size != null ? fmtBytes(clearing.source.size) : '—'} />
            <div className="rounded-lg border border-danger/30 bg-danger-soft/40 p-2.5 tone-danger">
              <div className="font-medium">会丢失历史排障信息</div>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {clearing.source.kind === 'journal' ? (
                  <>
                    <li>journald 不能"只清某个单元"：这里只做视图级清空（记录 cleared_at，之后只显示新的行）</li>
                    <li>磁盘上的旧日志仍在；回收空间要配 SystemMaxUse 或手动全局 vacuum</li>
                    <li>别用 <span className="mono">journalctl --vacuum-time=1s</span> —— 那会删掉 sshd 等所有单元的历史</li>
                  </>
                ) : (
                  <>
                    <li>文件会被清空（PCC 会先在同目录备份成 <span className="mono">*.pcc-bak-时间戳</span>）</li>
                    <li>内核进程会继续往这个文件追加新日志</li>
                  </>
                )}
                <li>建议：先点「下载」留一份，再清空</li>
              </ul>
            </div>
            <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-line px-2.5 py-2">
              <input type="checkbox" className="mt-0.5" checked={ackClear}
                onChange={(e) => setAckClear(e.target.checked)} />
              <span>
                我已了解：清空后上面的历史日志不可恢复
                {clearing.source.kind === 'journal'
                  ? '（journald 只做视图级清空，旧日志仍在磁盘上）'
                  : '（PCC 会先在同目录备份成 *.pcc-bak-时间戳）'}
              </span>
            </label>
            <button className="btn-outline btn-sm" onClick={download}>
              <Download size={13} /> 先下载再清空
            </button>
          </div>
        )}
      </Modal>
    </div>
  )
}

/* ================================================================== 局域网入口 */
interface LanInbound {
  scheme: string; bind_host: string; bind_port: number; listen: string; scope: string
  source: string; note: string; live?: boolean; port_source?: string
  pid?: number; process?: string; owner?: string; config_source?: string
}
interface LanEntry {
  kernel: string; label: string; installed: boolean; inbounds: LanInbound[]
  port_source: 'live' | 'config' | 'none'
  listener_check: { checked: boolean; available: boolean; why: string
    ports: { host: string; port: number; scheme: string }[] }
  install: { needed: boolean; entry: string; hint: string; command: string; note: string }
  lan_open: boolean; lan_urls: string[]; lan_reachable: Record<string, boolean>
  loopback_urls: string[]; lan_ips: string[]; notes: string[]
  warning: string
  action: { already_open?: boolean; needs_kernel_support?: boolean; reason?: string }
  installed_evidence: { dir: string
    unit: { unit: string; present: boolean; enabled: string }
    config_files: string[]; live_ports: unknown[] }
}
interface LanView {
  lan_ips: string[]; entries: LanEntry[]; role: string; applicable: boolean; note: string
}

const SOURCE_TONE: Record<string, 'ok' | 'warn' | 'neutral'> = {
  live: 'ok', config: 'warn', none: 'neutral',
}
const SOURCE_TEXT: Record<string, string> = {
  live: '真实监听（ss）', config: '配置文件兜底', none: '没有端口',
}

function LanPanel() {
  const { push } = useToast()
  const [view, setView] = useState<LanView | null>(null)
  const [loading, setLoading] = useState(true)

  const load = async () => {
    setLoading(true)
    try { setView(await api.get<LanView>('/api/kernels/lan')) }
    catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [])

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title="本机局域网地址" icon={<Network size={13} />}
          subtitle={view?.note || '端口优先来自真实监听，配置文件只兜底'} />
        <div className="flex flex-wrap items-center gap-2 p-4">
          {(view?.lan_ips ?? []).map((ip) => <Badge key={ip} tone="info">{ip}</Badge>)}
          <button className="btn-outline btn-sm ml-auto" onClick={() => void load()} disabled={loading}>
            {loading ? <Spinner /> : <RefreshCw size={13} />} 刷新
          </button>
        </div>
      </Card>

      {view && !view.applicable && (
        <Card>
          <CardHeader title="这一屏对服务端角色不适用" icon={<AlertTriangle size={13} />}
            subtitle={view.note}
            help={{ what: "服务端角色的内核监听的是对外协议端口（xray/mihomo/sing-box 的 0.0.0.0:26xxx/29xxx 之类），不是给局域网里的手机/电视填的代理地址。", when: "客户端角色上这一页会列出 SOCKS/HTTP 端口，并标出端口是真实监听（ss）还是配置文件兜底。" }} />
        </Card>
      )}

      {(view?.entries ?? []).map((e) => (
        <Card key={e.kernel}>
          <CardHeader
            title={<span className="inline-flex items-center gap-2">
              <ProjectMark projectId={e.kernel} size="sm" /> {e.label}
              <Badge tone={e.installed ? 'ok' : 'neutral'}>
                {e.installed ? '已安装' : '未安装'}
              </Badge>
              <Badge tone={SOURCE_TONE[e.port_source] ?? 'neutral'}>
                {SOURCE_TEXT[e.port_source] ?? e.port_source}
              </Badge>
            </span>}
            subtitle={e.installed_evidence.dir
              ? `目录 ${e.installed_evidence.dir}`
              : `单元 ${e.installed_evidence.unit.unit}（${e.installed_evidence.unit.present ? '存在' : '不存在'}）`}
          />
          <div className="space-y-3 p-4">
            {!e.installed && (
              <div className="rounded-lg border border-warn/30 bg-warn-soft/40 p-2.5 text-[11px] leading-relaxed tone-warn">
                <div className="font-medium">{e.install.hint}</div>
                {e.install.command && (
                  <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-all font-mono text-[10.5px]">
{e.install.command}
                  </pre>
                )}
                <div className="mt-1 text-[10.5px] text-muted">{e.install.note}</div>
                <Link to={e.install.entry} className="btn-outline btn-sm mt-2 inline-flex">
                  去安装页
                </Link>
              </div>
            )}

            {e.inbounds.length === 0 ? (
              <div data-keep className="text-[11px] text-muted">
                {e.installed ? '当前没有任何入站端口' : '未安装，因此没有端口可显示'}
              </div>
            ) : (
              <div className="table-wrap">
                <table className="w-full min-w-[720px]">
                  <thead className="bg-elevated/40">
                    <tr>
                      <th className="th">协议</th>
                      <th className="th">监听</th>
                      <th className="th">范围</th>
                      <th className="th">来源</th>
                      <th className="th">说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    {e.inbounds.map((ib) => (
                      <tr key={`${ib.scheme}-${ib.bind_host}-${ib.bind_port}`} className="row">
                        <td className="td text-[11px]">{ib.scheme}</td>
                        <td className="td font-mono text-[10.5px]">{ib.listen}</td>
                        <td className="td text-[10.5px]">
                          <Badge tone={ib.scope === 'loopback' ? 'neutral'
                            : ib.scope === 'lan' ? 'ok' : 'info'}>
                            {ib.scope === 'loopback' ? '仅本机'
                              : ib.scope === 'lan' ? '局域网' : '全部网卡'}
                          </Badge>
                        </td>
                        <td className="td font-mono text-[10px]">
                          {ib.live ? 'ss 实测' : '配置'}
                          <div className="text-muted">{ib.source}</div>
                        </td>
                        <td className="td max-w-[22rem] text-[10px] text-muted">{ib.note}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {e.lan_urls.length > 0 && (
              <div className="space-y-1">
                <div className="label">局域网设备可用的地址</div>
                {e.lan_urls.map((url) => (
                  <div key={url} className="flex items-center gap-2 font-mono text-[10.5px]">
                    <span>{url}</span>
                    <Badge tone={e.lan_reachable[url] ? 'ok' : 'warn'}>
                      {e.lan_reachable[url] ? '本机反连成功' : '本机反连失败'}
                    </Badge>
                  </div>
                ))}
              </div>
            )}

            {e.listener_check?.why && (
              <div className="text-[10.5px] leading-relaxed text-muted">
                端口来源说明：{e.listener_check.why}
              </div>
            )}
            {e.notes.filter(Boolean).map((n) => (
              <div key={n} className="text-[10.5px] leading-relaxed text-muted">· {n}</div>
            ))}
            <div className="text-[10.5px] leading-relaxed tone-warn">{e.warning}</div>
          </div>
        </Card>
      ))}
    </div>
  )
}

/* ================================================================== 小卡片 */
function Mini({ label, value, tone, text }:
  { label: string; value?: number; tone?: string; text?: string }) {
  return (
    <div className="card px-3 py-2.5">
      <div className="text-[10.5px] text-muted">{label}</div>
      <div className={clsx('mt-0.5 text-lg font-semibold tabular-nums',
        tone === 'ok' ? 'tone-ok' : tone === 'bad' ? 'tone-danger'
          : tone === 'warn' ? 'tone-warn' : tone === 'info' ? 'text-info' : '')}>
        {text ?? value ?? 0}
      </div>
    </div>
  )
}
