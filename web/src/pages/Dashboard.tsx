import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, ArrowRight, CheckCircle2, Cpu, HardDrive, Server, Share2,
  Network, Activity, Wifi,
} from 'lucide-react'
import { api, fmtBytes, fmtDuration, timeAgo, type CoreState } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, EmptyState, Progress, ProjectMark, Spinner, StatusPill } from '../components/ui'

interface DashboardData {
  totals: {
    hosts: number; hosts_online: number; nodes: number; cores_installed: number
    cores_failed: number; tasks_running: number; projects: number
  }
  hosts: {
    id: string; name: string; kind: string; online: boolean; os: string | null
    arch: string | null; address: string | null; ipv4: string | null; ipv6: string | null
    metrics: { cpu: number | null; mem: number | null; disk: number | null; uptime: number | null } | null
    cores: CoreState[]; node_total: number
  }[]
  alerts: { level: string; kind: string; host: string; host_id: string; message: string; project_id?: string }[]
  shares: { total: number; active: number; disabled: number; hosts: number }
  running_tasks: { id: string; title: string; host_name?: string; state: string; progress: number; action: string }[]
  recent_tasks: { id: string; title: string; state: string; ended_at: number; project_id: string | null }[]
  server_time: number
}

export default function Dashboard() {
  const { projects } = useStore()
  const [data, setData] = useState<DashboardData | null>(null)
  const [err, setErr] = useState('')

  const load = async () => {
    try {
      setData(await api.get<DashboardData>('/api/dashboard'))
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    }
  }
  useEffect(() => {
    void load()
    const t = setInterval(() => void load(), 10000)
    return () => clearInterval(t)
  }, [])

  if (err && !data) return <div className="text-sm text-red-400">{err}</div>
  if (!data) return <div className="flex items-center gap-2 text-sm text-muted"><Spinner /> 加载中…</div>

  const critical = data.alerts.filter((a) => a.level === 'critical')
  const warnings = data.alerts.filter((a) => a.level !== 'critical')

  return (
    <div className="space-y-5">
      {/* stat cards */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 xl:grid-cols-6">
        <Stat icon={<Server size={14} />} label="主机" value={`${data.totals.hosts_online}/${data.totals.hosts}`}
          hint={data.totals.hosts_online === data.totals.hosts ? '全部在线' : '存在离线'}
          tone={data.totals.hosts_online === data.totals.hosts ? 'ok' : 'warn'} to="/hosts" />
        <Stat icon={<Cpu size={14} />} label="已安装内核" value={String(data.totals.cores_installed)}
          hint={`${data.totals.projects} 个项目清单`} to="/cores" />
        <Stat icon={<Network size={14} />} label="节点" value={String(data.totals.nodes)}
          hint="统一索引，配置归原项目" to="/nodes" />
        <Stat icon={<Share2 size={14} />} label="分享" value={String(data.shares.active)}
          hint={`${data.shares.total} 条记录 / ${data.shares.disabled} 已停用`} to="/sharing" />
        <Stat icon={<Activity size={14} />} label="运行中任务" value={String(data.totals.tasks_running)}
          hint={data.totals.tasks_running ? '实时日志可用' : '空闲'} to="/operations" />
        <Stat icon={<AlertTriangle size={14} />} label="异常" value={String(data.alerts.length)}
          hint={critical.length ? `${critical.length} 项严重` : '无严重项'}
          tone={critical.length ? 'bad' : warnings.length ? 'warn' : 'ok'} />
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        {/* hosts */}
        <div className="xl:col-span-2">
          <Card>
            <CardHeader title="服务器状态" subtitle="数据来自各主机 Agent 的最近一次上报"
              right={<Link className="btn-ghost btn-sm" to="/hosts">全部 <ArrowRight size={13} /></Link>} />
            {data.hosts.length === 0 ? (
              <EmptyState icon={<Server size={18} />} title="还没有主机"
                hint="在「主机管理」中添加主机并生成注册令牌，然后在目标机器上安装 Agent。"
                action={<Link className="btn-primary btn-sm" to="/hosts">添加主机</Link>} />
            ) : (
              <div className="divide-y divide-line/70">
                {data.hosts.map((h) => (
                  <div key={h.id} className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center">
                    <div className="flex min-w-0 flex-1 items-center gap-3">
                      <span className={clsx('h-2 w-2 shrink-0 rounded-full',
                        h.online ? 'bg-emerald-500' : 'bg-red-500')} />
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <Link to={`/hosts/${h.id}`} className="truncate text-sm font-medium hover:text-accent">
                            {h.name}
                          </Link>
                          {h.kind === 'local' && <Badge tone="accent">本机</Badge>}
                          {!h.online && <Badge tone="bad">离线</Badge>}
                        </div>
                        <div className="truncate text-[11px] text-muted">
                          {h.os ?? '未知系统'} · {h.arch ?? '?'} · {h.ipv4 ?? h.address ?? '—'}
                        </div>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {h.cores.filter((c) => c.installed).map((c) => (
                        <span key={c.project_id + c.role} className="flex items-center gap-1"
                          title={`${c.project_id} ${c.role} · ${c.service_status ?? '?'}`}>
                          <ProjectMark projectId={c.project_id} size="sm" />
                          <span className={clsx('h-1.5 w-1.5 rounded-full',
                            c.service_status === 'active' ? 'bg-emerald-500'
                              : c.service_status === 'failed' ? 'bg-red-500' : 'bg-amber-500')} />
                        </span>
                      ))}
                      {h.cores.filter((c) => c.installed).length === 0 && (
                        <span className="text-[11px] text-muted">未安装内核</span>
                      )}
                    </div>
                    <div className="grid w-full shrink-0 grid-cols-3 gap-2 sm:w-64">
                      <MiniBar label="CPU" value={h.metrics?.cpu ?? null} icon={<Cpu size={10} />} />
                      <MiniBar label="内存" value={h.metrics?.mem ?? null} />
                      <MiniBar label="磁盘" value={h.metrics?.disk ?? null} icon={<HardDrive size={10} />} />
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>

        {/* alerts + tasks */}
        <div className="space-y-4">
          <Card>
            <CardHeader title="系统异常" subtitle={`${data.alerts.length} 条`} />
            <div className="max-h-72 overflow-y-auto scroll-thin">
              {data.alerts.length === 0 ? (
                <div className="flex items-center gap-2 px-4 py-6 text-xs text-muted">
                  <CheckCircle2 size={14} className="text-emerald-500" /> 未发现异常
                </div>
              ) : (
                <div className="divide-y divide-line/60">
                  {data.alerts.slice(0, 24).map((a, i) => (
                    <div key={i} className="flex items-start gap-2 px-4 py-2.5">
                      <AlertTriangle size={13}
                        className={clsx('mt-0.5 shrink-0',
                          a.level === 'critical' ? 'text-red-500' : 'text-amber-500')} />
                      <div className="min-w-0">
                        <div className="text-[12px] leading-snug">{a.message}</div>
                        <Link to={`/hosts/${a.host_id}`} className="text-[10.5px] text-muted hover:text-accent">
                          {a.host} →
                        </Link>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </Card>

          <Card>
            <CardHeader title="任务" right={
              <Link className="btn-ghost btn-sm" to="/operations">历史 <ArrowRight size={13} /></Link>} />
            <div className="divide-y divide-line/60">
              {data.running_tasks.map((t) => (
                <div key={t.id} className="px-4 py-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-[12px] font-medium">{t.title}</span>
                    <StatusPill state={t.state} />
                  </div>
                  <div className="mt-1.5"><Progress value={t.progress} /></div>
                  <div className="mt-1 text-[10.5px] text-muted">{t.host_name ?? '—'} · {t.action}</div>
                </div>
              ))}
              {data.running_tasks.length === 0 && data.recent_tasks.length === 0 && (
                <div className="px-4 py-6 text-xs text-muted">还没有任务</div>
              )}
              {data.running_tasks.length === 0 && data.recent_tasks.slice(0, 5).map((t) => (
                <div key={t.id} className="flex items-center justify-between gap-2 px-4 py-2">
                  <span className="truncate text-[12px] text-muted">{t.title}</span>
                  <div className="flex shrink-0 items-center gap-2">
                    <span className="text-[10.5px] text-muted">{timeAgo(t.ended_at)}</span>
                    <StatusPill state={t.state} />
                  </div>
                </div>
              ))}
            </div>
          </Card>
        </div>
      </div>

      {/* project matrix */}
      <Card>
        <CardHeader title="内核状态矩阵" subtitle="一个内核在一个主机上可能有服务端与客户端两个角色"
          right={<Link className="btn-ghost btn-sm" to="/cores">管理 <ArrowRight size={13} /></Link>} />
        <div className="overflow-x-auto scroll-thin">
          <table className="w-full min-w-[720px]">
            <thead className="bg-elevated/40">
              <tr>
                <th className="th">项目</th>
                {data.hosts.map((h) => <th key={h.id} className="th text-center">{h.name}</th>)}
              </tr>
            </thead>
            <tbody>
              {projects.map((p) => (
                <tr key={p.id} className="row">
                  <td className="td">
                    <div className="flex items-center gap-2">
                      <ProjectMark projectId={p.id} name={p.name} size="sm" />
                      <span className="text-[12.5px] font-medium">{p.name}</span>
                    </div>
                  </td>
                  {data.hosts.map((h) => {
                    const cs = h.cores.filter((c) => c.project_id === p.id)
                    return (
                      <td key={h.id} className="td text-center">
                        <div className="flex flex-col items-center gap-1">
                          {cs.length === 0 && <span className="text-[11px] text-muted">—</span>}
                          {cs.map((c) => (
                            <Link key={c.role} to={`/cores/${p.id}?host=${h.id}&role=${c.role}`}
                              className={clsx('flex items-center gap-1 rounded px-1.5 py-0.5 text-[10.5px]',
                                c.installed ? 'hover:bg-elevated' : 'opacity-40')}>
                              <span className={clsx('h-1.5 w-1.5 rounded-full',
                                !c.installed ? 'bg-slate-500'
                                  : c.service_status === 'active' ? 'bg-emerald-500'
                                    : c.service_status === 'failed' ? 'bg-red-500' : 'bg-amber-500')} />
                              {c.role === 'server' ? '服务端' : '客户端'}
                              {c.installed && <span className="text-muted">{c.node_count}</span>}
                            </Link>
                          ))}
                        </div>
                      </td>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  )
}

function Stat({ icon, label, value, hint, tone, to }:
  { icon: React.ReactNode; label: string; value: string; hint?: string
    tone?: 'ok' | 'warn' | 'bad'; to?: string }) {
  const inner = (
    <div className="card card-hover px-3.5 py-3">
      <div className="flex items-center gap-1.5 text-[11px] text-muted">{icon}{label}</div>
      <div className={clsx('mt-1 text-xl font-semibold tabular-nums',
        tone === 'bad' ? 'text-red-400' : tone === 'warn' ? 'text-amber-400' : '')}>{value}</div>
      {hint && <div className="mt-0.5 truncate text-[10.5px] text-muted">{hint}</div>}
    </div>
  )
  return to ? <Link to={to}>{inner}</Link> : inner
}

function MiniBar({ label, value, icon }: { label: string; value: number | null; icon?: React.ReactNode }) {
  const v = value ?? 0
  const tone = v >= 90 ? 'bg-red-500' : v >= 75 ? 'bg-amber-500' : 'bg-emerald-500'
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-[10px] text-muted">
        <span className="flex items-center gap-1">{icon}{label}</span>
        <span className="tabular-nums">{value == null ? '—' : `${v.toFixed(0)}%`}</span>
      </div>
      <div className="h-1 overflow-hidden rounded-full bg-line">
        <div className={clsx('h-full rounded-full', tone)} style={{ width: `${Math.min(100, v)}%` }} />
      </div>
    </div>
  )
}
