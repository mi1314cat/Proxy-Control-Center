import React, { useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, ChevronDown, ExternalLink, FileText, Layers, Network, Play,
  Plus, RefreshCw, ShieldCheck, Square, Wrench,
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
// 已经提到第一层做成大按钮的操作，不再重复出现在「其他操作」里
const PROMOTED = new Set([
  'node.create', 'node.batch_create', 'config.validate',
  'service.start', 'service.stop', 'service.restart',
])

const GROUPS: { key: string; label: string; icon: React.ReactNode }[] = [
  { key: 'lifecycle', label: '安装与生命周期', icon: <Wrench size={12} /> },
  { key: 'service', label: '服务管理', icon: <Play size={12} /> },
  { key: 'config', label: '配置与备份', icon: <FileText size={12} /> },
  { key: 'nodes', label: '节点', icon: <Network size={12} /> },
  { key: 'sharing', label: '分享', icon: <Layers size={12} /> },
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

/** 第一层的大按钮：无边框、可点面积大。 */
function MainBtn({ icon, label, onClick, to, tone = 'default', disabled, hint }: {
  icon: React.ReactNode
  label: string
  onClick?: () => void
  to?: string
  tone?: 'primary' | 'default'
  disabled?: boolean
  hint?: string
}) {
  const cls = clsx(
    'flex items-center justify-center gap-2 rounded-lg px-3 py-3 text-[13px] font-medium',
    'transition-colors focus-ring',
    tone === 'primary'
      ? 'bg-accent/15 text-accent hover:bg-accent/25'
      : 'bg-elevated text-ink hover:bg-elevated/70',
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

function Metric({ label, value, mono }: { label: string; value: React.ReactNode; mono?: boolean }) {
  return (
    <div className="px-4 py-2.5">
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
  const { projects, hosts, refreshHosts } = useStore()
  const { push } = useToast()

  const project = projects.find((p) => p.id === projectId)
  const role: 'server' = 'server'
  const hostId = sp.get('host') ?? hosts[0]?.id ?? ''

  const [cores, setCores] = useState<CoreState[]>([])
  const [nodes, setNodes] = useState<NodeRow[]>([])
  const [tasks, setTasks] = useState<TaskRow[]>([])
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [errOpen, setErrOpen] = useState(false)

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
  const findAction = (id: string) => actions.find((a) => a.id === id) ?? null
  const others = GROUPS.map((g) => ({
    ...g, items: actions.filter((a) => a.group === g.key && !PROMOTED.has(a.id)),
  })).filter((g) => g.items.length)

  const protocols = project.roles[role]?.protocols ?? []
  const nodeCount = core?.node_count ?? 0
  const protocolCount = protocols.length

  const configAction = findAction('config.validate')
  const startAction = findAction('service.start')
  const stopAction = findAction('service.stop')
  const restartAction = findAction('service.restart')

  const goConsole = () => {
    if (!hostId) { push('err', '请先选择主机'); return }
    window.location.assign(
      `/console?project=${encodeURIComponent(project.id)}&host=${encodeURIComponent(hostId)}`)
  }

  return (
    <div className="space-y-4">
      {/* ============================================================ 第一层 */}
      <Card>
        {/* 内核名 + 状态词 + 主机选择 */}
        <div className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex min-w-0 items-center gap-3">
            <ProjectMark projectId={project.id} name={project.name} size="lg" />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2.5">
                <h1 className="text-[15px] font-semibold leading-tight">{project.name}</h1>
                <StatusWord installed={!!core?.installed} state={core?.service_status} />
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

        {/* 关键数字 */}
        <div className="grid grid-cols-3 divide-x divide-line/60 border-t border-line/70">
          <Metric label="节点数" value={nodeCount || nodes.length} />
          <Metric label="协议数" value={protocolCount} />
          <Metric label="引擎版本" value={shortVersion(core?.engine_version)} mono />
        </div>

        {/* 主操作 */}
        <div className="space-y-2 border-t border-line/70 p-4">
          <div className="grid grid-cols-2 gap-2">
            <MainBtn tone="primary" label="创建节点" icon={<Plus size={14} />}
              onClick={goConsole} hint="在交互终端里创建节点"
              disabled={!hostId} />
            <MainBtn tone="primary" label="一键全协议" icon={<Layers size={14} />}
              onClick={goConsole} hint="在交互终端里批量生成全部协议节点"
              disabled={!hostId} />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <MainBtn label="节点管理" icon={<Network size={14} />}
              to={`/nodes?project=${encodeURIComponent(project.id)}&host=${encodeURIComponent(hostId)}`}
              disabled={!hostId} />
            <MainBtn label="配置检测" icon={<ShieldCheck size={14} />}
              onClick={() => configAction && setRunner(configAction)}
              disabled={!configAction} hint={configAction ? undefined : '原项目未提供配置校验'} />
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

      {/* 节点列表（精简表格） */}
      <Card>
        <CardHeader title="节点"
          subtitle={`${nodes.length} 个（索引数据，真实配置由 ${project.name} 持有）`}
          right={<Link className="btn-ghost btn-sm" to={`/nodes?project=${encodeURIComponent(project.id)}&host=${encodeURIComponent(hostId)}`}>
            在节点页打开
          </Link>} />
        {!host ? (
          <EmptyState title="请先选择主机" />
        ) : nodes.length === 0 ? (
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

      {/* 最近任务 */}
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

      {/* ============================================================ 第二层：高级诊断 */}
      <Card>
        <details className="group">
          <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-4 py-3 text-[12.5px] font-medium [&::-webkit-details-marker]:hidden">
            <span className="flex min-w-0 items-center gap-2">
              <Wrench size={13} className="shrink-0 text-muted" />
              <span className="truncate">高级诊断（路径 / 单元 / 能力矩阵 / 审计备注）</span>
            </span>
            <ChevronDown size={14}
              className="shrink-0 text-muted transition-transform group-open:rotate-180" />
          </summary>

          <div className="border-t border-line/70 pb-1">
            {/* 路径与单元 */}
            <DetailSection title="路径与单元">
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

            {/* 其他操作 */}
            {others.length > 0 && (
              <DetailSection title="其他操作" hint={`所有操作都调用 ${project.name} 原项目入口`}>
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

            {/* 角色说明（原本在顶部，属于审计信息） */}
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
