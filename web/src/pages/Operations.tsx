import React, { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { ListChecks, RefreshCw, Search } from 'lucide-react'
import { api, fmtTime, timeAgo, type TaskRow } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, Progress, ProjectMark, Spinner, StatusPill,
} from '../components/ui'
import { TaskDrawer } from '../components/ActionRunner'

const STATES = ['all', 'running', 'succeeded', 'failed', 'queued', 'cancelled']

export default function Operations() {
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
                {{ all: '全部', running: '进行中', succeeded: '成功', failed: '失败', queued: '排队', cancelled: '取消' }[s]}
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
        {rows.length === 0 ? (
          <EmptyState icon={<ListChecks size={18} />} title={loading ? '加载中…' : '没有任务'}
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
                    <td className="td"><StatusPill state={t.state} /></td>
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

function Mini({ label, value, tone }: { label: string; value: number; tone?: string }) {
  return (
    <div className="card px-3 py-2.5">
      <div className="text-[10.5px] text-muted">{label}</div>
      <div className={clsx('mt-0.5 text-lg font-semibold tabular-nums',
        tone === 'ok' ? 'text-emerald-400' : tone === 'bad' ? 'text-red-400'
          : tone === 'warn' ? 'text-amber-400' : tone === 'info' ? 'text-sky-400' : '')}>{value}</div>
    </div>
  )
}
