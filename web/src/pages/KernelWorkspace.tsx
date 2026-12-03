import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, Boxes, ChevronLeft, FileCode2, Info, ListTree, Play, RefreshCw,
  ScrollText, ServerCog, Settings2, Trash2, Plus, Search, TerminalSquare, Share2,
  type LucideIcon,
} from 'lucide-react'
import {
  api, fmtTime, KERNEL_LABEL, STATE_LABEL,
  type ActionDef, type CoreState, type Host, type NodeRow, type ProjectDef,
} from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, Field, KV, PageHeader, ProjectMark,
  RiskBadge, Spinner, StatusPill, Tabs, Toolbar, useToast, CopyButton,
} from '../components/ui'
import { ActionRunner, TaskDrawer } from '../components/ActionRunner'

/** 只读内核：不提供任何写操作入口 */
const READONLY = new Set(['hysteria2'])

type TabId = 'overview' | 'nodes' | 'protocols' | 'share' | 'config' | 'service' | 'logs'

const TABS: { id: TabId; label: string; icon: LucideIcon }[] = [
  { id: 'overview', label: '概览', icon: Info },
  { id: 'nodes', label: '节点', icon: ListTree },
  { id: 'protocols', label: '协议', icon: Boxes },
  { id: 'share', label: '分享', icon: Share2 },
  { id: 'config', label: '配置', icon: Settings2 },
  { id: 'service', label: '服务', icon: ServerCog },
  { id: 'logs', label: '日志', icon: ScrollText },
]

export default function KernelWorkspace() {
  const { projectId = '' } = useParams()
  const navigate = useNavigate()
  const { role, projects, hosts } = useStore()
  const { push } = useToast()

  const [tab, setTab] = useState<TabId>('overview')
  const [project, setProject] = useState<ProjectDef | null>(null)
  const [core, setCore] = useState<CoreState | null>(null)
  const [nodes, setNodes] = useState<NodeRow[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)

  const currentRole: 'server' | 'client' = role === 'client' ? 'client' : 'server'
  const readonly = READONLY.has(projectId)
  const localHost = useMemo(() => hosts.find((h) => h.kind === 'local') ?? hosts[0] ?? null, [hosts])
  const hostId = localHost?.id ?? 'local'

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [p, cs, ns] = await Promise.all([
        api.get<ProjectDef>(`/api/projects/${projectId}`),
        api.get<{ cores: CoreState[] }>(`/api/hosts/${hostId}/cores`).catch(() => ({ cores: [] })),
        api.get<{ nodes: NodeRow[] }>(`/api/nodes?host_id=${hostId}&project_id=${projectId}&role=${currentRole}`)
          .catch(() => ({ nodes: [] })),
      ])
      setProject(p)
      setCore((cs.cores ?? []).find((c) => c.project_id === projectId && c.role === currentRole) ?? null)
      setNodes(ns.nodes ?? [])
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [projectId, hostId, currentRole])

  useEffect(() => { void load() }, [load])

  /** 当前角色可用的动作（只读内核一律为空） */
  const actions = useMemo(() => {
    if (readonly || !project) return []
    return (project.actions ?? []).filter(
      (a) => a.role === 'any' || a.role === currentRole)
  }, [project, currentRole, readonly])

  const byGroup = useCallback((...groups: string[]) =>
    actions.filter((a) => groups.includes(a.group)), [actions])

  /** 服务控制（排除 logs.view，它归到「日志」页） */
  const serviceActions = useMemo(
    () => actions.filter((a) => a.group === 'service' && !a.id.startsWith('logs.')),
    [actions])
  /** 日志动作 */
  const logActions = useMemo(
    () => actions.filter((a) => a.id.startsWith('logs.')), [actions])
  /** 节点/协议动作（group = nodes） */
  const nodeActions = useMemo(() => byGroup('nodes'), [byGroup])
  /** 分享动作（group = sharing） */
  const shareActions = useMemo(() => byGroup('sharing'), [byGroup])

  /** 优先选「带参数的结构化动作」做 Web 表单；纯 PTY 只作兜底 */
  const structuredOf = useCallback((list: ActionDef[]) => {
    const withParams = list.filter((a) => a.params && Object.keys(a.params).length > 0)
    return withParams.length ? withParams : list
  }, [])

  const runAction = (a: ActionDef) => {
    if (readonly) { push('err', 'Hysteria2 在 PCC 中为只读，请通过 SSH 管理'); return }
    setRunner(a)
  }

  if (loading) {
    return <div className="flex h-56 items-center justify-center gap-2.5 text-[13px] text-muted"><Spinner /> 加载内核工作区…</div>
  }
  if (err) {
    return (
      <Card className="p-6">
        <div className="text-[13px] font-medium text-danger">无法打开该内核</div>
        <div className="mt-1 text-[12px] text-muted">{err}</div>
        <Link to="/cores" className="btn-outline btn-sm mt-3"><ChevronLeft size={13} /> 返回内核列表</Link>
      </Card>
    )
  }

  const installed = Boolean(core?.installed)
  const version = core?.project_version || ''

  /** HY2：不属于 Web 管理内核，只给一个只读状态页（无 Tab、无写操作） */
  if (readonly) {
    const st = (core?.service_status ?? '').toLowerCase()
    const known = Boolean(core?.installed) && Boolean(st) && st !== 'n/a'
    const running = ['active', 'running'].includes(st)
    return (
      <div className="space-y-4">
        <div className="flex items-center gap-2 text-[12px] text-muted">
          <Link to="/cores" className="btn-ghost btn-sm -ml-2"><ChevronLeft size={14} /> 内核管理</Link>
        </div>
        <PageHeader
          title={<span className="flex items-center gap-2.5">
            <ProjectMark projectId={projectId} name="Hysteria2" size="md" /> Hysteria2
          </span>}
          subtitle="只读状态 · 不提供节点/配置/协议编辑"
          badge={known
            ? <Badge tone={running ? 'ok' : 'warn'} dot>{running ? '运行中' : (STATE_LABEL[st] ?? st)}</Badge>
            : <Badge tone="neutral" dot>状态未知</Badge>}
        />
        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
          Hysteria2 只有单一协议，产品上不作为 PCC 的完整管理内核。
          节点、配置、端口跳跃请通过 SSH 使用 <span className="kbd mx-1">hy2-panel</span> 管理。
        </div>
        <Card>
          <CardHeader title="状态" icon={<Info size={13} />} dense />
          <div className="grid gap-x-6 gap-y-0 p-4 sm:grid-cols-2">
            <KV k="服务单元" v={core?.service_name || '—'} mono />
            <KV k="状态" v={known ? (STATE_LABEL[st] ?? st) : '未知'} />
            <KV k="安装目录" v={core?.install_dir || '—'} mono />
            <KV k="配置路径" v={core?.config_path || '—'} mono />
            <KV k="最后检查" v={core?.last_check ? fmtTime(core.last_check) : '—'} />
            <KV k="节点数量" v={String(core?.node_count ?? 0)} />
          </div>
        </Card>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2 text-[12px] text-muted">
        <Link to="/cores" className="btn-ghost btn-sm -ml-2"><ChevronLeft size={14} /> 内核管理</Link>
      </div>

      <PageHeader
        title={
          <span className="flex items-center gap-2.5">
            <ProjectMark projectId={projectId} name={project?.name} size="md" />
            {project?.name ?? KERNEL_LABEL[projectId] ?? projectId}
          </span>
        }
        subtitle={
          <span className="flex flex-wrap items-center gap-2">
            <span>{currentRole === 'server' ? '服务端' : '客户端'}工作区</span>
            {version && <span className="text-faint">· {version}</span>}
            {readonly && <Badge tone="neutral">只读</Badge>}
          </span>
        }
        badge={<StatusPill state={installed ? (core?.service_status ?? '') : 'n/a'} />}
        actions={
          <>
            <button className="btn-outline btn-sm" onClick={() => void load()}>
              <RefreshCw size={13} /> 刷新
            </button>
            {!readonly && (
              <Link to="/console" className="btn-ghost btn-sm">
                <TerminalSquare size={13} /> 原生菜单
              </Link>
            )}
          </>
        }
      />

      {readonly && (
        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
          Hysteria2 在 PCC 中仅作**只读状态展示**。节点、配置与协议请通过 SSH 使用
          <span className="kbd mx-1">hy2-panel</span> 管理。
        </div>
      )}

      <Tabs
        tabs={TABS.map((t) => ({
          id: t.id,
          label: <span className="flex items-center gap-1.5"><t.icon size={13} />{t.label}</span>,
          badge: t.id === 'nodes' && nodes.length
            ? <span className="rounded bg-elevated px-1 text-[10px] text-muted">{nodes.length}</span>
            : undefined,
        }))}
        value={tab}
        onChange={setTab}
      />

      <div className="pt-1">
        {tab === 'overview' && (
          <OverviewTab project={project} core={core} nodes={nodes} readonly={readonly}
            actions={serviceActions} onRun={runAction} currentRole={currentRole} />
        )}
        {tab === 'nodes' && (
          <NodesTab nodes={nodes} readonly={readonly} onChanged={load}
            onAdd={() => {
              const all = structuredOf(nodeActions.filter((x) => /create|add/.test(x.id)))
              // 优先非交互/批量动作（真正的 Web 表单），PTY 菜单位列兜底
              const a = all.find((x) => /\.batch$|-batch|batch_/.test(x.id)) ?? all[0]
              if (a) runAction(a)
              else push('err', '该项目没有可用的结构化节点创建动作（清单未登记）')
            }}
            onTask={setTaskId} />
        )}
        {tab === 'protocols' && (
          <ProtocolsTab project={project} actions={nodeActions} readonly={readonly}
            onRun={runAction} currentRole={currentRole} structuredOf={structuredOf} />
        )}
        {tab === 'share' && (
          <ShareTab kernel={projectId} actions={shareActions} readonly={readonly}
            onRun={runAction} onTask={setTaskId} />
        )}
        {tab === 'config' && (
          <ConfigTab project={project} actions={byGroup('config', 'lifecycle')} readonly={readonly}
            onRun={runAction} core={core} />
        )}
        {tab === 'service' && (
          <ServiceTab project={project} core={core} actions={serviceActions}
            logs={logActions} readonly={readonly} onRun={runAction} />
        )}
        {tab === 'logs' && (
          <LogsTab project={project} actions={logActions} readonly={readonly} onRun={runAction} />
        )}
      </div>

      {project && (
        <ActionRunner
          open={!!runner}
          action={runner}
          projectId={projectId}
          role={currentRole}
          hosts={hosts as Host[]}
          defaultHostId={hostId}
          onClose={() => setRunner(null)}
          onDispatched={(id) => { setTaskId(id); void load() }}
        />
      )}
      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </div>
  )
}

/* ------------------------------------------------------------------ 概览 */
function OverviewTab({ project, core, nodes, readonly, actions, onRun, currentRole }:
  { project: ProjectDef | null; core: CoreState | null; nodes: NodeRow[]
    readonly: boolean; actions: ActionDef[]; onRun: (a: ActionDef) => void
    currentRole: 'server' | 'client' }) {
  const protocols = project?.roles?.[currentRole]?.protocols ?? []
  return (
    <div className="grid gap-3 lg:grid-cols-3">
      <Card className="lg:col-span-2">
        <CardHeader title="运行状态" icon={<Activity size={13} />} dense />
        <div className="grid gap-x-6 gap-y-0 p-4 sm:grid-cols-2">
          <KV k="服务状态" v={<StatusPill state={core?.installed ? (core?.service_status ?? '') : 'n/a'} />} />
          <KV k="安装状态" v={core?.installed ? <Badge tone="ok">已安装</Badge> : <Badge>未检出</Badge>} />
          <KV k="项目版本" v={core?.project_version || '—'} mono />
          <KV k="引擎版本" v={core?.engine_version || '—'} mono />
          <KV k="节点数量" v={String(core?.node_count ?? nodes.length ?? 0)} />
          <KV k="配置校验"
            v={core?.config_valid == null ? <span className="text-faint">—</span>
              : core.config_valid ? <Badge tone="ok">通过</Badge> : <Badge tone="bad">失败</Badge>} />
          <KV k="安装目录" v={core?.install_dir || '—'} mono />
          <KV k="配置路径" v={core?.config_path || '—'} mono />
          <KV k="最后检查" v={core?.last_check ? fmtTime(core.last_check) : '—'} />
          <KV k="服务单元" v={core?.service_name || '—'} mono />
        </div>
        {core?.last_error && (
          <div className="mx-4 mb-4 rounded-lg border border-warn/25 bg-warn-soft px-2.5 py-1.5 text-[11.5px] text-warn">
            {core.last_error}
          </div>
        )}
      </Card>

      <div className="space-y-3">
        <Card>
          <CardHeader title="协议" icon={<Boxes size={13} />} dense
            subtitle={`${protocols.length} 种`} />
          <div className="flex flex-wrap gap-1.5 p-3">
            {protocols.length ? protocols.map((p) => (
              <span key={p} className="tag">{p}</span>
            )) : <span className="text-[11.5px] text-faint">清单未登记协议</span>}
          </div>
        </Card>

        <Card>
          <CardHeader title="常用操作" icon={<Play size={13} />} dense />
          <div className="space-y-1.5 p-3">
            {readonly ? (
              <div className="text-[11.5px] text-muted">只读内核，无可用操作</div>
            ) : actions.length ? actions.map((a) => (
              <ActionRow key={a.id} action={a} onRun={onRun} />
            )) : (
              <div className="text-[11.5px] text-faint">该项目没有登记服务类动作</div>
            )}
          </div>
        </Card>
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ 节点 */
function NodesTab({ nodes, readonly, onChanged, onAdd, onTask }:
  { nodes: NodeRow[]; readonly: boolean; onChanged: () => void
    onAdd: () => void; onTask: (id: string) => void }) {
  const { push } = useToast()
  const [q, setQ] = useState('')
  const [sel, setSel] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)

  const filtered = useMemo(() => {
    const s = q.trim().toLowerCase()
    if (!s) return nodes
    return nodes.filter((n) =>
      [n.name, n.protocol, n.transport, n.address, String(n.port ?? '')]
        .some((v) => String(v ?? '').toLowerCase().includes(s)))
  }, [nodes, q])

  const toggle = (id: string) => setSel((v) => {
    const n = new Set(v)
    n.has(id) ? n.delete(id) : n.add(id)
    return n
  })
  const allChecked = filtered.length > 0 && filtered.every((n) => sel.has(n.id))

  const bulkDelete = async () => {
    if (!sel.size) return
    if (!confirm(`确认删除选中的 ${sel.size} 个节点？此操作会调用原项目的删除入口，不可撤销。`)) return
    setBusy(true)
    try {
      const r = await api.post<{ task_id?: string }>('/api/nodes/bulk-delete',
        { ids: [...sel], confirm: 'DELETE' })
      push('ok', `已提交删除（${sel.size} 个）`)
      if (r?.task_id) onTask(r.task_id)
      setSel(new Set())
      onChanged()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  if (readonly) {
    return (
      <Card>
        <EmptyState compact icon={<ListTree size={18} />} title="只读内核"
          hint="Hysteria2 的节点请通过 SSH 管理；PCC 不提供增删改入口。" />
      </Card>
    )
  }

  return (
    <Card>
      <Toolbar
        right={
          <>
            {sel.size > 0 && (
              <button className="btn-danger btn-sm" onClick={() => void bulkDelete()} disabled={busy}>
                <Trash2 size={13} /> 删除选中（{sel.size}）
              </button>
            )}
            <button className="btn-primary btn-sm" onClick={onAdd}>
              <Plus size={13} /> 添加节点
            </button>
          </>
        }>
        <div className="relative">
          <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-faint" />
          <input className="input h-8 w-56 pl-8 text-[12.5px]" placeholder="搜索名称 / 协议 / 端口"
            value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <span className="text-[11px] text-faint">{filtered.length} / {nodes.length}</span>
      </Toolbar>

      {filtered.length === 0 ? (
        <EmptyState compact icon={<ListTree size={18} />} title={nodes.length ? '没有匹配的节点' : '还没有节点'}
          hint={nodes.length ? '换个关键词试试' : '点右上角「添加节点」开始'} />
      ) : (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th className="w-8">
                  <input type="checkbox" checked={allChecked}
                    onChange={() => setSel(allChecked ? new Set() : new Set(filtered.map((n) => n.id)))} />
                </th>
                <th>名称</th><th>协议</th><th>传输</th><th>地址</th>
                <th className="text-right">端口</th><th>状态</th><th>来源</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((n) => (
                <tr key={n.id}>
                  <td>
                    <input type="checkbox" checked={sel.has(n.id)} onChange={() => toggle(n.id)} />
                  </td>
                  <td className="font-medium">{n.name || n.node_key}</td>
                  <td><span className="tag">{n.protocol || '—'}</span></td>
                  <td className="text-muted">{n.transport || '—'}</td>
                  <td className="font-mono text-[11px] text-muted">{n.address || '—'}</td>
                  <td className="text-right tabular-nums">{n.port ?? '—'}</td>
                  <td>{n.config_state ? <Badge tone={n.config_state === 'ok' ? 'ok' : 'warn'}>{n.config_state}</Badge> : <span className="text-faint">—</span>}</td>
                  <td className="max-w-[180px] truncate font-mono text-[10.5px] text-faint" title={n.source_config_ref ?? ''}>
                    {n.source_config_ref || '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

/* ------------------------------------------------------------------ 协议 */
function ProtocolsTab({ project, actions, readonly, onRun, currentRole, structuredOf }:
  { project: ProjectDef | null; actions: ActionDef[]; readonly: boolean
    onRun: (a: ActionDef) => void; currentRole: 'server' | 'client'
    structuredOf: (l: ActionDef[]) => ActionDef[] }) {
  const protocols = project?.roles?.[currentRole]?.protocols ?? []
  const creators = structuredOf(actions.filter((a) => /create|add|batch/.test(a.id)))
  return (
    <div className="grid gap-3 lg:grid-cols-3">
      <Card className="lg:col-span-2">
        <CardHeader title="该项目支持的协议" icon={<Boxes size={13} />} dense
          subtitle="来自项目清单（manifests），不是硬编码的统一列表" />
        <div className="grid gap-2 p-3 sm:grid-cols-2">
          {protocols.length ? protocols.map((p) => (
            <div key={p} className="flex items-center justify-between rounded-lg border border-line px-2.5 py-1.5">
              <span className="text-[12px]">{p}</span>
              {readonly ? <Badge tone="neutral">只读</Badge>
                : <button className="btn-ghost btn-sm" onClick={() => {
                  const a = creators.find((x) => (x.params?.protocol?.values ?? []).includes(p)) ?? creators[0]
                  if (a) onRun(a)
                }}>创建</button>}
            </div>
          )) : <div className="text-[11.5px] text-faint">清单未登记协议列表</div>}
        </div>
      </Card>

      <Card>
        <CardHeader title="创建入口" icon={<Plus size={13} />} dense
          subtitle={`${creators.length} 个`} />
        <div className="space-y-1.5 p-3">
          {readonly ? (
            <div className="text-[11.5px] text-muted">只读内核，无创建入口</div>
          ) : creators.length ? creators.map((a) => (
            <ActionRow key={a.id} action={a} onRun={onRun} />
          )) : (
            <div className="text-[11.5px] text-faint">
              该项目未登记节点创建动作，请使用「原生菜单 / 终端」
            </div>
          )}
        </div>
      </Card>
    </div>
  )
}

/* ------------------------------------------------------------------ 配置 */
function ConfigTab({ project, actions, readonly, onRun, core }:
  { project: ProjectDef | null; actions: ActionDef[]; readonly: boolean
    onRun: (a: ActionDef) => void; core: CoreState | null }) {
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <Card>
        <CardHeader title="配置操作" icon={<Settings2 size={13} />} dense
          subtitle="调用原项目自己的校验 / 备份 / 恢复" />
        <div className="space-y-1.5 p-3">
          {readonly ? <div className="text-[11.5px] text-muted">只读内核，无配置操作</div>
            : actions.length ? actions.map((a) => <ActionRow key={a.id} action={a} onRun={onRun} />)
              : <div className="text-[11.5px] text-faint">该项目没有登记配置类动作</div>}
        </div>
      </Card>
      <Card>
        <CardHeader title="配置位置" icon={<FileCode2 size={13} />} dense />
        <div className="p-4">
          <KV k="配置路径" v={core?.config_path || '—'} mono />
          <KV k="安装目录" v={core?.install_dir || '—'} mono />
          <KV k="协议数量" v={String((project?.roles?.server?.protocols ?? []).length)} />
          <div className="mt-3 rounded-lg border border-line bg-elevated px-2.5 py-2 text-[11px] leading-relaxed text-muted">
            原始配置文件不在 Web 中直接编辑：请用「原生菜单 / 终端」进入原项目菜单，
            或使用上方校验/备份动作。这样避免 PCC 变成第二个配置生成器。
          </div>
        </div>
      </Card>
    </div>
  )
}

/* ------------------------------------------------------------------ 服务 */
function ServiceTab({ project, core, actions, logs, readonly, onRun }:
  { project: ProjectDef | null; core: CoreState | null; actions: ActionDef[]
    logs: ActionDef[]; readonly: boolean; onRun: (a: ActionDef) => void }) {
  const svc = actions
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <Card>
        <CardHeader title="服务控制" icon={<ServerCog size={13} />} dense
          subtitle={core?.service_name || '原项目自己的 systemd 单元'} />
        <div className="p-4">
          <div className="mb-3 flex items-center gap-2">
            <StatusPill state={core?.installed ? (core?.service_status ?? '') : 'n/a'} />
            <span className="text-[11.5px] text-faint">{STATE_LABEL[(core?.service_status ?? '').toLowerCase()] ?? ''}</span>
          </div>
          <div className="space-y-1.5">
            {readonly ? <div className="text-[11.5px] text-muted">只读内核，无服务控制</div>
              : svc.length ? svc.map((a) => <ActionRow key={a.id} action={a} onRun={onRun} />)
                : <div className="text-[11.5px] text-faint">没有登记服务动作</div>}
          </div>
        </div>
      </Card>
      <Card>
        <CardHeader title="日志" icon={<ScrollText size={13} />} dense />
        <div className="space-y-1.5 p-4">
          {logs.length ? logs.map((a) => <ActionRow key={a.id} action={a} onRun={onRun} />)
            : <div className="text-[11.5px] text-faint">没有登记日志动作</div>}
        </div>
      </Card>
    </div>
  )
}

/* ------------------------------------------------------------------ 分享 */
function ShareTab({ kernel, actions, readonly, onRun, onTask }:
  { kernel: string; actions: ActionDef[]; readonly: boolean
    onRun: (a: ActionDef) => void; onTask: (id: string) => void }) {
  const [rows, setRows] = useState<NodeRow[]>([])
  const [shares, setShares] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  const [taskId, setTaskId] = useState<string | null>(null)

  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const s = await api.get<{ shares: any[] }>(`/api/shares?project_id=${kernel}&limit=100`)
        if (alive) setShares(s.shares ?? [])
      } catch { if (alive) setShares([]) }
      finally { if (alive) setLoading(false) }
    })()
    return () => { alive = false }
  }, [kernel])

  if (readonly) {
    return (
      <Card>
        <EmptyState compact icon={<Share2 size={18} />} title="只读内核"
          hint="Hysteria2 的分享请通过 SSH 管理。" />
      </Card>
    )
  }

  return (
    <div className="space-y-3">
      <Card>
        <CardHeader title="分享操作" icon={<Share2 size={13} />} dense
          subtitle="调用原项目的分享入口（Share-Service provider = 该内核）" />
        <div className="space-y-1.5 p-3">
          {actions.length ? actions.map((a) => (
            <ActionRow key={a.id} action={a} onRun={onRun} />
          )) : (
            <div className="text-[11.5px] text-faint">该项目未登记分享动作</div>
          )}
        </div>
      </Card>

      <Card>
        <CardHeader title="该内核的分享记录" icon={<ListTree size={13} />} dense
          subtitle={`provider = ${kernel}`} />
        {loading ? (
          <div className="flex h-20 items-center justify-center"><Spinner /></div>
        ) : shares.length === 0 ? (
          <EmptyState compact icon={<Share2 size={18} />} title="本地索引暂无记录"
            hint="PCC 只镜像分享索引；真实数据在 Share-Service。点上方「读取分享」可实时拉取。" />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr><th>分享 ID</th><th>协议</th><th>状态</th><th>已用</th><th>链接</th></tr>
              </thead>
              <tbody>
                {shares.map((r) => (
                  <tr key={r.share_id}>
                    <td className="font-mono text-[11px]">{String(r.share_id ?? '').slice(0, 12)}…</td>
                    <td><span className="tag">{r.protocol || '—'}</span></td>
                    <td><Badge tone={r.state === 'active' ? 'ok' : 'warn'}>{r.state || '—'}</Badge></td>
                    <td className="tabular-nums">{r.used_count ?? 0}/{r.max_uses ?? 0}</td>
                    <td className="max-w-[220px] truncate font-mono text-[10.5px] text-muted" title={r.url ?? ''}>
                      {r.url ? <CopyButton text={r.url} label="复制" /> : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}

/* ------------------------------------------------------------------ 日志 */
function LogsTab({ project, actions, readonly, onRun }:
  { project: ProjectDef | null; actions: ActionDef[]; readonly: boolean
    onRun: (a: ActionDef) => void }) {
  return (
    <Card>
      <CardHeader title="日志与诊断" icon={<ScrollText size={13} />} dense
        subtitle="通过原项目入口读取，PCC 不另存日志" />
      <div className="space-y-1.5 p-3">
        {actions.length ? actions.map((a) => (
          <div key={a.id} className="flex items-center justify-between rounded-lg border border-line px-3 py-2">
            <div className="min-w-0">
              <div className="truncate text-[12.5px] font-medium">{a.title}</div>
              <div className="truncate text-[10.5px] text-faint">{a.description || a.id}</div>
            </div>
            <button className="btn-outline btn-sm" onClick={() => onRun(a)} disabled={readonly}>
              <ScrollText size={12} /> 查看
            </button>
          </div>
        )) : (
          <EmptyState compact icon={<ScrollText size={18} />} title="没有登记日志动作"
            hint={readonly ? '只读内核请通过 SSH 查看日志' : '请使用「原生菜单 / 终端」查看'} />
        )}
      </div>
    </Card>
  )
}

/* ------------------------------------------------------------------ 动作行 */
function ActionRow({ action, onRun }: { action: ActionDef; onRun: (a: ActionDef) => void }) {
  const risky = ['high', 'critical'].includes(action.risk)
  return (
    <div className="flex items-center justify-between gap-2 rounded-lg border border-line px-2.5 py-1.5">
      <div className="min-w-0">
        <div className="flex items-center gap-1.5">
          <span className="truncate text-[12px] font-medium">{action.title}</span>
          {risky && <RiskBadge risk={action.risk} />}
        </div>
        <div className="truncate text-[10.5px] text-faint">{action.id}</div>
      </div>
      <button className={clsx('btn-sm shrink-0', risky ? 'btn-outline' : 'btn-outline')}
        onClick={() => onRun(action)}>
        执行
      </button>
    </div>
  )
}
