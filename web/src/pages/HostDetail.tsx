import React, { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, CheckCircle2, KeyRound, RefreshCw, Server, Terminal, Trash2, Wifi, WifiOff,
} from 'lucide-react'
import { api, fmtBytes, fmtDuration, fmtTime, timeAgo, type Host, type TaskRow } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, CopyButton, EmptyState, Field, HostLinkBadge, KV, Modal,
  Progress, ProjectMark, Spinner, StatusPill, Toggle, useToast,
} from '../components/ui'
import { TaskDrawer } from '../components/ActionRunner'

interface HostDetailData extends Host {
  tasks: TaskRow[]
}

export default function HostDetail() {
  const { id = '' } = useParams()
  const { refreshHosts } = useStore()
  const { push } = useToast()
  const [data, setData] = useState<HostDetailData | null>(null)
  const [tab, setTab] = useState<'overview' | 'tasks' | 'access' | 'metrics'>('overview')
  const [taskId, setTaskId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [metrics, setMetrics] = useState<{ points: MetricsPoint[] } | null>(null)

  const load = async () => {
    try { setData(await api.get<HostDetailData>(`/api/hosts/${id}`)) }
    catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }
  useEffect(() => { void load(); const t = setInterval(() => void load(), 12000); return () => clearInterval(t) }, [id])

  useEffect(() => {
    if (tab !== 'metrics') return
    void api.get<{ points: MetricsPoint[] }>(`/api/hosts/${id}/metrics?hours=6`)
      .then(setMetrics).catch(() => setMetrics({ points: [] }))
  }, [tab, id])

  if (!data) return <div className="flex items-center gap-2 text-sm text-muted"><Spinner /> 加载中…</div>

  const check = async () => {
    const r = await api.post<{ ok: boolean; online: boolean; task_id?: string; message?: string }>(
      `/api/hosts/${id}/check`)
    if (r.task_id) { setTaskId(r.task_id); push('ok', '已下发连通性检查') }
    else push('err', r.message ?? '执行器不可达')
  }
  const toggleEnabled = async () => {
    try {
      await api.patch(`/api/hosts/${id}`, { enabled: !data.enabled })
      push('ok', data.enabled ? '主机已禁用' : '主机已启用')
      await load(); await refreshHosts()
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }
  const remove = async () => {
    if (!window.confirm(`删除主机记录 ${data.name}？这只是移除控制中心的记录，不会卸载主机上的任何东西。`)) return
    try {
      await api.del(`/api/hosts/${id}`)
      push('ok', '主机记录已删除')
      await refreshHosts()
      window.location.hash = ''
      history.pushState({}, '', '/hosts')
      window.dispatchEvent(new PopStateEvent('popstate'))
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }
  const m = data.metrics

  return (
    <div className="space-y-4">
      {/* header */}
      <Card>
        <div className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center">
          <div className="flex min-w-0 flex-1 items-center gap-3">
            <div className={clsx('flex h-10 w-10 items-center justify-center rounded-lg',
              data.online ? 'bg-emerald-500/12 text-emerald-500' : 'bg-red-500/12 text-red-500')}>
              <Server size={18} />
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="truncate text-base font-semibold">{data.name}</h1>
                <HostLinkBadge online={data.online} lastScanAt={data.last_scan_at}
                  transport={data.transport} reason={data.online_reason} />
                {data.kind === 'local' && <Badge tone="accent">本机</Badge>}
                {!data.enabled && <Badge tone="warn">已禁用</Badge>}
              </div>
              <div className="truncate text-[11.5px] text-muted">
                {data.os ?? '未知'} · {data.arch ?? '?'} · {data.ipv4 ?? '—'}
                {data.ipv6 ? ` · ${data.ipv6}` : ''}
              </div>
            </div>
          </div>
          <div className="flex flex-wrap gap-1.5">
            <button className="btn-outline btn-sm" onClick={() => void check()}><Activity size={12} /> 检查连接</button>
            <button className="btn-outline btn-sm" onClick={() => setTab('access')}>
              {data.transport === 'ssh' ? <Terminal size={12} /> : <Server size={12} />} 接入方式
            </button>
            <button className="btn-ghost btn-sm" onClick={() => void toggleEnabled()}>
              {data.enabled ? '禁用' : '启用'}
            </button>
            {data.kind !== 'local' && (
              <button className="btn-ghost btn-sm text-red-400" onClick={() => void remove()}>
                <Trash2 size={12} /> 删除
              </button>
            )}
          </div>
        </div>

        {!data.online && (
          <div className="border-t border-amber-500/25 bg-amber-500/8 px-4 py-2.5 text-[11.5px] leading-relaxed text-amber-300">
            执行器不可达 — 下表显示的是最后一次采集到的状态，不代表当前实时情况。
            {data.last_scan_at && ` 最近一次采集：${timeAgo(data.last_scan_at)}。`}
            {data.transport === 'ssh' && ' 请确认 SSH 免密登录可用（ssh -o BatchMode=yes … true 返回 0）。'}
          </div>
        )}

        <div className="grid grid-cols-2 gap-x-6 gap-y-1 border-t border-line/70 px-4 py-3 sm:grid-cols-4">
          <KV k="CPU" v={m?.cpu != null ? `${m.cpu.toFixed(1)}%` : '—'} />
          <KV k="内存" v={m?.mem != null ? `${m.mem.toFixed(1)}%` : '—'} />
          <KV k="磁盘" v={m?.disk != null ? `${m.disk.toFixed(1)}%` : '—'} />
          <KV k="运行时长" v={fmtDuration(m?.uptime)} />
          <KV k="出站流量" v={fmtBytes(m?.net_tx)} />
          <KV k="入站流量" v={fmtBytes(m?.net_rx)} />
          <KV k="负载 1m" v={m?.load1?.toFixed(2) ?? '—'} />
          <KV k="最近采样" v={m?.ts ? timeAgo(m.ts) : '—'} />
        </div>
      </Card>

      {/* tabs */}
      <div className="flex gap-1 border-b border-line">
        {([['overview', '内核'], ['tasks', '任务'], ['access', '接入方式'], ['metrics', '资源趋势']] as const).map(([k, label]) => (
          <button key={k} onClick={() => setTab(k)}
            className={clsx('-mb-px border-b-2 px-3 py-2 text-[13px] font-medium transition-colors',
              tab === k ? 'border-accent text-accent' : 'border-transparent text-muted hover:text-ink')}>
            {label}
          </button>
        ))}
      </div>

      {tab === 'overview' && (
        <Card>
          <CardHeader title="内核实例" subtitle="服务端与客户端是独立对象，分别检测" />
          {data.cores.length === 0 ? (
            <EmptyState title="尚未检测到任何内核" hint="点右上角「重新扫描」后会出现。也可以到「内核管理」发起安装。" />
          ) : (
            <div className="divide-y divide-line/70">
              {data.cores.map((c) => (
                <div key={c.project_id + c.role} className="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center">
                  <div className="flex min-w-0 flex-1 items-center gap-2.5">
                    <ProjectMark projectId={c.project_id} size="md" />
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <Link to={`/cores/${c.project_id}?host=${data.id}&role=${c.role}`}
                          className="text-[13px] font-medium hover:text-accent">{c.project_id}</Link>
                        <Badge tone={c.role === 'server' ? 'accent' : 'info'}>
                          {c.role === 'server' ? '服务端' : '客户端'}
                        </Badge>
                        {!c.installed && <Badge tone="neutral">未安装</Badge>}
                      </div>
                      <div className="truncate font-mono text-[10.5px] text-muted">
                        {c.service_name ?? '—'} · {c.engine_version ?? '版本未知'}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-4 text-[11px] text-muted">
                    <span>节点 <b className="text-ink">{c.node_count}</b></span>
                    {c.config_valid === false && <Badge tone="bad">校验失败</Badge>}
                    {c.config_valid === true && <Badge tone="ok">校验通过</Badge>}
                    <StatusPill state={c.installed ? c.service_status : null} />
                  </div>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}

      {tab === 'tasks' && (
        <Card>
          <CardHeader title="最近任务" />
          {data.tasks.length === 0 ? <EmptyState title="没有任务" /> : (
            <div className="divide-y divide-line/60">
              {data.tasks.map((t) => (
                <button key={t.id} onClick={() => setTaskId(t.id)}
                  className="flex w-full items-center justify-between gap-3 px-4 py-2.5 text-left hover:bg-elevated/50">
                  <div className="min-w-0">
                    <div className="truncate text-[12.5px]">{t.title}</div>
                    <div className="font-mono text-[10.5px] text-muted">{t.action} · {fmtTime(t.created_at)}</div>
                  </div>
                  <div className="flex shrink-0 items-center gap-2">
                    <StatusPill state={t.state} />
                  </div>
                </button>
              ))}
            </div>
          )}
        </Card>
      )}

      {tab === 'access' && (
        <Card>
          <CardHeader title="接入方式"
            subtitle="被管机器上不装任何常驻组件：本机直接执行，远程用 SSH 执行器" />
          <div className="space-y-3 p-4">
            <div className="grid gap-x-6 gap-y-1 sm:grid-cols-2">
              <KV k="执行方式" v={data.transport === 'ssh'
                ? <Badge tone="accent">SSH 远程执行器</Badge>
                : <Badge tone="info">PCC 本机执行器</Badge>} />
              <KV k="目标" v={data.exec?.detail ?? '—'} mono />
              {data.transport === 'ssh' && <KV k="SSH 密钥" v={data.exec?.key || '—'} mono />}
              {data.transport === 'ssh' && <KV k="脚本根目录" v={data.scripts_base || '（默认）'} mono />}
              <KV k="最近一次采集" v={data.last_scan_at ? timeAgo(data.last_scan_at) : '尚未采集'} />
              <KV k="当前可达" v={data.online
                ? <Badge tone="ok">可执行</Badge> : <Badge tone="bad">不可达</Badge>} />
            </div>

            {data.transport === 'ssh' ? (
              <div className="rounded-lg border border-line/70 bg-elevated/40 p-3">
                <div className="label mb-2">排查 SSH</div>
                <div className="rounded-lg bg-[#08090d] p-3">
                  <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] text-emerald-300">{`ssh -o BatchMode=yes -i ${data.exec?.key && data.exec.key !== '—' ? '<私钥路径>' : '/root/.ssh/id_ed25519'} -p ${data.ssh_port ?? 22} ${data.ssh_user ?? 'root'}@${data.address} true`}</pre>
                </div>
                <p className="mt-2 text-[11px] leading-relaxed text-muted">
                  返回 0 表示免密登录可用。控制中心只用 Key 认证并且强制 BatchMode，
                  绝不会交互索取密码；执行的动作必须在 manifest 白名单内，程序也有白名单。
                </p>
              </div>
            ) : (
              <div className="rounded-lg border border-line/70 bg-elevated/40 p-3 text-[11.5px] leading-relaxed text-muted">
                这台就是控制中心所在的机器，动作直接在本地以 argv 方式执行（不经过 shell）。
                系统诊断、内核启停、配置校验、以及网页终端里的交互菜单都可用。
              </div>
            )}

            <div className="rounded-lg border border-line/70 bg-elevated/40 p-3">
              <div className="label mb-2">把另一台服务器纳入管理</div>
              <ol className="list-decimal space-y-1 pl-4 text-[11.5px] leading-relaxed text-muted">
                <li>在这台控制中心上生成并分发公钥：
                  <span className="mono"> ssh-copy-id -i ~/.ssh/id_ed25519.pub root@目标IP</span></li>
                <li>验证免密：<span className="mono">ssh -o BatchMode=yes root@目标IP true</span>（返回 0）</li>
                <li>「主机管理」→ 添加主机，执行方式选 ssh，填用户 / 端口 / 私钥路径</li>
                <li>点「重新扫描」读取该机四个内核的状态、节点与证书</li>
              </ol>
            </div>
          </div>
        </Card>
      )}

      {tab === 'metrics' && (
        <Card>
          <CardHeader title="资源趋势（最近 6 小时）" subtitle="Agent 每次上报采样一次" />
          <div className="p-4">
            {!metrics || metrics.points.length === 0 ? (
              <EmptyState title="还没有历史采样" hint="Agent 上报后开始积累数据。" />
            ) : (
              <div className="space-y-4">
                <Spark points={metrics.points} field="cpu" label="CPU %" max={100} />
                <Spark points={metrics.points} field="mem" label="内存 %" max={100} />
                <Spark points={metrics.points} field="disk" label="磁盘 %" max={100} />
              </div>
            )}
          </div>
        </Card>
      )}

      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </div>
  )
}

interface MetricsPoint {
  ts: number; cpu: number | null; mem: number | null; disk: number | null
  net_rx: number | null; net_tx: number | null
}

function Spark({ points, field, label, max }:
  { points: MetricsPoint[]; field: keyof MetricsPoint; label: string; max: number }) {
  const vals = points.map((p) => (p[field] as number | null) ?? 0)
  const w = 600, h = 48
  const step = vals.length > 1 ? w / (vals.length - 1) : w
  const path = vals.map((v, i) => `${i === 0 ? 'M' : 'L'}${(i * step).toFixed(1)},${(h - (v / max) * h).toFixed(1)}`).join(' ')
  const last = vals[vals.length - 1] ?? 0
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-[11px] text-muted">
        <span>{label}</span>
        <span className="font-mono">{last.toFixed(1)}%</span>
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} className="h-12 w-full" preserveAspectRatio="none">
        <path d={path} fill="none" stroke="rgb(var(--accent))" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
      </svg>
    </div>
  )
}
