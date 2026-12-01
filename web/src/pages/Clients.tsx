/**
 * 客户端（Client）总览页。
 *
 * 对接：
 *   GET  /api/hosts/{host_id}/clients              —— 四个客户端并发探测
 *   POST /api/hosts/{host_id}/clients/refresh      —— {clients:["xray"]} 或 {}（全部）
 *   GET  /api/hosts                                —— 顶部主机选择器
 *
 * 约定：不修改 api.ts，所有响应结构用本文件的局部 interface；
 * 只展示真实数据，未安装与失败必须区分（未安装=中性，失败=红色 + 真实 error）。
 */
import React, { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, ChevronDown, ChevronRight, Layers, Link2, MonitorSmartphone, Network,
  RefreshCw, Server, Terminal, ArrowRight, Download } from 'lucide-react'
import { api, fmtTime, timeAgo } from '../lib/api'
import {
  Badge, Card, CardHeader, CopyButton, EmptyState, KV, Progress, ProjectMark,
  Spinner, Toggle, useToast,
} from '../components/ui'
import { LanCard, type LanFields } from './LanDistribution'

/* ------------------------------------------------------------------ 局部类型 */
type BadgeTone = NonNullable<React.ComponentProps<typeof Badge>['tone']>

const CLIENT_ORDER = ['xray', 'mihomo', 'sing-box', 'hysteria2'] as const
const CLIENT_NAME: Record<string, string> = {
  xray: 'Xray', mihomo: 'Mihomo', 'sing-box': 'Sing-box', hysteria2: 'Hysteria2',
}

interface ClientNode { name?: string; source?: string; status?: string }
interface ClientSubscription { name?: string; url_masked?: string }
interface ClientInbound {
  bind?: string; port?: number | null; proto?: string; process?: string
}

interface ClientSnap {
  client_id: string
  status: string
  error?: string
  installed?: boolean
  project_version?: string | null
  engine_version?: string | null
  service_name?: string | null
  service_status?: string | null
  node_count?: number
  nodes?: ClientNode[]
  subscription_count?: number
  subscription_refreshed_at?: number | null
  subscription_result?: string
  subscriptions?: ClientSubscription[]
  config_path?: string | null
  install_dir?: string | null
  inbounds?: ClientInbound[]
  lan?: LanFields
  log_hint?: string
  last_error?: string
  checked_at?: number | null
  duration_ms?: number
}

interface ClientsSummary {
  total: number; ok: number; not_installed: number; failed: number
  unsupported: number; unverified: number
}
interface ClientsResponse {
  clients: Record<string, ClientSnap>
  summary?: Partial<ClientsSummary>
  host?: {
    id: string; name: string
    transport?: { transport?: string; detail?: string; key?: string }
  }
  client_ids?: string[]
}

interface HostLite {
  id: string; name: string; online?: boolean
  kind?: string; ipv4?: string | null; address?: string | null
  transport?: string
  exec?: { transport?: string; detail?: string } | null
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

function summarize(clients: Record<string, ClientSnap>): ClientsSummary {
  const list = Object.values(clients)
  return {
    total: list.length,
    ok: list.filter((c) => c.status === 'ok').length,
    not_installed: list.filter((c) => c.status === 'not_installed').length,
    failed: list.filter((c) => c.status === 'failed').length,
    unsupported: list.filter((c) => c.status === 'unsupported').length,
    unverified: list.filter((c) => c.status === 'unverified').length,
  }
}

/* ------------------------------------------------------------------ 状态映射 */
// ok=绿 / not_installed=中性灰 / failed=红 / unsupported=灰 / unverified=琥珀
const STATUS_META: Record<string, { label: string; tone: BadgeTone }> = {
  ok: { label: '正常', tone: 'ok' },
  not_installed: { label: '未安装', tone: 'neutral' },
  failed: { label: '失败', tone: 'bad' },
  unsupported: { label: '不支持', tone: 'neutral' },
  unverified: { label: '待验证', tone: 'warn' },
}

function ClientStatusBadge({ status }: { status: string }) {
  const m = STATUS_META[status] ?? { label: status || '未知', tone: 'neutral' as BadgeTone }
  return <Badge tone={m.tone} dot>{m.label}</Badge>
}

function ServiceStatus({ status }: { status?: string | null }) {
  const s = (status ?? '').toLowerCase()
  if (!s || s === 'n/a' || s === 'unknown') return <Badge tone="neutral">—</Badge>
  if (s === 'active') return <Badge tone="ok" dot>运行中</Badge>
  if (s === 'inactive' || s === 'dead' || s === 'disabled') return <Badge tone="warn" dot>已停止</Badge>
  if (s === 'failed') return <Badge tone="bad" dot>失败</Badge>
  if (s === 'activating') return <Badge tone="info" dot>启动中</Badge>
  return <Badge tone="neutral" dot>{status}</Badge>
}

/* ------------------------------------------------------------------ 小部件 */
function Cell({ label, children, mono, title }: {
  label: string; children: React.ReactNode; mono?: boolean; title?: string
}) {
  return (
    <div className="min-w-0">
      <div className="text-[10px] uppercase tracking-wider text-muted">{label}</div>
      <div className={clsx('mt-0.5 truncate text-[12px]', mono && 'font-mono text-[11px]')}
        title={title}>{children}</div>
    </div>
  )
}

function Section({ icon, title, right, children }: {
  icon?: React.ReactNode; title: React.ReactNode; right?: React.ReactNode
  children: React.ReactNode
}) {
  return (
    <div>
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-[12px] font-semibold">
          {icon && <span className="text-muted">{icon}</span>}
          {title}
        </div>
        {right}
      </div>
      {children}
    </div>
  )
}

function RedError({ text }: { text: string }) {
  return (
    <div className="mt-2 break-words rounded-md border border-red-500/30 bg-red-500/10 px-2.5 py-1.5 font-mono text-[10.5px] leading-relaxed text-red-300">
      {text}
    </div>
  )
}

/* ------------------------------------------------------------------ 页面 */
export default function Clients() {
  const { push } = useToast()
  const [hosts, setHosts] = useState<HostLite[]>([])
  const [hostId, setHostId] = useState('')
  const [data, setData] = useState<ClientsResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [allBusy, setAllBusy] = useState(false)
  const [busy, setBusy] = useState<Record<string, boolean>>({})
  const [err, setErr] = useState('')
  const [cardErr, setCardErr] = useState<Record<string, string>>({})
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [nodesOpen, setNodesOpen] = useState<Record<string, boolean>>({})

  /* 主机列表（api.get，与 LAN 页一致） */
  useEffect(() => {
    let stop = false
    ;(async () => {
      try {
        const r = await api.get<{ hosts: HostLite[] }>('/api/hosts')
        if (stop) return
        const list = r.hosts ?? []
        setHosts(list)
        /* 不默认取第一台：客户端页必须以明确选中的目标主机为准。 */
        setHostId((cur) => (cur && list.some((h) => h.id === cur) ? cur : ''))
      } catch (e) {
        if (!stop) setErr(errText(e))
      }
    })()
    return () => { stop = true }
  }, [])

  const load = async (hid: string) => {
    setLoading(true); setErr(''); setCardErr({})
    try {
      const r = await api.get<ClientsResponse>(`/api/hosts/${hid}/clients`)
      setData(r)
    } catch (e) {
      setErr(errText(e)); setData(null)
    } finally { setLoading(false) }
  }
  useEffect(() => {
    if (!hostId) { setData(null); setErr(''); return }
    void load(hostId)
  }, [hostId])

  const clients = useMemo(() => data?.clients ?? {}, [data])
  const ids = useMemo(() => {
    const all = [...CLIENT_ORDER, ...(data?.client_ids ?? []), ...Object.keys(clients)]
    return [...new Set(all)].filter((id) => !!clients[id])
  }, [data, clients])
  const summary = useMemo(() => summarize(clients), [clients])
  const pct = summary.total ? Math.round((summary.ok / summary.total) * 100) : 0
  const allOpen = ids.length > 0 && ids.every((id) => open[id])

  const host = hosts.find((h) => h.id === hostId) ?? null
  const transportLabel = (host?.exec?.transport ?? host?.transport) === 'ssh' ? 'SSH' : '本机'

  const toggle = (cid: string) => setOpen((o) => ({ ...o, [cid]: !o[cid] }))
  const setAllOpen = (v: boolean) => {
    setOpen((o) => {
      const next = { ...o }
      ids.forEach((id) => { next[id] = v })
      return next
    })
  }

  /* 单个客户端刷新：只刷新该客户端，不影响其余三个 */
  const refreshOne = async (cid: string) => {
    if (!hostId) return
    const name = CLIENT_NAME[cid] ?? cid
    setBusy((b) => ({ ...b, [cid]: true }))
    setCardErr((m) => ({ ...m, [cid]: '' }))
    try {
      const r = await api.post<ClientsResponse>(
        `/api/hosts/${hostId}/clients/refresh`, { clients: [cid] })
      const snap = r.clients?.[cid]
      if (!snap) throw new Error(`刷新 ${name} 未返回数据`)
      setData((prev) => {
        const merged = { ...(prev?.clients ?? {}), [cid]: snap }
        return { ...(prev ?? r), clients: merged, summary: summarize(merged) }
      })
      push('ok', `${name} 已刷新`)
    } catch (e) {
      setCardErr((m) => ({ ...m, [cid]: errText(e) }))
      push('err', `${name} 刷新失败：${errText(e)}`)
    } finally {
      setBusy((b) => ({ ...b, [cid]: false }))
    }
  }

  /* 一键刷新全部四个客户端 */
  const refreshAll = async () => {
    if (!hostId) return
    setAllBusy(true); setErr(''); setCardErr({})
    try {
      const r = await api.post<ClientsResponse>(`/api/hosts/${hostId}/clients/refresh`, {})
      const merged = r.clients ?? {}
      setData({ ...r, clients: merged, summary: summarize(merged) })
      push('ok', `四个客户端已刷新：${summarize(merged).ok}/${summarize(merged).total} 正常`)
    } catch (e) {
      setErr(errText(e))
      push('err', `刷新全部失败：${errText(e)}`)
    } finally { setAllBusy(false) }
  }

  /* 目标主机卡片：标题里明确写出主机名与执行方式，选择器不再默认取第一台。 */
  const headerCard = (
    <Card>
      <div className="flex flex-col gap-3 p-4 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex min-w-0 items-start gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-elevated text-muted">
            <MonitorSmartphone size={18} />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-[15px] font-semibold leading-tight">客户端</h1>
              <Badge tone={host ? (host.online === false ? 'warn' : 'ok') : 'neutral'} dot>
                {host ? (host.online === false ? '主机离线' : '主机可执行') : '未选择目标'}
              </Badge>
            </div>
            <div className="mt-0.5 text-[11.5px] leading-relaxed text-muted">
              目标主机：
              <b className="text-ink">{host ? `${host.name}（${transportLabel}）` : '未选择'}</b>
              {host?.exec?.detail && <span> · {host.exec.detail}</span>}
            </div>
            <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted/85">
              四个客户端互不影响；数据全部来自目标主机，读不到即标记为「未安装 / 失败」。
            </div>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[11px] text-muted">展开详情</span>
          <Toggle checked={allOpen} onChange={setAllOpen} label="展开全部详情" />
          <select className="input w-auto max-w-[15rem]" value={hostId}
            onChange={(e) => setHostId(e.target.value)} disabled={hosts.length === 0}>
            <option value="">— 选择目标主机 —</option>
            {hosts.map((h) => (
              <option key={h.id} value={h.id}>
                {h.name}（{(h.exec?.transport ?? h.transport) === 'ssh' ? 'SSH' : '本机'}
                {h.online === false ? ' · 离线' : ''}）
              </option>
            ))}
          </select>
          <button className="btn-outline btn-sm" onClick={() => void load(hostId)}
            disabled={loading || !hostId}>
            {loading ? <Spinner /> : <RefreshCw size={13} />} 重新读取
          </button>
          <button className="btn-primary btn-sm" onClick={() => void refreshAll()}
            disabled={allBusy || !hostId}>
            {allBusy ? <Spinner /> : <RefreshCw size={13} />} 一键刷新全部四个客户端
          </button>
        </div>
      </div>
    </Card>
  )

  if (!hostId) {
    return (
      <div className="space-y-4">
        {headerCard}
        <Card>
          <EmptyState icon={<MonitorSmartphone size={18} />} title="请选择目标主机"
            hint="客户端探测只在明确选中的主机上执行；不会默认取主机列表第一台。" />
        </Card>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* 客户端真正要做的事：从服务端拉取已授权的客户端配置（一次性密钥） */}
      <Link to="/pull"
        className="flex items-center gap-3 rounded-xl border border-accent/30 bg-accent/10 px-4 py-3 transition-colors hover:bg-accent/15">
        <Download size={18} className="shrink-0 text-accent" />
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] font-semibold text-accent">拉取已授权的客户端配置</span>
          <span className="mt-0.5 block text-[10.5px] leading-relaxed text-muted">
            用服务端生成的一次性密钥，一次拉走四个内核的客户端配置（拉一次即作废）。
            这里只做读取与展示，不代替原项目的导入流程。
          </span>
        </span>
        <ArrowRight size={14} className="shrink-0 text-accent" />
      </Link>
      {headerCard}

      {/* 汇总 */}
      <Card>
        <CardHeader
          title="客户端状态汇总"
          subtitle="每个客户端由独立 Adapter 探测；刷新按钮只刷新自己，未知状态不冒充正常"
          right={(
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge tone="ok" dot>正常 {summary.ok}</Badge>
              <Badge tone="bad" dot>失败 {summary.failed}</Badge>
              <Badge tone="neutral" dot>未安装 {summary.not_installed}</Badge>
              {summary.unsupported > 0 && <Badge tone="neutral">不支持 {summary.unsupported}</Badge>}
              {summary.unverified > 0 && <Badge tone="warn">待验证 {summary.unverified}</Badge>}
            </div>
          )}
        />
        <div className="px-4 py-3">
          <Progress value={pct} tone={summary.failed > 0 ? 'bad' : (summary.ok === summary.total && summary.total > 0 ? 'ok' : 'accent')} />
          <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10.5px] text-muted">
            <span>{summary.total} 个客户端中 {summary.ok} 个正常</span>
            <span className="truncate">
              目标主机：{host ? `${host.name}（${transportLabel}）` : '—'}
              {data?.host?.transport?.detail ? ` · ${data.host.transport.detail}` : ''}
            </span>
            <span>
              {timeAgo(Math.max(0, ...Object.values(clients).map((c) => c.checked_at ?? 0)))} 更新
            </span>
          </div>
        </div>
      </Card>

      {err && (
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5">
            <div className="min-w-0 break-all font-mono text-[11.5px] text-red-400">{err}</div>
            <button className="btn-outline btn-sm" onClick={() => void load(hostId)}>重试</button>
          </div>
        </Card>
      )}

      {hosts.length === 0 && !loading ? (
        <Card>
          <EmptyState icon={<Server size={18} />} title="还没有主机"
            hint="先添加主机并安装 Agent，客户端的真实状态才会被采集。" />
        </Card>
      ) : loading && ids.length === 0 ? (
        <Card>
          <div className="flex items-center justify-center gap-2 px-4 py-12 text-[12px] text-muted">
            <Spinner /> 正在并发探测四个客户端…
          </div>
        </Card>
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {ids.map((cid) => {
            const s = clients[cid]
            const name = CLIENT_NAME[cid] ?? cid
            const lan = s.lan ?? { supported: false }
            const fail = cardErr[cid]
            return (
              <Card key={cid} className={clsx('card-hover', open[cid] && 'md:col-span-2')}>
                {/* 卡片头部：点击展开详情 */}
                <div className="cursor-pointer p-4" onClick={() => toggle(cid)}
                  role="button" tabIndex={0}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') toggle(cid) }}>
                  <div className="flex items-start gap-3">
                    <ProjectMark projectId={cid} name={name} size="lg" />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="text-sm font-semibold">{name}</span>
                        <ClientStatusBadge status={s.status} />
                        <Badge tone={lan.supported ? 'info' : 'neutral'}>
                          {lan.supported ? 'LAN 有' : 'LAN 无'}
                        </Badge>
                        <button className="btn-outline btn-sm ml-auto" title={`只刷新 ${name}`}
                          onClick={(e) => { e.stopPropagation(); void refreshOne(cid) }}
                          disabled={!!busy[cid]}>
                          {busy[cid] ? <Spinner /> : <RefreshCw size={12} />} 刷新
                        </button>
                        {open[cid]
                          ? <ChevronDown size={14} className="text-muted" />
                          : <ChevronRight size={14} className="text-muted" />}
                      </div>

                      <div className="mt-2.5 grid grid-cols-2 gap-x-4 gap-y-2">
                        <Cell label="项目版本" mono>{s.project_version || '—'}</Cell>
                        <Cell label="内核版本" mono title={s.engine_version ?? ''}>
                          {s.engine_version || '—'}
                        </Cell>
                        <Cell label="运行状态"><ServiceStatus status={s.service_status} /></Cell>
                        <Cell label="节点 / 订阅">
                          {s.node_count ?? 0} 节点 · {s.subscription_count ?? 0} 订阅
                        </Cell>
                        <Cell label="配置路径" mono title={s.config_path ?? ''}>
                          {s.config_path || '—'}
                        </Cell>
                        <Cell label="最近检查">
                          {s.checked_at ? `${timeAgo(s.checked_at)} · ${s.duration_ms ?? 0}ms` : '—'}
                        </Cell>
                      </div>

                      {s.status === 'failed' && (s.error || s.last_error) && (
                        <RedError text={s.error || s.last_error || ''} />
                      )}
                      {fail && <RedError text={`刷新失败：${fail}`} />}
                    </div>
                  </div>
                </div>

                {/* 详情：本地 state 展开，不新增路由 */}
                {open[cid] && (
                  <div className="space-y-5 border-t border-line/70 px-4 py-4">
                    <Section icon={<Activity size={13} />} title="运行状态">
                      <div className="grid gap-x-8 gap-y-1.5 sm:grid-cols-2">
                        <KV k="服务名" v={s.service_name || '—'} mono />
                        <KV k="服务状态" v={<ServiceStatus status={s.service_status} />} />
                        <KV k="项目版本" v={s.project_version || '—'} mono />
                        <KV k="内核版本" v={s.engine_version || '—'} mono />
                        <KV k="安装目录" v={s.install_dir || '—'} mono />
                        <KV k="配置路径" v={s.config_path || '—'} mono />
                        <KV k="最近检查" v={`${fmtTime(s.checked_at)} · ${timeAgo(s.checked_at)}`} />
                        <KV k="探测耗时" v={`${s.duration_ms ?? 0} ms`} />
                      </div>
                      {s.last_error && <RedError text={s.last_error} />}
                    </Section>

                    <Section icon={<Layers size={13} />}
                      title={`节点列表（${(s.nodes ?? []).length || s.node_count || 0}）`}
                      right={(
                        <button className="btn-ghost btn-sm"
                          onClick={() => setNodesOpen((o) => ({ ...o, [cid]: !o[cid] }))}>
                          {nodesOpen[cid] ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                          {nodesOpen[cid] ? '收起' : '展开'}
                        </button>
                      )}>
                      {nodesOpen[cid] && (
                        (s.nodes ?? []).length ? (
                          <div className="scroll-thin max-h-72 overflow-y-auto rounded-lg border border-line">
                            <table className="w-full">
                              <thead className="sticky top-0 bg-elevated/90 backdrop-blur">
                                <tr>
                                  <th className="th">#</th>
                                  <th className="th">名称</th>
                                  <th className="th">来源</th>
                                  <th className="th">状态</th>
                                </tr>
                              </thead>
                              <tbody>
                                {(s.nodes ?? []).slice(0, 50).map((n, i) => (
                                  <tr className="row" key={`${cid}-${i}-${n.name ?? ''}`}>
                                    <td className="td text-[10.5px] text-muted">{i + 1}</td>
                                    <td className="td text-[12px]">{n.name || '—'}</td>
                                    <td className="td">
                                      <span className="block max-w-[22rem] truncate font-mono text-[10px] text-muted"
                                        title={n.source ?? ''}>{n.source || '—'}</span>
                                    </td>
                                    <td className="td text-[10.5px] text-muted">{n.status || '—'}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        ) : (
                          <div className="text-[11px] text-muted">没有读到节点（配置文件缺失或解析为空）。</div>
                        )
                      )}
                      {nodesOpen[cid] && (s.nodes ?? []).length > 50 && (
                        <div className="mt-1 text-[10.5px] text-muted">
                          仅展示前 50 个，共 {(s.nodes ?? []).length} 个。
                        </div>
                      )}
                    </Section>

                    <Section icon={<Link2 size={13} />}
                      title={`订阅（${s.subscription_count ?? 0}）`}>
                      <div className="grid gap-x-8 gap-y-1.5 sm:grid-cols-2">
                        <KV k="订阅数" v={s.subscription_count ?? 0} />
                        <KV k="最近刷新" v={s.subscription_refreshed_at
                          ? `${fmtTime(s.subscription_refreshed_at)} · ${timeAgo(s.subscription_refreshed_at)}`
                          : '—'} />
                        <KV k="刷新结果" v={s.subscription_result || '—'} />
                      </div>
                      {(s.subscriptions ?? []).length ? (
                        <div className="mt-2 divide-y divide-line/60 rounded-lg border border-line">
                          {(s.subscriptions ?? []).slice(0, 50).map((sub, i) => (
                            <div className="flex items-center justify-between gap-3 px-3 py-1.5"
                              key={`${cid}-sub-${i}-${sub.name ?? ''}`}>
                              <span className="min-w-0 truncate text-[11.5px]">{sub.name || '未命名'}</span>
                              <span className="min-w-0 break-all text-right font-mono text-[10px] text-muted">
                                {sub.url_masked || '—（无脱敏 URL）'}
                              </span>
                            </div>
                          ))}
                        </div>
                      ) : (
                        <div className="mt-1 text-[11px] text-muted">没有读到订阅。</div>
                      )}
                    </Section>

                    <Section icon={<Network size={13} />}
                      title={`本地入站（${(s.inbounds ?? []).length}）`}>
                      {(s.inbounds ?? []).length ? (
                        <div className="table-wrap rounded-lg border border-line">
                          <table className="w-full min-w-[520px]">
                            <thead className="bg-elevated/40">
                              <tr>
                                <th className="th">监听</th>
                                <th className="th">端口</th>
                                <th className="th">协议</th>
                                <th className="th">进程</th>
                              </tr>
                            </thead>
                            <tbody>
                              {(s.inbounds ?? []).map((ib, i) => (
                                <tr className="row" key={`${cid}-ib-${i}`}>
                                  <td className="td font-mono text-[11px]">{ib.bind || '—'}</td>
                                  <td className="td font-mono text-[11px]">{ib.port ?? '—'}</td>
                                  <td className="td text-[11px]">{ib.proto || '—'}</td>
                                  <td className="td font-mono text-[10.5px] text-muted">{ib.process || '—'}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      ) : (
                        <div className="text-[11px] text-muted">没有读到本地入站（SOCKS / HTTP）。</div>
                      )}
                    </Section>

                    {/* 局域网分发：复用 LAN 卡片组件 */}
                    <LanCard clientId={cid} lan={lan} busy={!!busy[cid]}
                      onRefresh={() => void refreshOne(cid)} />

                    <Section icon={<Terminal size={13} />} title="日志入口">
                      {s.log_hint ? (
                        <div className="flex flex-wrap items-start gap-2 rounded-lg border border-line bg-[#08090d] px-3 py-2">
                          <code className="min-w-0 flex-1 break-all font-mono text-[11px] leading-relaxed text-emerald-300">
                            {s.log_hint}
                          </code>
                          <CopyButton text={s.log_hint} label="复制命令" />
                        </div>
                      ) : (
                        <div className="text-[11px] text-muted">没有可用的日志命令。</div>
                      )}
                      <div className="mt-1.5 text-[10px] text-muted">
                        仅展示命令文本，页面不会执行任何 shell 命令。
                      </div>
                    </Section>
                  </div>
                )}
              </Card>
            )
          })}
        </div>
      )}
    </div>
  )
}
