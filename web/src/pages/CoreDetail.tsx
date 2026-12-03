import React, { useEffect, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, ArrowRight, ChevronDown, ExternalLink, FileText, Network, Play,
  RefreshCw, Share2, ShieldCheck, Square, SquareTerminal, Wrench,
} from 'lucide-react'
import {
  api, fmtTime, timeAgo, type ActionDef, type CoreState, type NodeRow, type TaskRow,
} from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, KV, ProjectMark, StatusPill, useToast,
} from '../components/ui'
import { ActionRunner, TaskDrawer } from '../components/ActionRunner'

/* ------------------------------------------------------------------ 常量 */
const GROUPS: { key: string; label: string; icon: React.ReactNode }[] = [
  { key: 'lifecycle', label: '安装与生命周期', icon: <Wrench size={12} /> },
  { key: 'service', label: '服务管理', icon: <Play size={12} /> },
  { key: 'config', label: '配置与备份', icon: <FileText size={12} /> },
  { key: 'nodes', label: '节点', icon: <Network size={12} /> },
  { key: 'sharing', label: '分享', icon: <Share2 size={12} /> },
]

type Tone = 'neutral' | 'ok' | 'warn' | 'bad' | 'info'

/* ------------------------------------------------------------------ 小工具 */
/** `Xray 26.3.27 (Xray, ...) d2758a1 (go1.26.1)` → `26.3.27`；提不到就 `—`。 */
function shortVersion(v: string | null | undefined): string {
  if (!v) return '—'
  const m = v.match(/\d+\.\d+\.\d+/)
  return m ? m[0] : '—'
}

/** 状态点 + 中文状态词，不暴露 systemd 原始状态。 */
function StatusWord({ installed, state }: {
  installed: boolean; state: string | null | undefined
}) {
  if (!installed) {
    return (
      <span className="inline-flex items-center gap-1.5 text-[12.5px] text-muted">
        <span className="h-2 w-2 rounded-full bg-muted/40" />未安装
      </span>
    )
  }
  const s = (state ?? '').toLowerCase()
  const meta =
    s === 'active' || s === 'running' || s === 'enabled'
      ? { text: '运行中', dot: 'bg-emerald-500', text_cls: 'text-emerald-400', live: true }
      : s === 'failed' || s === 'timeout'
        ? { text: '失败', dot: 'bg-red-500', text_cls: 'text-red-400', live: false }
        : s === 'activating' || s === 'starting' || s === 'reloading'
          ? { text: '启动中', dot: 'bg-sky-500', text_cls: 'text-sky-400', live: true }
          : s === 'inactive' || s === 'dead' || s === 'disabled' || s === 'stopped'
            ? { text: '已停止', dot: 'bg-amber-500', text_cls: 'text-amber-400', live: false }
            : { text: '未知', dot: 'bg-muted/40', text_cls: 'text-muted', live: false }
  return (
    <span className={clsx('inline-flex items-center gap-1.5 text-[12.5px]', meta.text_cls)}>
      <span className={clsx('h-2 w-2 rounded-full', meta.dot, meta.live && 'live-dot')} />
      {meta.text}
    </span>
  )
}

/** 第一层的小按钮：无边框、可点面积大。 */
function MainBtn({ icon, label, onClick, to, disabled, hint }: {
  icon: React.ReactNode
  label: string
  onClick?: () => void
  to?: string
  disabled?: boolean
  hint?: string
}) {
  const cls = clsx(
    'flex items-center justify-center gap-2 rounded-lg px-3 py-2.5 text-[12.5px] font-medium',
    'bg-elevated text-ink transition-colors hover:bg-elevated/70 focus-ring',
    disabled && 'pointer-events-none opacity-45',
  )
  if (to && !disabled) {
    return <Link to={to} className={cls} title={hint}>{icon}{label}</Link>
  }
  return (
    <button type="button" onClick={onClick} disabled={disabled} title={hint} className={cls}>
      {icon}{label}
    </button>
  )
}

function Metric({ label, value, mono, title }: {
  label: string; value: React.ReactNode; mono?: boolean; title?: string
}) {
  return (
    <div className="min-w-0 bg-surface px-4 py-2.5" title={title}>
      <div className="text-[10.5px] uppercase tracking-wider text-muted">{label}</div>
      <div className={clsx('mt-0.5 truncate font-semibold tabular-nums',
        mono ? 'font-mono text-[13px]' : 'text-[15px]')}>{value}</div>
    </div>
  )
}

function DetailSection({ title, hint, children }: {
  title: React.ReactNode; hint?: React.ReactNode; children: React.ReactNode
}) {
  return (
    <section className="border-t border-line/60 first:border-t-0">
      <div className="px-4 pt-3">
        <div className="label">{title}</div>
        {hint && <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted/85">{hint}</div>}
      </div>
      {children}
    </section>
  )
}

/* ================================================================== page */
export default function CoreDetail() {
  const { projectId = '' } = useParams()
  const [sp, setSp] = useSearchParams()
  const navigate = useNavigate()
  const { projects, hosts, refreshHosts, role: currentRole } = useStore()
  const { push } = useToast()

  const project = projects.find((p) => p.id === projectId)
  // 角色由部署决定，不能让详情页写死 server（客户端实例上会查不到任何记录）
  const role: 'server' | 'client' = (sp.get('role') as 'server' | 'client')
    ?? (currentRole === 'client' ? 'client' : 'server')
  const hostId = sp.get('host') ?? hosts.find((h) => h.kind === 'local')?.id ?? hosts[0]?.id ?? ''

  const [cores, setCores] = useState<CoreState[]>([])
  const [nodes, setNodes] = useState<NodeRow[]>([])
  const [tasks, setTasks] = useState<TaskRow[]>([])
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [errOpen, setErrOpen] = useState(false)
  /** 哪些动作是交互式（pty）——来自 /api/pty/actions，不能从公开 ActionDef 推断。 */
  const [ptyKeys, setPtyKeys] = useState<Set<string>>(new Set())
  const [ptyLoaded, setPtyLoaded] = useState(false)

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

  useEffect(() => {
    let alive = true
    api.get<{ actions: { project_id: string; action_id: string }[] }>('/api/pty/actions')
      .then((r) => {
        if (!alive) return
        setPtyKeys(new Set((r.actions ?? []).map((a) => `${a.project_id}/${a.action_id}`)))
      })
      .catch(() => { /* 降级：全部按非交互动作展示，服务端仍会拒绝 pty 动作 */ })
      .finally(() => { if (alive) setPtyLoaded(true) })
    return () => { alive = false }
  }, [])

  const setParam = (k: string, v: string) => {
    const next = new URLSearchParams(sp)
    next.set(k, v)
    setSp(next, { replace: true })
  }

  if (!project) return <div className="text-sm text-muted">未找到项目清单</div>

  const actions = project.actions.filter((a) => a.role === role || a.role === 'any')
  const findAction = (id: string) => actions.find((a) => a.id === id) ?? null
  const isPty = (a: ActionDef) => ptyKeys.has(`${project.id}/${a.id}`)
  const interactive = actions.filter(isPty)
  const nonInteractive = actions.filter((a) => !isPty(a))
  /* 新规范：*.batch 是非交互批量变体，和交互式菜单分开呈现。 */
  const batchActions = nonInteractive.filter((a) => a.id.endsWith('.batch'))
  const otherActions = nonInteractive.filter((a) => !a.id.endsWith('.batch'))
  const others = GROUPS.map((g) => ({
    ...g, items: otherActions.filter((a) => a.group === g.key),
  })).filter((g) => g.items.length)

  const protocols = project.roles[role]?.protocols ?? []
  const nodeCount = core?.node_count ?? 0
  const protocolCount = protocols.length

  const configAction = findAction('config.validate')
  const startAction = findAction('service.start')
  const stopAction = findAction('service.stop')
  const restartAction = findAction('service.restart')
  const versionFull = core?.engine_version ?? core?.project_version ?? null

  /** 生命周期入口：安装/卸载/更新内核都是原项目的交互菜单，统一进终端工作区。 */
  const lifecycle = ([
    ['core.install.server', '安装服务端', 'server'],
    ['core.install.client', '安装客户端', 'client'],
    ['core.uninstall.server', '卸载服务端', 'server'],
    ['core.uninstall.client', '卸载客户端', 'client'],
    ['core.update_kernel', '更新内核', role],
  ] as const).map(([id, label, r]) => {
    const act = actions.find((a) => a.id === id && (a.role === r || a.role === 'any'))
    return { id, label, role: r, available: !!act, risk: act?.risk ?? 'low' }
  })
  const openLifecycle = (id: string, r: string) => {
    if (!hostId) { push('err', '请先选择主机'); return }
    const q = new URLSearchParams({ host: hostId, project: project.id, role: r, action: id })
    navigate(`/console?${q.toString()}`)
  }

  /** 唯一的「创建 / 批量 / 删除」入口：去独立终端工作区跑原项目菜单。 */
  const openMenu = () => {
    if (!hostId) { push('err', '请先选择主机'); return }
    const q = new URLSearchParams({ host: hostId, project: project.id, role })
    navigate(`/console?${q.toString()}`)
  }

  const openAction = (a: ActionDef) => {
    if (!hostId) { push('err', '请先选择主机'); return }
    const q = new URLSearchParams({ host: hostId, project: project.id, role, action: a.id })
    navigate(`/console?${q.toString()}`)
  }

  return (
    <div className="space-y-4">
      {/* ============================================================ 日常视图 */}
      <Card>
        {/* 内核名 + 状态词 + 主机选择 */}
        <div className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex min-w-0 items-center gap-3">
            <ProjectMark projectId={project.id} name={project.name} size="lg" />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2.5">
                <h1 className="text-[15px] font-semibold leading-tight">{project.name}</h1>
              </div>
              <div className="mt-0.5 line-clamp-1 text-[11.5px] leading-relaxed text-muted">
                {project.summary}
              </div>
            </div>
          </div>
          <select className="input w-auto min-w-[9.5rem] shrink-0" value={hostId}
            aria-label="选择主机"
            onChange={(e) => setParam('host', e.target.value)}>
            {hosts.length === 0 && <option value="">没有主机</option>}
            {hosts.map((h) => (
              <option key={h.id} value={h.id}>{h.name}{h.online ? '' : ' (离线)'}</option>
            ))}
          </select>
        </div>

        {/* 日常四件事：运行状态 / 版本 / 节点数量 / 协议数量 */}
        <div className="grid grid-cols-2 gap-px border-t border-line/70 bg-line/60 sm:grid-cols-4">
          <Metric label="运行状态" value={<StatusWord installed={!!core?.installed} state={core?.service_status} />} />
          <Metric label="版本" value={shortVersion(versionFull)} mono title={versionFull ?? '—'} />
          <Metric label="节点数量" value={nodeCount || nodes.length} />
          <Metric label="协议数量" value={protocolCount} />
        </div>

        {/* 主操作：一个菜单入口 + 日常动作 */}
        <div className="space-y-2 border-t border-line/70 p-4">
          <button
            type="button"
            onClick={openMenu}
            disabled={!hostId}
            className={clsx(
              'group flex w-full items-center gap-3 rounded-lg border border-accent/30 bg-accent/10 px-3 py-3 text-left',
              'transition-colors hover:bg-accent/15 focus-ring disabled:pointer-events-none disabled:opacity-45',
            )}
            title="在独立终端工作区里运行原项目脚本"
          >
            <SquareTerminal size={18} className="shrink-0 text-accent" />
            <span className="min-w-0 flex-1">
              <span className="block text-[13px] font-semibold text-accent">打开原项目操作菜单</span>
              <span className="mt-0.5 block text-[10.5px] leading-relaxed text-muted">
                在独立终端工作区运行 {project.name} 的原项目脚本：创建节点、全协议生成、删除节点、安装/卸载
              </span>
            </span>
            <ArrowRight size={14} className="shrink-0 text-accent" />
          </button>

          <div className="rounded-xl border border-line/70 bg-elevated/30 p-3">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-[11.5px] font-medium">安装与卸载（按角色区分，走原项目菜单）</span>
              <span className="text-[10px] text-muted">当前角色：{role === 'server' ? '服务端' : '客户端'}</span>
            </div>
            <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-5">
              {lifecycle.map((it) => (
                <button key={it.id} disabled={!it.available}
                  onClick={() => openLifecycle(it.id, it.role)}
                  title={it.available
                    ? `${it.label}：在终端工作区打开原项目菜单`
                    : `${it.label}：原项目没有独立入口，进入「原项目操作菜单」里选择`}
                  className={clsx('rounded-lg border px-2 py-1.5 text-[11px] transition-colors',
                    it.available
                      ? 'border-line bg-surface hover:border-accent/40 hover:text-accent'
                      : 'cursor-not-allowed border-line/50 text-muted/60')}>
                  {it.label}
                  {!it.available && <span className="ml-1 text-[9.5px]">(菜单内)</span>}
                </button>
              ))}
            </div>
            <p className="mt-2 text-[10.5px] leading-relaxed text-muted">
              内核的服务端与客户端是两份独立安装：上表按当前角色（{role === 'server' ? '服务端' : '客户端'}）展示。
              卸载同样调用原项目自己的卸载脚本，PCC 不会直接删文件。
            </p>
          </div>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            <MainBtn label="节点管理" icon={<Network size={14} />}
              to={`/nodes?project=${encodeURIComponent(project.id)}&host=${encodeURIComponent(hostId)}`}
              disabled={!hostId} />
            <MainBtn label="配置检查" icon={<ShieldCheck size={14} />}
              onClick={() => configAction && setRunner(configAction)}
              disabled={!configAction} hint={configAction ? '非交互动作：直接执行原项目校验' : '原项目未提供配置校验'} />
            <MainBtn label="分享入口" icon={<Share2 size={14} />} to="/sharing"
              hint="分享服务是独立服务，按要求在分享页管理" />
          </div>

          <div className="grid grid-cols-3 gap-2">
            <MainBtn label="启动" icon={<Play size={14} />}
              onClick={() => startAction && setRunner(startAction)}
              disabled={!startAction} hint={startAction ? undefined : '原项目未提供服务启动'} />
            <MainBtn label="停止" icon={<Square size={14} />}
              onClick={() => stopAction && setRunner(stopAction)}
              disabled={!stopAction} hint={stopAction ? undefined : '原项目未提供服务停止'} />
            <MainBtn label="重启" icon={<RefreshCw size={14} />}
              onClick={() => restartAction && setRunner(restartAction)}
              disabled={!restartAction} hint={restartAction ? undefined : '原项目未提供服务重启'} />
          </div>
        </div>

        {/* 最近错误 */}
        <div className="flex items-start gap-2 border-t border-line/70 px-4 py-2.5">
          <AlertTriangle size={12}
            className={clsx('mt-0.5 shrink-0', core?.last_error ? 'text-amber-400' : 'text-muted/50')} />
          <span className="shrink-0 text-[11.5px] text-muted">最近错误</span>
          <span title={core?.last_error ?? undefined}
            className={clsx('min-w-0 flex-1 text-[11.5px]',
              core?.last_error ? 'text-amber-400/90' : 'text-muted',
              core?.last_error && (errOpen ? 'whitespace-pre-wrap break-words' : 'truncate'))}>
            {core?.last_error ?? '无'}
          </span>
          {core?.last_error && (
            <button type="button" onClick={() => setErrOpen((v) => !v)}
              className="shrink-0 text-[11px] text-accent hover:underline">
              {errOpen ? '收起' : '展开'}
            </button>
          )}
        </div>

        {!project.roles[role]?.supported && (
          <div className="border-t border-line/70 bg-elevated/40 px-4 py-2.5 text-[11.5px] text-muted">
            该项目在审计中未提供「{role === 'server' ? '服务端' : '客户端'}」角色的完整实现，
            因此这里不提供虚构的操作入口。
          </div>
        )}
      </Card>

      {/* ============================================================ 高级诊断 */}
      <Card>
        <details className="group">
          <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-4 py-3 text-[12.5px] font-medium [&::-webkit-details-marker]:hidden">
            <span className="flex min-w-0 items-center gap-2">
              <Wrench size={13} className="shrink-0 text-muted" />
              <span className="truncate">高级诊断（路径 / 单元 / 节点索引 / 原始任务 / 能力矩阵）</span>
            </span>
            <span className="flex shrink-0 items-center gap-2 text-[10.5px] text-muted">
              {ptyLoaded ? `${interactive.length} 个交互动作` : '读取动作清单…'}
              <ChevronDown size={14} className="transition-transform group-open:rotate-180" />
            </span>
          </summary>

          <div className="border-t border-line/70 pb-1">
            {/* 路径与单元 */}
            <DetailSection title="路径与单元" hint="原项目持有配置；这里只是索引">
              <div className="space-y-0.5 px-4 py-2">
                <KV k="安装目录" v={core?.install_dir ?? '—'} mono />
                <KV k="配置位置" v={core?.config_path ?? '—'} mono />
                <KV k="服务单元" v={core?.service_name ?? '—'} mono />
                <KV k="项目版本" v={core?.project_version ?? '—'} mono />
                <KV k="内核版本" v={core?.engine_version ?? '—'} mono />
                <KV k="配置校验" v={core?.config_valid == null ? '—'
                  : core.config_valid ? <Badge tone="ok">通过</Badge> : <Badge tone="bad">失败</Badge>} />
                <KV k="最后检查" v={core?.last_check ? timeAgo(core.last_check) : '—'} />
              </div>
            </DetailSection>

            {/* 节点索引（技术字段在主视图里隐藏） */}
            <DetailSection title="节点索引"
              hint={`${nodes.length} 个（索引数据，真实配置由 ${project.name} 持有）`}>
              {!host ? (
                <div className="px-4 py-2 text-[11px] text-muted">请先选择主机</div>
              ) : nodes.length === 0 ? (
                <div className="px-4 py-2 text-[11px] text-muted">没有节点索引；在终端里创建后刷新。</div>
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
            </DetailSection>

            {/* 最近任务（原始动作 ID） */}
            <DetailSection title="最近任务" hint="含原始 action id，排障用">
              {tasks.length === 0 ? (
                <div className="px-4 py-2 text-[11px] text-muted">没有任务</div>
              ) : (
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
            </DetailSection>

            {/* 交互动作：只能去终端 */}
            <DetailSection title="交互式菜单（终端）"
              hint={`只打开网页终端运行原项目菜单，不渲染参数表单（${interactive.length} 个）`}>
              {interactive.length === 0 ? (
                <div className="px-4 py-2 text-[11px] text-muted">
                  没有登记 pty 动作{ptyLoaded ? '' : '（或动作清单不可用）'}。
                </div>
              ) : (
                <div className="grid gap-1.5 px-4 py-2.5 sm:grid-cols-2">
                  {interactive.map((a) => (
                    <button key={a.id} onClick={() => openAction(a)}
                      className="flex items-center justify-between gap-2 rounded-md bg-bg/60 px-2.5 py-1.5 text-left transition-colors hover:bg-elevated/70">
                      <span className="flex min-w-0 items-center gap-1.5">
                        <SquareTerminal size={12} className="shrink-0 text-muted" />
                        <span className="truncate text-[11.5px]">{a.title}</span>
                      </span>
                      <span className="shrink-0 font-mono text-[10px] text-muted">{a.risk}</span>
                    </button>
                  ))}
                </div>
              )}
            </DetailSection>

            {/* 能力矩阵 */}
            <DetailSection title="适配能力矩阵"
              hint="来自审计结论，未验证的能力不会伪装成可用">
              <div className="mt-1 divide-y divide-line/60">
                {Object.entries(project.capabilities).map(([k, v]) => {
                  const status = String(v?.status ?? 'unknown')
                  const tone: Tone = status === 'supported' ? 'ok'
                    : status === 'experimental' ? 'warn'
                      : status === 'absent' ? 'neutral' : 'info'
                  return (
                    <div key={k} className="px-4 py-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[11px] text-muted">{k}</span>
                        <Badge tone={tone}>{status}</Badge>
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
                {Object.keys(project.capabilities).length === 0 && (
                  <div className="px-4 py-2 text-[11px] text-muted">审计未给出能力矩阵</div>
                )}
              </div>
            </DetailSection>

            {/* 协议完整列表 */}
            <DetailSection title="协议完整列表" hint="依据原项目实际脚本">
              <div className="flex flex-wrap gap-1.5 px-4 py-2.5">
                {protocols.length
                  ? protocols.map((p) => <Badge key={p} tone="info">{p}</Badge>)
                  : <span className="text-[11px] text-muted">无</span>}
              </div>
            </DetailSection>

            {/* 批量（非交互）：参数表单直接下发任务 */}
            {batchActions.length > 0 && (
              <DetailSection title="批量（非交互）"
                hint="不需要终端：填参数后由任务执行器运行">
                <div className="grid gap-1.5 px-4 py-2.5 sm:grid-cols-2">
                  {batchActions.map((a) => (
                    <button key={a.id} onClick={() => setRunner(a)}
                      className="flex items-center justify-between gap-2 rounded-md bg-bg/60 px-2.5 py-1.5 text-left transition-colors hover:bg-elevated/70">
                      <span className="flex min-w-0 items-center gap-1.5">
                        <FileText size={12} className="shrink-0 text-muted" />
                        <span className="truncate text-[11.5px]">{a.title}</span>
                      </span>
                      <span className="flex shrink-0 items-center gap-1">
                        <Badge tone="info">批量</Badge>
                        <span className="font-mono text-[10px] text-muted">{a.risk}</span>
                      </span>
                    </button>
                  ))}
                </div>
              </DetailSection>
            )}

            {/* 其他非交互动作 */}
            {others.length > 0 && (
              <DetailSection title="其它非交互动作"
                hint={`都调用 ${project.name} 原项目入口；需要交互的动作只在上面的终端里运行`}>
                <div className="mt-1 divide-y divide-line/60">
                  {others.map((g) => (
                    <div key={g.key} className="px-4 py-2.5">
                      <div className="mb-1.5 flex items-center gap-1.5 text-[10.5px] font-semibold uppercase tracking-wider text-muted">
                        {g.icon} {g.label}
                      </div>
                      <div className="grid gap-1.5 sm:grid-cols-2">
                        {g.items.map((a) => (
                          <button key={a.id} onClick={() => setRunner(a)}
                            className="flex items-center justify-between gap-2 rounded-md bg-bg/60 px-2.5 py-1.5 text-left transition-colors hover:bg-elevated/70">
                            <span className="truncate text-[11.5px]">{a.title}</span>
                            <span className="shrink-0 font-mono text-[10px] text-muted">{a.risk}</span>
                          </button>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </DetailSection>
            )}

            {/* 审计备注 */}
            <DetailSection title="审计备注" hint={project.notes ? undefined : '无'}>
              {project.notes && (
                <div className="whitespace-pre-wrap px-4 py-2.5 text-[11.5px] leading-relaxed text-muted">
                  {project.notes}
                </div>
              )}
            </DetailSection>

            {/* 原项目仓库 */}
            <DetailSection title="原项目仓库">
              <div className="px-4 py-2.5">
                <a href={project.repository} target="_blank" rel="noreferrer"
                  className="inline-flex items-center gap-1 break-all text-[11.5px] text-accent hover:underline">
                  {project.repository.replace('https://github.com/', '')}
                  <ExternalLink size={11} className="shrink-0" />
                </a>
              </div>
            </DetailSection>

            {/* 角色说明 */}
            {project.roles[role]?.notes && (
              <DetailSection title="角色说明">
                <div className="whitespace-pre-wrap px-4 py-2.5 text-[11.5px] leading-relaxed text-muted">
                  {project.roles[role].notes}
                </div>
              </DetailSection>
            )}
          </div>
        </details>
      </Card>

      <ActionRunner open={!!runner} onClose={() => setRunner(null)} action={runner}
        projectId={projectId} role={role} hosts={hosts} defaultHostId={hostId}
        onDispatched={(id) => { setTaskId(id); void load(); setTimeout(() => void refreshHosts(), 2500) }} />
      <TaskDrawer taskId={taskId} onClose={() => { setTaskId(null); void load(); void refreshHosts() }} />
    </div>
  )
}
