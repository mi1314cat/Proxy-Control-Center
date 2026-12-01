import React, { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, CheckCircle2, KeyRound, RefreshCw, RotateCcw, Server, Trash2, Wifi, WifiOff,
} from 'lucide-react'
import { api, fmtBytes, fmtDuration, fmtTime, timeAgo, type Host, type TaskRow } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, CopyButton, EmptyState, Field, KV, Modal, Progress,
  ProjectMark, Spinner, StatusPill, Toggle, useToast,
} from '../components/ui'
import { TaskDrawer } from '../components/ActionRunner'

interface HostDetailData extends Host {
  tasks: TaskRow[]
  enroll_tokens: { id: string; created_at: number; expires_at: number | null
    used_at: number | null; revoked_at: number | null; label: string | null }[]
}

export default function HostDetail() {
  const { id = '' } = useParams()
  const { refreshHosts } = useStore()
  const { push } = useToast()
  const [data, setData] = useState<HostDetailData | null>(null)
  const [tab, setTab] = useState<'overview' | 'tasks' | 'agents' | 'metrics'>('overview')
  const [taskId, setTaskId] = useState<string | null>(null)
  const [enroll, setEnroll] = useState<{ token: string; manual_command: string; expires_in: number } | null>(null)
  const [rotated, setRotated] = useState<{ secret: string; agent_id: string } | null>(null)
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
    else push('err', r.message ?? 'Agent 离线')
  }
  const token = async () => {
    const r = await api.post<{ token: string; manual_command: string; expires_in: number }>(
      `/api/hosts/${id}/enroll-token`)
    setEnroll(r)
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
  const rotate = async () => {
    if (!data.agent) return
    if (!window.confirm('轮换 Agent 密钥？旧密钥立即失效，需要把新密钥写入主机后端重启 Agent。')) return
    try {
      const r = await api.post<{ secret: string; agent_id: string }>(
        `/api/hosts/${id}/agents/${data.agent.id}/rotate`)
      setRotated(r); await load()
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }
  const revoke = async () => {
    if (!data.agent) return
    if (!window.confirm('撤销该 Agent？撤销后主机将无法上报，必须重新注册。')) return
    try {
      await api.post(`/api/hosts/${id}/agents/${data.agent.id}/revoke`)
      push('ok', 'Agent 已撤销'); await load()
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
                {data.online ? <Badge tone="ok" dot>在线</Badge> : <Badge tone="bad" dot>离线</Badge>}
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
            <button className="btn-outline btn-sm" onClick={() => void token()}><KeyRound size={12} /> 令牌</button>
            <button className="btn-ghost btn-sm" onClick={() => void rotate()} disabled={!data.agent}>
              <RotateCcw size={12} /> 轮换密钥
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
            Agent 离线 — 下表显示的是最后一次上报的状态，不代表当前实时情况。
            {data.agent?.last_seen && ` 最近通信：${timeAgo(data.agent.last_seen)}。`}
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
        {([['overview', '内核'], ['tasks', '任务'], ['agents', 'Agent'], ['metrics', '资源趋势']] as const).map(([k, label]) => (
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
            <EmptyState title="尚未检测到任何内核" hint="Agent 上报后会自动出现。也可以到「内核管理」发起安装。" />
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

      {tab === 'agents' && (
        <Card>
          <CardHeader title="Agent 凭据" subtitle="密钥只以包装形式存于控制中心；轮换后需在主机端更新" />
          {data.agent ? (
            <div className="space-y-3 p-4">
              <div className="grid gap-x-6 gap-y-1 sm:grid-cols-2">
                <KV k="Agent ID" v={data.agent.id} mono />
                <KV k="版本" v={data.agent.version ?? '—'} />
                <KV k="平台" v={data.agent.platform ?? '—'} />
                <KV k="最近 IP" v={data.agent.last_ip ?? '—'} mono />
                <KV k="最近通信" v={fmtTime(data.agent.last_seen)} />
                <KV k="注册时间" v={fmtTime((data.agent as any).created_at)} />
                <KV k="状态" v={data.agent.revoked_at
                  ? <Badge tone="bad">已撤销</Badge> : <Badge tone="ok">有效</Badge>} />
              </div>
              <div className="flex gap-2">
                <button className="btn-outline btn-sm" onClick={() => void rotate()}>轮换密钥</button>
                <button className="btn-danger btn-sm" onClick={() => void revoke()}>撤销 Agent</button>
              </div>
            </div>
          ) : (
            <EmptyState title="尚未注册 Agent"
              hint="生成注册令牌并在主机上安装 Agent。"
              action={<button className="btn-primary btn-sm" onClick={() => void token()}>生成令牌</button>} />
          )}
          {data.enroll_tokens.length > 0 && (
            <div className="border-t border-line/70 px-4 py-3">
              <div className="label mb-2">注册令牌历史</div>
              <div className="space-y-1">
                {data.enroll_tokens.map((t) => (
                  <div key={t.id} className="flex items-center justify-between text-[11px]">
                    <span className="font-mono text-muted">{t.id}</span>
                    <span className="text-muted">
                      {t.used_at ? `已使用 ${timeAgo(t.used_at)}`
                        : t.revoked_at ? '已撤销'
                          : t.expires_at && t.expires_at < Date.now() / 1000 ? '已过期' : '未使用'}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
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

      <Modal open={!!enroll} onClose={() => setEnroll(null)} title="Agent 注册令牌" width="lg"
        footer={<button className="btn-primary" onClick={() => setEnroll(null)}>完成</button>}>
        {enroll && (
          <div className="space-y-3">
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11.5px] text-amber-300">
              令牌只显示一次，有效期 {Math.round(enroll.expires_in / 60)} 分钟。
            </div>
            <Field label="令牌">
              <div className="flex gap-2">
                <input className="input font-mono text-[11.5px]" readOnly value={enroll.token} />
                <CopyButton text={enroll.token} />
              </div>
            </Field>
            <Field label="在目标主机执行">
              <div className="rounded-lg bg-[#08090d] p-3">
                <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] text-emerald-300">
{enroll.manual_command}
                </pre>
              </div>
            </Field>
          </div>
        )}
      </Modal>

      <Modal open={!!rotated} onClose={() => setRotated(null)} title="新的 Agent 密钥" width="lg"
        footer={<button className="btn-primary" onClick={() => setRotated(null)}>我已保存</button>}>
        {rotated && (
          <div className="space-y-3">
            <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[11.5px] text-red-300">
              旧密钥已立即失效。把下面的内容写入主机
              <span className="mono"> /etc/proxy-control-center-agent/agent.secret</span>（权限 0600），
              然后重启 pcc-agent。
            </div>
            <div className="flex gap-2">
              <input className="input font-mono text-[11px]" readOnly value={rotated.secret} />
              <CopyButton text={rotated.secret} />
            </div>
            <div className="font-mono text-[11px] text-muted">agent_id: {rotated.agent_id}</div>
          </div>
        )}
      </Modal>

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
