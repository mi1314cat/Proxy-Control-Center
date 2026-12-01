import React, { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, ArrowRight, FileCheck2, ListChecks, MonitorSmartphone,
  RefreshCw, Server, SquareTerminal, Terminal as TerminalIcon,
} from 'lucide-react'
import { api, type Role } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, ProjectMark, Spinner,
} from '../components/ui'

/* /api/pty/actions 的轻量视图（只用来判断「创建」是不是交互菜单 + 预览菜单标题） */
interface PtyActionLite {
  project_id: string
  project_name: string
  action_id: string
  title: string
  role: string
  risk: string
}

/**
 * 创建节点入口。
 *
 * 这里不再生成参数表单、也不下发任务：
 *   主机 → 项目 → 角色 → 打开终端工作区（/console）
 * 原项目脚本的「创建节点」菜单在真实 PTY 里运行，交互问题由用户在终端里回答。
 * 只有校验 / 备份 / 日志 / 服务启停这类非交互动作仍在内核详情里以动作执行。
 */
export default function Create() {
  const navigate = useNavigate()
  const { projects, hosts } = useStore()

  const [actions, setActions] = useState<PtyActionLite[]>([])
  const [loadingActions, setLoadingActions] = useState(true)
  const [actionErr, setActionErr] = useState('')

  const [hostId, setHostId] = useState('')
  const [projectId, setProjectId] = useState('')
  const [role, setRole] = useState<Role>('server')

  const usableHosts = useMemo(() => hosts.filter((h) => !!h.exec), [hosts])
  const kernelProjects = useMemo(() => projects.filter((p) => p.kind !== 'service'), [projects])

  const loadActions = async () => {
    setLoadingActions(true)
    setActionErr('')
    try {
      const r = await api.get<{ actions: PtyActionLite[] }>('/api/pty/actions')
      setActions(r.actions ?? [])
    } catch (e) {
      setActionErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoadingActions(false)
    }
  }
  useEffect(() => { void loadActions() }, [])

  /* 默认值：优先在线主机 / 有交互菜单的项目。 */
  useEffect(() => {
    setHostId((cur) => {
      if (cur && usableHosts.some((h) => h.id === cur)) return cur
      return (usableHosts.find((h) => h.online) ?? usableHosts[0])?.id ?? ''
    })
  }, [usableHosts])

  useEffect(() => {
    setProjectId((cur) => {
      if (cur && kernelProjects.some((p) => p.id === cur)) return cur
      const withMenu = kernelProjects.find((p) => actions.some((a) => a.project_id === p.id))
      return withMenu?.id ?? kernelProjects[0]?.id ?? ''
    })
  }, [kernelProjects, actions])

  const host = usableHosts.find((h) => h.id === hostId) ?? null
  const project = kernelProjects.find((p) => p.id === projectId) ?? null

  const projectActions = useMemo(
    () => actions.filter((a) => a.project_id === projectId),
    [actions, projectId],
  )
  const roleActions = useMemo(
    () => projectActions.filter((a) => a.role === role || a.role === 'any'),
    [projectActions, role],
  )
  const createAction = useMemo(
    () => roleActions.find((a) => a.action_id === 'node.create')
      ?? roleActions.find((a) => a.action_id === 'node.batch_create')
      ?? null,
    [roleActions],
  )

  const menuLine = roleActions.length
    ? roleActions.map((a) => a.title).join('、')
    : ''

  const canOpen = Boolean(hostId && projectId) && (actionErr ? true : roleActions.length > 0)

  const coreHref = projectId
    ? `/cores/${encodeURIComponent(projectId)}${hostId ? `?host=${encodeURIComponent(hostId)}` : ''}`
    : '/cores'

  const openWorkspace = () => {
    if (!hostId || !projectId) return
    const q = new URLSearchParams({ host: hostId, project: projectId, role, intent: 'create' })
    if (createAction) q.set('action', createAction.action_id)
    navigate(`/console?${q.toString()}`)
  }

  const pickProject = (id: string) => {
    setProjectId(id)
    const p = kernelProjects.find((x) => x.id === id)
    if (p && !p.roles?.[role]?.supported) {
      setRole(p.roles?.server?.supported ? 'server' : 'client')
    }
  }

  const installedFor = (h: typeof host, r: Role) => Boolean(
    h?.cores?.some((c) => c.project_id === projectId && c.role === r && c.installed),
  )

  return (
    <div className="mx-auto max-w-5xl space-y-4">
      <Card>
        <CardHeader
          icon={<SquareTerminal size={15} className="text-accent" />}
          title="创建节点"
          subtitle="选择主机 → 项目 → 角色，然后在独立终端工作区里打开原项目操作菜单"
          right={loadingActions
            ? <Badge tone="neutral"><Spinner className="h-3 w-3" /> 读取菜单</Badge>
            : actionErr
              ? <Badge tone="warn">菜单清单不可用</Badge>
              : <Badge tone="neutral">{projectActions.length} 个交互菜单</Badge>}
        />

        <div className="grid gap-4 p-4 lg:grid-cols-3">
          {/* ------------------------------------------------------- 1 主机 */}
          <section className="min-w-0">
            <StepHead n={1} title="目标主机" hint="本机或 SSH 执行器都走同一套 PTY" />
            <div className="space-y-1.5">
              {usableHosts.map((h) => (
                <button
                  key={h.id}
                  type="button"
                  onClick={() => setHostId(h.id)}
                  className={clsx(
                    'flex w-full items-start gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors',
                    hostId === h.id ? 'border-accent bg-accent/8' : 'border-line hover:bg-elevated/50',
                  )}
                >
                  <Server size={14} className="mt-0.5 shrink-0 text-muted" />
                  <span className="min-w-0 flex-1">
                    <span className="flex flex-wrap items-center gap-1.5">
                      <span className="truncate text-[12.5px] font-medium">{h.name}</span>
                      {h.online ? <Badge tone="ok" dot>在线</Badge> : <Badge tone="bad" dot>离线</Badge>}
                      <Badge tone="neutral">{h.exec?.transport === 'ssh' ? 'SSH' : '本机'}</Badge>
                    </span>
                    <span className="mt-0.5 block truncate text-[10.5px] text-muted">
                      {h.os ?? '—'} · {h.ipv4 ?? h.address ?? '—'}
                    </span>
                  </span>
                </button>
              ))}
              {usableHosts.length === 0 && (
                <div className="rounded-lg border border-dashed border-line px-3 py-4 text-[11.5px] leading-relaxed text-muted">
                  还没有配置执行方式的主机。
                  <Link className="ml-1 text-accent hover:underline" to="/hosts">去主机管理添加</Link>
                </div>
              )}
            </div>
          </section>

          {/* ------------------------------------------------------- 2 项目 */}
          <section className="min-w-0">
            <StepHead n={2} title="项目" hint="每个项目有自己的原项目菜单" />
            <div className="space-y-1.5">
              {kernelProjects.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => pickProject(p.id)}
                  className={clsx(
                    'flex w-full items-start gap-2 rounded-lg border px-2.5 py-2 text-left transition-colors',
                    projectId === p.id ? 'border-accent bg-accent/8' : 'border-line hover:bg-elevated/50',
                  )}
                >
                  <ProjectMark projectId={p.id} name={p.name} size="sm" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[12.5px] font-medium">{p.name}</span>
                    <span className="mt-0.5 line-clamp-2 block text-[10.5px] leading-relaxed text-muted">
                      {p.summary}
                    </span>
                  </span>
                </button>
              ))}
              {kernelProjects.length === 0 && (
                <div className="rounded-lg border border-dashed border-line px-3 py-4 text-[11.5px] text-muted">
                  清单里还没有项目。
                </div>
              )}
            </div>
          </section>

          {/* ------------------------------------------------------- 3 角色 */}
          <section className="min-w-0">
            <StepHead n={3} title="角色" hint="服务端与客户端是两个独立对象" />
            <div className="space-y-1.5">
              {(['server', 'client'] as const).map((r) => {
                const supported = Boolean(project?.roles?.[r]?.supported)
                return (
                  <button
                    key={r}
                    type="button"
                    disabled={!supported}
                    onClick={() => setRole(r)}
                    className={clsx(
                      'w-full rounded-lg border px-2.5 py-2 text-left transition-colors disabled:opacity-40',
                      role === r ? 'border-accent bg-accent/8' : 'border-line hover:bg-elevated/50',
                    )}
                  >
                    <span className="flex flex-wrap items-center gap-1.5">
                      {r === 'server'
                        ? <Server size={13} className="shrink-0 text-muted" />
                        : <MonitorSmartphone size={13} className="shrink-0 text-muted" />}
                      <span className="text-[12.5px] font-medium">{r === 'server' ? '服务端' : '客户端'}</span>
                      {supported
                        ? <Badge tone="neutral">支持</Badge>
                        : <Badge tone="warn">项目不支持</Badge>}
                      {installedFor(host, r) && <Badge tone="ok">已安装</Badge>}
                    </span>
                    <span className="mt-0.5 block truncate text-[10.5px] text-muted">
                      {project?.roles?.[r]?.service_name ?? '—'} · {project?.roles?.[r]?.protocols?.length ?? 0} 个协议
                    </span>
                  </button>
                )
              })}
            </div>
          </section>
        </div>

        {/* ------------------------------------------------------- 说明 + 打开 */}
        <div className="flex flex-col gap-3 border-t border-line/70 p-4 lg:flex-row lg:items-start lg:justify-between">
          <div className="min-w-0 space-y-1 text-[11.5px] leading-relaxed text-muted">
            <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-ink">
              <TerminalIcon size={13} className="shrink-0 text-accent" />
              <span className="font-medium">
                {project ? `原项目菜单将提供：${menuLine || '（未登记）'}` : '选择项目后可预览原项目菜单'}
              </span>
            </div>
            <p>
              打开后会在真实 PTY 里运行 {project?.name ?? '所选项目'} 的原项目脚本；
              创建节点、填写参数、风险确认全部在终端里完成，控制中心不会代替你回答。
            </p>
            {actionErr && (
              <p className="flex items-start gap-1.5 text-amber-300">
                <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                菜单清单读取失败（{actionErr}）。仍可打开终端，菜单会在服务端创建会话时再次校验。
              </p>
            )}
            {!createAction && project && roleActions.length > 0 && (
              <p className="flex items-start gap-1.5 text-amber-300">
                <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                该项目在清单里没有「交互式创建」入口（node.create 是非交互动作）。
                终端里仍可运行上面这些已登记菜单；要把创建也搬进终端，需要补一条 pty 类型的 node.create。
              </p>
            )}
            {!actionErr && roleActions.length === 0 && project && (
              <p className="flex items-start gap-1.5 text-amber-300">
                <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                该项目 / 角色在清单里还没有登记 pty 菜单，需先在项目清单里补充交互动作。
              </p>
            )}
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn-outline btn-sm"
              onClick={() => void loadActions()}
              disabled={loadingActions}
            >
              {loadingActions ? <Spinner className="h-3 w-3" /> : <RefreshCw size={12} />} 刷新菜单
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={openWorkspace}
              disabled={!canOpen}
              title={canOpen ? '打开独立终端工作区' : '先选择主机、项目，并确认有可用交互菜单'}
            >
              打开终端工作区 <ArrowRight size={14} />
            </button>
          </div>
        </div>
      </Card>

      {host && project && !createAction && !actionErr && roleActions.length === 0 && (
        <Card>
          <EmptyState
            icon={<SquareTerminal size={20} />}
            title="没有可用的交互菜单"
            hint={`${project.name} 的「创建节点」在当前清单里是非交互动作。非交互检查仍在内核详情里执行。`}
            action={<Link className="btn-outline btn-sm" to={coreHref}>打开内核详情</Link>}
          />
        </Card>
      )}

      {/* 非交互动作仍然留在内核详情，不放参数表单到这个向导里 */}
      <Card>
        <CardHeader
          icon={<ListChecks size={14} />}
          title="非交互检查"
          subtitle="这些动作不需要终端：校验 / 备份 / 日志 / 服务启停，在内核详情里直接执行"
        />
        <div className="grid gap-2 p-4 sm:grid-cols-3">
          <ActionLink to={coreHref} icon={<FileCheck2 size={13} />} title="配置检查与备份" hint="config.validate / config.backup" />
          <ActionLink to={coreHref} icon={<Server size={13} />} title="服务启停" hint="service.start / stop / restart" />
          <ActionLink to={coreHref} icon={<ListChecks size={13} />} title="日志与诊断" hint="logs.view / system.diag" />
        </div>
      </Card>
    </div>
  )
}

function StepHead({ n, title, hint }: { n: number; title: string; hint: string }) {
  return (
    <div className="mb-2">
      <div className="flex items-center gap-2">
        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-line text-[10px] font-semibold text-muted">
          {n}
        </span>
        <span className="text-[12.5px] font-semibold">{title}</span>
      </div>
      <div className="mt-0.5 pl-7 text-[10.5px] leading-relaxed text-muted/85">{hint}</div>
    </div>
  )
}

function ActionLink({ to, icon, title, hint }: {
  to: string; icon: React.ReactNode; title: string; hint: string
}) {
  return (
    <Link
      to={to}
      className="flex items-start gap-2 rounded-lg border border-line px-2.5 py-2 transition-colors hover:bg-elevated/60"
    >
      <span className="mt-0.5 shrink-0 text-muted">{icon}</span>
      <span className="min-w-0">
        <span className="block text-[12px] font-medium">{title}</span>
        <span className="mt-0.5 block truncate font-mono text-[10px] text-muted">{hint}</span>
      </span>
    </Link>
  )
}
