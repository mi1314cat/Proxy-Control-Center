import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { Activity, Cpu, HardDrive, MemoryStick, RefreshCw, Server, Wifi } from 'lucide-react'
import { api, fmtBytes, fmtDuration, fmtTime, timeAgo, type Host } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, KV, ProjectMark, Spinner, StatusPill, useToast,
} from '../components/ui'
import { TaskDrawer } from '../components/ActionRunner'

export default function ServerInfo() {
  const { hosts } = useStore()
  const { push } = useToast()
  const [hostId, setHostId] = useState(hosts[0]?.id ?? '')
  const [metrics, setMetrics] = useState<{ points: any[] } | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const host = hosts.find((h) => h.id === hostId)

  useEffect(() => { if (!hostId && hosts[0]) setHostId(hosts[0].id) }, [hosts, hostId])

  useEffect(() => {
    if (!hostId) return
    void api.get<{ points: any[] }>(`/api/hosts/${hostId}/metrics?hours=24`)
      .then(setMetrics).catch(() => setMetrics({ points: [] }))
  }, [hostId])

  const diag = async () => {
    setBusy(true)
    try {
      const r = await api.post<{ task_id?: string }>('/api/actions', {
        host_id: hostId, project_id: 'share-service', action_id: 'service.status',
        title: '分享服务状态检查',
      })
      if (r.task_id) setTaskId(r.task_id)
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  if (hosts.length === 0) {
    return <Card><EmptyState icon={<Server size={18} />} title="没有主机"
      hint="添加主机并安装 Agent 后即可查看服务器信息。"
      action={<Link className="btn-primary btn-sm" to="/hosts">去添加</Link>} /></Card>
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <select className="input w-auto min-w-[12rem]" value={hostId} onChange={(e) => setHostId(e.target.value)}>
          {hosts.map((h) => (
            <option key={h.id} value={h.id}>{h.name}{h.online ? '' : ' (离线)'}</option>
          ))}
        </select>
        {host && (host.online ? <Badge tone="ok" dot>在线</Badge> : <Badge tone="bad" dot>离线</Badge>)}
        <button className="btn-outline btn-sm" onClick={() => void diag()} disabled={busy || !host?.online}>
          {busy ? <Spinner /> : <Activity size={13} />} 运行诊断
        </button>
        <Link className="btn-ghost btn-sm" to={`/hosts/${hostId}`}>主机详情</Link>
      </div>

      {!host?.online && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/8 px-3 py-2 text-[11.5px] text-amber-300">
          Agent 离线 — 下面显示最后一次上报的数据。
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="系统" icon={<Server size={13} />} />
          <div className="space-y-0.5 p-4">
            <KV k="主机名" v={host?.name ?? '—'} />
            <KV k="操作系统" v={host?.os ?? '—'} />
            <KV k="架构" v={host?.arch ?? '—'} />
            <KV k="IPv4" v={host?.ipv4 ?? '—'} mono />
            <KV k="IPv6" v={host?.ipv6 ?? '—'} mono />
            <KV k="地址" v={host?.address ?? '—'} mono />
            <KV k="运行时长" v={fmtDuration(host?.metrics?.uptime)} />
            <KV k="最近采样" v={host?.metrics?.ts ? timeAgo(host.metrics.ts) : '—'} />
          </div>
        </Card>

        <Card>
          <CardHeader title="资源" icon={<Cpu size={13} />} />
          <div className="space-y-3 p-4">
            <Gauge label="CPU" value={host?.metrics?.cpu ?? null} />
            <Gauge label="内存" value={host?.metrics?.mem ?? null} />
            <Gauge label="磁盘" value={host?.metrics?.disk ?? null} />
            <div className="grid grid-cols-2 gap-3 pt-1">
              <KV k="出站累计" v={fmtBytes(host?.metrics?.net_tx)} />
              <KV k="入站累计" v={fmtBytes(host?.metrics?.net_rx)} />
            </div>
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="服务单元" subtitle="来自各项目的实际 systemd 单元" />
        {!host?.cores?.length ? <EmptyState title="暂无服务" /> : (
          <div className="table-wrap">
            <table className="w-full min-w-[560px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th">项目</th>
                  <th className="th">角色</th>
                  <th className="th">单元</th>
                  <th className="th">状态</th>
                  <th className="th">版本</th>
                  <th className="th">节点</th>
                </tr>
              </thead>
              <tbody>
                {host.cores.map((c) => (
                  <tr key={c.project_id + c.role} className="row">
                    <td className="td">
                      <div className="flex items-center gap-1.5">
                        <ProjectMark projectId={c.project_id} size="sm" />
                        <span className="text-[12px]">{c.project_id}</span>
                      </div>
                    </td>
                    <td className="td text-[11.5px]">{c.role === 'server' ? '服务端' : '客户端'}</td>
                    <td className="td font-mono text-[11px] text-muted">{c.service_name ?? '—'}</td>
                    <td className="td"><StatusPill state={c.service_status} /></td>
                    <td className="td font-mono text-[11px]">{c.engine_version ?? '—'}</td>
                    <td className="td text-[11.5px]">{c.node_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card>
        <CardHeader title="24 小时资源趋势" />
        <div className="p-4">
          {!metrics || metrics.points.length === 0 ? (
            <EmptyState title="还没有采样数据" />
          ) : (
            <div className="space-y-4">
              <Trend points={metrics.points} field="cpu" label="CPU %" />
              <Trend points={metrics.points} field="mem" label="内存 %" />
              <Trend points={metrics.points} field="disk" label="磁盘 %" />
              <div className="flex justify-between text-[10px] text-muted">
                <span>{fmtTime(metrics.points[0]?.ts)}</span>
                <span>{fmtTime(metrics.points[metrics.points.length - 1]?.ts)}</span>
              </div>
            </div>
          )}
        </div>
      </Card>

      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </div>
  )
}

function Gauge({ label, value }: { label: string; value: number | null }) {
  const v = value ?? 0
  const tone = v >= 90 ? 'bg-red-500' : v >= 75 ? 'bg-amber-500' : 'bg-emerald-500'
  const Icon = label === 'CPU' ? Cpu : label === '内存' ? MemoryStick : HardDrive
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-[11.5px]">
        <span className="flex items-center gap-1.5 text-muted"><Icon size={12} /> {label}</span>
        <span className="font-mono tabular-nums">{value == null ? '—' : `${v.toFixed(1)}%`}</span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-line">
        <div className={clsx('h-full rounded-full transition-all', tone)} style={{ width: `${Math.min(100, v)}%` }} />
      </div>
    </div>
  )
}

function Trend({ points, field, label }: { points: any[]; field: string; label: string }) {
  const vals = points.map((p) => Number(p[field] ?? 0))
  const max = Math.max(100, ...vals)
  const w = 700, h = 60
  const step = vals.length > 1 ? w / (vals.length - 1) : w
  const path = vals.map((v, i) => `${i === 0 ? 'M' : 'L'}${(i * step).toFixed(1)},${(h - (v / max) * h).toFixed(1)}`).join(' ')
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-[11px] text-muted">
        <span>{label}</span>
        <span className="font-mono">{vals[vals.length - 1]?.toFixed(1) ?? '—'}%</span>
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} className="h-14 w-full" preserveAspectRatio="none">
        <path d={`${path} L${w},${h} L0,${h} Z`} fill="rgb(var(--accent) / .1)" stroke="none" />
        <path d={path} fill="none" stroke="rgb(var(--accent))" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
      </svg>
    </div>
  )
}
