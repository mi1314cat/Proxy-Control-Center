import React, { useEffect, useMemo, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, BookOpen, Boxes, ExternalLink, FileText, Info, Network,
  Play, ShieldAlert, Wrench,
} from 'lucide-react'
import {
  api, fmtTime, timeAgo, type ActionDef, type CoreState, type NodeRow, type TaskRow,
} from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, ConfidenceBadge, EmptyState, KV, Progress, ProjectMark,
  RiskBadge, Spinner, StatusPill, useToast,
} from '../components/ui'
import { ActionRunner, TaskDrawer } from '../components/ActionRunner'

const GROUPS: { key: string; label: string; icon: React.ReactNode }[] = [
  { key: 'lifecycle', label: '安装与生命周期', icon: <Wrench size={13} /> },
  { key: 'service', label: '服务管理', icon: <Play size={13} /> },
  { key: 'config', label: '配置与备份', icon: <FileText size={13} /> },
  { key: 'nodes', label: '节点', icon: <Network size={13} /> },
  { key: 'sharing', label: '分享', icon: <Boxes size={13} /> },
]

export default function CoreDetail() {
  const { projectId = '' } = useParams()
  const [sp, setSp] = useSearchParams()
  const { projects, hosts, refreshHosts } = useStore()
  const { push } = useToast()

  const project = projects.find((p) => p.id === projectId)
  const role = (sp.get('role') as 'server' | 'client') ?? 'server'
  const hostId = sp.get('host') ?? hosts[0]?.id ?? ''

  const [cores, setCores] = useState<CoreState[]>([])
  const [nodes, setNodes] = useState<NodeRow[]>([])
  const [tasks, setTasks] = useState<TaskRow[]>([])
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [logs, setLogs] = useState<string>('')
  const [logUnit, setLogUnit] = useState<string>('')

  const host = hosts.find((h) => h.id === hostId)
  const core = cores.find((c) => c.project_id === projectId && c.role === role)

  const load = async () => {
    try {
      const [c, n, t] = await Promise.all([
        api.get<{ cores: CoreState[] }>(`/api/hosts/${hostId}/cores`),
        api.get<{ nodes: NodeRow[] }>(`/api/nodes?host_id=${hostId}&project_id=${projectId}&role=${role}`),
        api.get<{ tasks: TaskRow[] }>(`/api/tasks?host_id=${hostId}&project_id=${projectId}&limit=12`),
      ])
      setCores(c.cores ?? []); setNodes(n.nodes ?? []); setTasks(t.tasks ?? [])
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }
  useEffect(() => { if (hostId) void load() }, [hostId, projectId, role])

  const setParam = (k: string, v: string) => {
    const next = new URLSearchParams(sp)
    next.set(k, v)
    setSp(next, { replace: true })
  }

  if (!project) return <div className="text-sm text-muted">未找到项目清单</div>

  const actions = project.actions.filter((a) => a.role === role || a.role === 'any')
  const grouped = GROUPS.map((g) => ({ ...g, items: actions.filter((a) => a.group === g.key) }))
    .filter((g) => g.items.length)

  const runLogs = async () => {
    try {
      const r = await api.post<{ task_id: string }>('/api/actions', {
        host_id: hostId, project_id: projectId, action_id: 'logs.view', role,
        params: { lines: 300 }, title: '读取日志',
      })
      setTaskId(r.task_id)
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }

  return (
    <div className="space-y-4">
      {/* header */}
      <Card>
        <div className="flex flex-col gap-3 p-4 lg:flex-row lg:items-center">
          <div className="flex min-w-0 flex-1 items-center gap-3">
            <ProjectMark projectId={project.id} name={project.name} size="lg" />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-base font-semibold">{project.name}</h1>
                {core?.installed
                  ? <StatusPill state={core.service_status} />
                  : <Badge tone="neutral">未安装</Badge>}
                {core?.last_error && <Badge tone="warn">有提示</Badge>}
              </div>
              <div className="mt-0.5 line-clamp-2 text-[11.5px] leading-relaxed text-muted">
                {project.summary}
              </div>
              <a href={project.repository} target="_blank" rel="noreferrer"
                className="mt-1 inline-flex items-center gap-1 text-[11px] text-accent hover:underline">
                {project.repository.replace('https://github.com/', '')} <ExternalLink size={10} />
              </a>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <select className="input w-auto min-w-[10rem]" value={hostId}
              onChange={(e) => setParam('host', e.target.value)}>
              {hosts.length === 0 && <option value="">没有主机</option>}
              {hosts.map((h) => (
                <option key={h.id} value={h.id}>{h.name}{h.online ? '' : ' (离线)'}</option>
              ))}
            </select>
            <div className="flex rounded-lg border border-line p-0.5">
              {(['server', 'client'] as const).map((r) => (
                <button key={r} onClick={() => setParam('role', r)}
                  disabled={!project.roles[r]?.supported}
                  className={clsx('rounded-md px-2.5 py-1 text-[12px] font-medium transition-colors disabled:opacity-40',
                    role === r ? 'bg-accent/15 text-accent' : 'text-muted hover:text-ink')}>
                  {r === 'server' ? '服务端' : '客户端'}
                </button>
              ))}
            </div>
          </div>
        </div>
        {!project.roles[role]?.supported && (
          <div className="border-t border-line/70 bg-elevated/40 px-4 py-2.5 text-[11.5px] text-muted">
            该项目在审计中未提供「{role === 'server' ? '服务端' : '客户端'}」角色的完整实现，
            因此这里不提供虚构的操作入口。
          </div>
        )}
      </Card>

      <div className="grid gap-4 xl:grid-cols-3">
        {/* state */}
        <div className="space-y-4">
          <Card>
            <CardHeader title="实例状态" subtitle={`${host?.name ?? '—'} · ${role === 'server' ? '服务端' : '客户端'}`} />
            <div className="space-y-0.5 px-4 py-3">
              <KV k="是否安装" v={core?.installed ? <Badge tone="ok">已安装</Badge> : <Badge tone="neutral">未安装</Badge>} />
              <KV k="项目版本" v={core?.project_version ?? '—'} mono />
              <KV k="内核版本" v={core?.engine_version ?? '—'} mono />
              <KV k="服务单元" v={core?.service_name ?? '—'} mono />
              <KV k="服务状态" v={<StatusPill state={core?.service_status} />} />
              <KV k="节点数量" v={String(core?.node_count ?? 0)} />
              <KV k="配置校验" v={core?.config_valid == null ? '—'
                : core.config_valid ? <Badge tone="ok">通过</Badge> : <Badge tone="bad">失败</Badge>} />
              <KV k="安装目录" v={core?.install_dir ?? '—'} mono />
              <KV k="配置位置" v={core?.config_path ?? '—'} mono />
              <KV k="最后检查" v={core?.last_check ? timeAgo(core.last_check) : '—'} />
            </div>
            {core?.last_error && (
              <div className="border-t border-line/70 px-4 py-2.5 text-[11px] leading-relaxed text-amber-400">
                {core.last_error}
              </div>
            )}
          </Card>

          <Card>
            <CardHeader title="能力矩阵" subtitle="来自审计结论，未验证的能力不会伪装成可用" />
            <div className="divide-y divide-line/60">
              {Object.entries(project.capabilities).map(([k, v]) => {
                const status = String(v?.status ?? 'unknown')
                const tone = status === 'supported' ? 'ok'
                  : status === 'experimental' ? 'warn'
                    : status === 'absent' ? 'neutral' : 'info'
                return (
                  <div key={k} className="px-4 py-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-[11px] text-muted">{k}</span>
                      <Badge tone={tone as any}>{status}</Badge>
                    </div>
                    {(v?.invoke || v?.note || v?.defect) && (
                      <div className="mt-0.5 break-all text-[10.5px] leading-relaxed text-muted/85">
                        {v.invoke && <span className="mono">{v.invoke}</span>}
                        {v.note && <span>{v.note}</span>}
                        {v.defect && <span className="text-amber-400">⚠ {v.defect}</span>}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </Card>

          <Card>
            <CardHeader title="协议支持" subtitle="依据原项目实际脚本" />
            <div className="flex flex-wrap gap-1.5 p-4">
              {project.roles[role]?.protocols?.length
                ? project.roles[role].protocols.map((p) => <Badge key={p} tone="info">{p}</Badge>)
                : <span className="text-[11px] text-muted">无</span>}
            </div>
          </Card>
        </div>

        {/* actions + nodes */}
        <div className="space-y-4 xl:col-span-2">
          <Card>
            <CardHeader title="操作" subtitle={`所有操作都调用 ${project.name} 原项目入口`}
              right={<button className="btn-outline btn-sm" onClick={() => void runLogs()}>查看日志</button>} />
            <div className="space-y-4 p-4">
              {grouped.map((g) => (
                <div key={g.key}>
                  <div className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">
                    {g.icon} {g.label}
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {g.items.map((a) => (
                      <button key={a.id} onClick={() => setRunner(a)}
                        className="group flex items-start gap-2 rounded-lg border border-line bg-bg px-3 py-2.5 text-left transition-colors hover:border-accent/40 hover:bg-elevated/60">
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="truncate text-[12.5px] font-medium">{a.title}</span>
                            <RiskBadge risk={a.risk} />
                          </div>
                          <div className="mt-0.5 line-clamp-2 text-[10.5px] leading-relaxed text-muted">
                            {a.description || a.id}
                          </div>
                        </div>
                        <ConfidenceBadge confidence={a.confidence} />
                      </button>
                    ))}
                  </div>
                </div>
              ))}
              {grouped.length === 0 && (
                <EmptyState title="该角色没有可执行操作" />
              )}
            </div>
          </Card>

          <Card>
            <CardHeader title="节点" subtitle={`${nodes.length} 个（索引数据，真实配置由 ${project.name} 持有）`}
              right={<Link className="btn-ghost btn-sm" to={`/nodes?project=${project.id}&role=${role}`}>在节点页打开</Link>} />
            {nodes.length === 0 ? (
              <EmptyState title="没有节点" hint="Agent 上报后会出现，或使用「创建节点」。" />
            ) : (
              <div className="table-wrap">
                <table className="w-full min-w-[560px]">
                  <thead className="bg-elevated/40">
                    <tr>
                      <th className="th">名称</th>
                      <th className="th">协议</th>
                      <th className="th">传输 / 安全</th>
                      <th className="th">端口</th>
                      <th className="th">状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {nodes.map((n) => (
                      <tr key={n.id} className="row">
                        <td className="td">
                          <div className="truncate text-[12.5px]">{n.name}</div>
                          <div className="truncate font-mono text-[10px] text-muted">{n.node_key}</div>
                        </td>
                        <td className="td"><Badge tone="info">{n.protocol ?? '—'}</Badge></td>
                        <td className="td text-[11px] text-muted">
                          {n.transport ?? '—'} / {n.security ?? '—'}
                        </td>
                        <td className="td font-mono text-[11.5px]">{n.port ?? '—'}</td>
                        <td className="td"><StatusPill state={n.status ?? null} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <Card>
            <CardHeader title="最近任务" />
            {tasks.length === 0 ? <EmptyState title="没有任务" /> : (
              <div className="divide-y divide-line/60">
                {tasks.map((t) => (
                  <button key={t.id} onClick={() => setTaskId(t.id)}
                    className="flex w-full items-center justify-between gap-3 px-4 py-2 text-left hover:bg-elevated/50">
                    <div className="min-w-0">
                      <div className="truncate text-[12px]">{t.title}</div>
                      <div className="font-mono text-[10px] text-muted">{t.action} · {fmtTime(t.created_at)}</div>
                    </div>
                    <StatusPill state={t.state} />
                  </button>
                ))}
              </div>
            )}
          </Card>

          {project.notes && (
            <Card>
              <CardHeader title="审计备注" icon={<Info size={13} />} />
              <div className="whitespace-pre-wrap px-4 py-3 text-[11.5px] leading-relaxed text-muted">
                {project.notes}
              </div>
            </Card>
          )}
        </div>
      </div>

      <ActionRunner open={!!runner} onClose={() => setRunner(null)} action={runner}
        projectId={projectId} role={role} hosts={hosts} defaultHostId={hostId}
        onDispatched={(id) => { setTaskId(id); void load(); setTimeout(() => void refreshHosts(), 2500) }} />
      <TaskDrawer taskId={taskId} onClose={() => { setTaskId(null); void load(); void refreshHosts() }} />
    </div>
  )
}
