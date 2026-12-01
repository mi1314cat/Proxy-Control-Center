import React, { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  ArrowLeft, ArrowRight, FileText, ListChecks, RefreshCw, Server, SquareTerminal,
  Wrench, Zap,
} from 'lucide-react'
import { api, KERNELS, KERNEL_LABEL, type ActionDef } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, EmptyState, ProjectMark, Spinner, useToast,
} from '../components/ui'
import { ActionRunner, TaskDrawer } from '../components/ActionRunner'

interface PtyActionLite {
  project_id: string
  action_id: string
  title: string
  role: string
  risk: string
}

/**
 * 协议工作台：只做「批量/非交互」与「交互式菜单」的入口分流。
 *
 * - 交互式菜单（node.create / node.batch_create / core.install.* …）没有参数，
 *   统一去 /console 的独立终端工作区，在原项目菜单里回答。
 * - *.batch 与其它非交互动作才显示参数表单（ActionRunner），并明确标注
 *   「批量/非交互：不需要终端」。
 */
export default function Studio() {
  const { projects, hosts } = useStore()
  const navigate = useNavigate()
  const { push } = useToast()

  const [kernel, setKernel] = useState<string | null>(null)
  const [hostId, setHostId] = useState('')
  const [pty, setPty] = useState<PtyActionLite[]>([])
  const [loadingPty, setLoadingPty] = useState(true)
  const [ptyErr, setPtyErr] = useState('')
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)

  const loadPty = async () => {
    setLoadingPty(true)
    setPtyErr('')
    try {
      const r = await api.get<{ actions: PtyActionLite[] }>('/api/pty/actions')
      setPty(r.actions ?? [])
    } catch (e) {
      setPtyErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoadingPty(false)
    }
  }
  useEffect(() => { void loadPty() }, [])

  const usableHosts = useMemo(() => hosts.filter((h) => !!h.exec), [hosts])
  const host = usableHosts.find((h) => h.id === hostId) ?? null
  const project = projects.find((p) => p.id === kernel) ?? null
  const role = 'server' as const

  const actions = useMemo(
    () => (project?.actions ?? []).filter((a) => a.role === role || a.role === 'any'),
    [project],
  )
  const ptyKeys = useMemo(
    () => new Set(pty.map((a) => `${a.project_id}/${a.action_id}`)),
    [pty],
  )
  const interactive = useMemo(
    () => actions.filter((a) => ptyKeys.has(`${project?.id}/${a.id}`)),
    [actions, ptyKeys, project],
  )
  const batchActions = useMemo(
    () => actions.filter((a) => !ptyKeys.has(`${project?.id}/${a.id}`) && a.id.endsWith('.batch')),
    [actions, ptyKeys, project],
  )

  const openConsole = (a?: ActionDef) => {
    if (!project || !hostId) return
    const q = new URLSearchParams({ host: hostId, project: project.id, role })
    if (a) q.set('action', a.id)
    navigate(`/console?${q.toString()}`)
  }

  const coreHref = project
    ? `/cores/${encodeURIComponent(project.id)}${hostId ? `?host=${encodeURIComponent(hostId)}` : ''}`
    : '/cores'

  /* ---------------------------------------------------------------- 第一步：选内核 */
  if (!kernel) {
    return (
      <div className="mx-auto max-w-4xl space-y-4">
        <Card>
          <CardHeader title="协议工作台"
            subtitle="先选一个内核；交互式创建走终端，批量任务走参数表单 + 任务执行器" />
          <div className="grid gap-3 p-4 sm:grid-cols-2">
            {KERNELS.map((k) => {
              const p = projects.find((x) => x.id === k)
              const installed = hosts.flatMap((h) => h.cores ?? [])
                .filter((c) => c.project_id === k && c.role === 'server' && c.installed).length
              return (
                <button key={k} onClick={() => { setKernel(k); setHostId('') }}
                  className="group flex items-start gap-3 rounded-xl border border-line p-4 text-left transition-colors hover:border-accent/50 hover:bg-elevated/50">
                  <ProjectMark projectId={k} name={KERNEL_LABEL[k]} size="lg" />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="text-[13.5px] font-semibold">{KERNEL_LABEL[k]}</span>
                      {installed > 0
                        ? <Badge tone="ok">{installed} 台已装</Badge>
                        : <Badge tone="neutral">未安装</Badge>}
                    </div>
                    <div className="mt-0.5 line-clamp-2 text-[11px] leading-relaxed text-muted">
                      {p?.summary}
                    </div>
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {(p?.roles?.server?.protocols ?? []).slice(0, 6).map((x) => (
                        <span key={x} className="rounded bg-bg px-1.5 py-0.5 font-mono text-[10px] text-muted">
                          {x}
                        </span>
                      ))}
                    </div>
                  </div>
                  <ArrowRight size={15} className="mt-1 shrink-0 text-muted group-hover:text-accent" />
                </button>
              )
            })}
          </div>
        </Card>
      </div>
    )
  }

  /* ---------------------------------------------------------------- 第二步：分流 */
  return (
    <div className="mx-auto max-w-5xl space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <button className="btn-ghost btn-sm" onClick={() => { setKernel(null); setHostId('') }}>
          <ArrowLeft size={13} /> 换个内核
        </button>
        <ProjectMark projectId={kernel} name={project?.name} size="sm" />
        <span className="text-[13px] font-semibold">{project?.name}</span>
        <Badge tone="accent">服务端</Badge>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-1.5 text-[11px] text-muted">
            目标主机
            <select className="input w-auto min-w-[11rem] py-1.5 text-[12px]" value={hostId}
              onChange={(e) => setHostId(e.target.value)}>
              <option value="">— 选择目标主机 —</option>
              {usableHosts.map((h) => (
                <option key={h.id} value={h.id}>
                  {h.name}（{h.exec?.transport === 'ssh' ? 'SSH' : '本机'}{h.online ? '' : ' · 离线'}）
                </option>
              ))}
            </select>
          </label>
          <button className="btn-outline btn-sm" onClick={() => void loadPty()} disabled={loadingPty}>
            {loadingPty ? <Spinner className="h-3 w-3" /> : <RefreshCw size={12} />} 刷新
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-muted">
        <Server size={12} />
        目标主机：
        <b className="text-ink">
          {host ? `${host.name}（${host.exec?.transport === 'ssh' ? 'SSH' : '本机'}）` : '未选择'}
        </b>
        <span>· 所有动作都在该主机上执行</span>
        {!hostId && <span className="text-amber-300">先选择目标主机，按钮才会启用。</span>}
        {ptyErr && <span className="text-amber-300">交互动作清单不可用：{ptyErr}</span>}
      </div>

      {/* ---------------------------------------------------- 交互式菜单 */}
      <Card>
        <CardHeader
          icon={<SquareTerminal size={14} className="text-accent" />}
          title={<span className="flex flex-wrap items-center gap-2">交互式菜单
            <Badge tone="accent">终端</Badge></span>}
          subtitle="菜单驱动、不需要参数：打开独立终端工作区，在原项目菜单里回答"
          right={(
            <button className="btn-outline btn-sm" onClick={() => openConsole()} disabled={!hostId}>
              打开终端工作区 <ArrowRight size={12} />
            </button>
          )}
        />
        {interactive.length === 0 ? (
          <EmptyState icon={<SquareTerminal size={18} />} title="没有可用的交互式菜单"
            hint={ptyErr
              ? '交互动作清单读取失败；稍后重试，或直接打开终端工作区。'
              : `${project?.name} 的清单里还没有登记 pty 菜单。`} />
        ) : (
          <div className="grid gap-1.5 p-4 sm:grid-cols-2">
            {interactive.map((a) => (
              <button key={a.id} onClick={() => openConsole(a)} disabled={!hostId}
                className="flex items-center justify-between gap-2 rounded-lg border border-line px-3 py-2 text-left transition-colors hover:bg-elevated/60 disabled:opacity-45">
                <span className="flex min-w-0 items-center gap-2">
                  <SquareTerminal size={13} className="shrink-0 text-muted" />
                  <span className="min-w-0">
                    <span className="block truncate text-[12px] font-medium">{a.title}</span>
                    <span className="mt-0.5 block font-mono text-[10px] text-muted">{a.id}</span>
                  </span>
                </span>
                <span className="shrink-0 font-mono text-[10px] text-muted">{a.risk}</span>
              </button>
            ))}
          </div>
        )}
        <div className="border-t border-line/70 px-4 py-2 text-[10.5px] leading-relaxed text-muted">
          交互动作不渲染参数表单；需要参数的动作会以 <span className="font-mono">*.batch</span> 出现在下面。
        </div>
      </Card>

      {/* ---------------------------------------------------- 批量（非交互） */}
      <Card>
        <CardHeader
          icon={<Zap size={14} className="text-accent" />}
          title={<span className="flex flex-wrap items-center gap-2">批量（非交互）
            <Badge tone="info">不需要终端</Badge></span>}
          subtitle="填写参数后由任务执行器运行原项目脚本，不占用终端"
        />
        {batchActions.length === 0 ? (
          <EmptyState icon={<FileText size={18} />} title="没有登记批量变体"
            hint={`${project?.name} 当前清单里没有 *.batch 非交互动作；批量创建请在终端菜单里选择。`} />
        ) : (
          <div className="divide-y divide-line/60">
            {batchActions.map((a) => (
              <div key={a.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5"
                title={a.description || undefined}>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="truncate text-[12.5px] font-medium">{a.title}</span>
                    <Badge tone="info">批量</Badge>
                    <span className="font-mono text-[10px] text-muted">{a.risk}</span>
                  </div>
                  <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
                    批量/非交互动作：点击「填写参数」查看参数契约。
                  </div>
                </div>
                <button className="btn-outline btn-sm shrink-0"
                  onClick={() => { setRunner(a); push('ok', '参数表单是批量/非交互动作：不需要终端') }}
                  disabled={!hostId}>
                  填写参数 <ArrowRight size={12} />
                </button>
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card>
        <CardHeader icon={<ListChecks size={14} />} title="其它非交互动作"
          subtitle="校验 / 备份 / 日志 / 服务启停等：在内核详情里执行，同样不需要终端" />
        <div className="flex flex-wrap items-center gap-2 px-4 py-3">
          <Link className="btn-outline btn-sm" to={coreHref}>
            <Wrench size={12} /> 打开内核详情
          </Link>
          <span className="text-[10.5px] leading-relaxed text-muted">
            客户端操作在「客户端」页以明确的目标主机进行。
          </span>
        </div>
      </Card>

      <ActionRunner open={!!runner} onClose={() => setRunner(null)} action={runner}
        projectId={kernel} role={role} hosts={hosts} defaultHostId={hostId}
        onDispatched={(id) => setTaskId(id)} />
      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </div>
  )
}
