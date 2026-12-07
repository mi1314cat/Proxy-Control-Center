import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  AlertTriangle, ArrowUpCircle, CheckCircle2, CircleSlash, Download, RefreshCw,
  ServerCog, ShieldCheck, TerminalSquare, Trash2,
} from 'lucide-react'
import { api, fmtTime, KERNEL_LABEL, type ActionDef, type CoreState, type Host, type ProjectDef } from '../lib/api'
import { useStore } from '../lib/store'
import { actionTarget, consoleUrl } from '../lib/consoleNav'
import { Badge, Card, CardHeader, ProjectMark, Spinner, StatusPill, useToast } from '../components/ui'
import { ActionRunner, TaskDrawer } from './ActionRunner'

/** 三个完整管理内核；HY2 不在安装面板内（用户自行 SSH 管理，未安装则不显示） */
const MANAGED = ['xray', 'mihomo', 'sing-box'] as const

interface Row {
  kernel: string
  installed: boolean
  version: string
  status: string
  nodeCount: number
  lastCheck: number | null
  action: ActionDef | null
  actionId: string
  /** 更新内核：`core.update_kernel`（没有就不给按钮，而是置灰写原因） */
  update: ActionDef | null
  uninstallId: string
}

function terminalState(s: string): boolean {
  return ['succeeded', 'failed', 'cancelled', 'timeout'].includes((s || '').toLowerCase())
}

/** 轮询任务直到终态。安装脚本可能要几分钟，所以超时放宽到 20 分钟。 */
async function waitTask(taskId: string, onState?: (s: string, progress?: number) => void): Promise<string> {
  const deadline = Date.now() + 20 * 60 * 1000
  for (;;) {
    try {
      const t = await api.get<{ state: string; progress?: number }>(`/api/tasks/${taskId}`)
      onState?.(t.state, t.progress)
      if (terminalState(t.state)) return t.state
    } catch { /* 忽略瞬时错误继续等 */ }
    if (Date.now() > deadline) return 'timeout'
    await new Promise((r) => setTimeout(r, 1500))
  }
}

export function KernelInstallPanel({ compact }: { compact?: boolean }) {
  const { role, projects, hosts, refreshProjects } = useStore()
  const { push } = useToast()
  const navigate = useNavigate()
  const currentRole: 'server' | 'client' = role === 'client' ? 'client' : 'server'
  const localHost = useMemo(() => hosts.find((h) => h.kind === 'local') ?? hosts[0] ?? null, [hosts])

  const [rows, setRows] = useState<Row[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [runner, setRunner] = useState<ActionDef | null>(null)
  /** 弹窗里那条动作属于哪个内核（更新/重装都可能开弹窗，不能靠 actionId 反查） */
  const [runnerKernel, setRunnerKernel] = useState('')
  /** kind=pty 的动作只能开网页终端（服务端也会拒绝把它们塞进任务队列） */
  const [ptyIds, setPtyIds] = useState<Set<string>>(new Set())

  useEffect(() => {
    api.get<{ actions: { project_id: string; action_id: string }[] }>('/api/pty/actions')
      .then((r) => setPtyIds(new Set((r.actions ?? []).map((a) => `${a.project_id}/${a.action_id}`))))
      .catch(() => setPtyIds(new Set()))
  }, [])

  const isPty = useCallback(
    (kernel: string, a: ActionDef | null) => !!a && ptyIds.has(`${kernel}/${a.id}`),
    [ptyIds])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const cs = await api.get<{ cores: CoreState[] }>(
        `/api/hosts/${localHost?.id ?? 'local'}/cores`).catch(() => ({ cores: [] as CoreState[] }))
      const byKernel = new Map<string, CoreState>()
      for (const c of cs.cores ?? []) if (c.role === currentRole) byKernel.set(c.project_id, c)

      const list: Row[] = MANAGED.map((k) => {
        const proj = (projects as ProjectDef[]).find((p) => p.id === k)
        const core = byKernel.get(k)
        // 单内核入口：优先本角色那一条，其次任何本角色可用的安装动作
        const wantId = `core.install.${currentRole}`
        const want = (proj?.actions ?? []).find((a) => a.id === wantId)
          ?? (proj?.actions ?? []).find((a) => a.id.includes('install') && a.role === currentRole)
          ?? null
        const uninstall = (proj?.actions ?? []).find((a) => a.id === `core.uninstall.${currentRole}`)
        // 更新内核是**另一个**动作（core.update_kernel），不是"重装"：
        // 用户原话"更新内核这个按钮我好像没找到" —— 所以它必须自己出现在行里。
        const update = (proj?.actions ?? []).find((a) => a.id === 'core.update_kernel') ?? null
        return {
          kernel: k,
          installed: Boolean(core?.installed),
          version: core?.project_version || '',
          status: core?.service_status || '',
          nodeCount: core?.node_count ?? 0,
          lastCheck: core?.last_check ?? null,
          action: want,
          actionId: want?.id ?? '',
          update,
          uninstallId: uninstall?.id ?? '',
        }
      })
      setRows(list)
    } finally {
      setLoading(false)
    }
  }, [currentRole, localHost, projects])

  useEffect(() => { void load() }, [load])

  const missing = rows.filter((r) => !r.installed && r.action)

  /** 交互式安装器（原项目的菜单/向导）→ 直接开网页终端，不再假装能后台批量装。 */
  /** 交互式安装器 → 网页终端，并且**带 intent=menu**：从安装面板点进去也要直达
   *  该内核该角色的面板，不能在终端里再选一遍主机 / 项目 / 角色（那是用户抱怨的原点）。 */
  const openInConsole = useCallback((r: Row) => {
    if (!r.action) return
    navigate(consoleUrl(actionTarget(
      localHost?.id ?? 'local', r.kernel, currentRole === 'client' ? 'client' : 'server', r.action.id)))
  }, [navigate, localHost, currentRole])

  /** 返回 true = 已经跑完（成功或失败）；false = 交给用户（需要填表 / 开终端）。 */
  const installOne = async (r: Row): Promise<boolean> => {
    if (!r.action || !localHost) { push('err', '该项目没有登记安装动作'); return false }
    // 交互式动作只能进终端：派发到队列会被 409 拒绝（pty 护栏）
    if (isPty(r.kernel, r.action)) { openInConsole(r); return false }
    // 有参数 -> 用表单
    if (r.action.params && Object.keys(r.action.params).length > 0) {
      setRunnerKernel(r.kernel)
      setRunner(r.action)
      return false
    }
    setBusy(r.kernel)
    try {
      const res = await api.post<{ task_id: string }>('/api/actions', {
        host_id: localHost.id,
        project_id: r.kernel,
        action_id: r.actionId,
        role: currentRole,
        params: {},
        title: r.action.title,
      })
      setTaskId(res.task_id)
      const st = await waitTask(res.task_id)
      const ok = st === 'succeeded'
      push(ok ? 'ok' : 'err', `${KERNEL_LABEL[r.kernel]} 安装${ok ? '完成' : `结束（${st}）`}`)
      return ok
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
      return false
    } finally {
      setBusy(null)
    }
  }

  /** 更新内核（`core.update_kernel`）：交互式的直接开网页终端，
   *  非交互的走既有的任务弹窗。**与"重装"不是一件事**，所以单独一个按钮。 */
  const runUpdate = useCallback((r: Row) => {
    if (!r.update) return
    // 二次确认 + 影响预览（与工作区顶层操作条同一个口径）
    const ok = window.confirm(
      `更新 ${KERNEL_LABEL[r.kernel]} 内核？\n\n`
      + `· 会跑内核自己的更新脚本：当前 ${r.version || '未知'} → 最新版本由内核脚本决定（PCC 不指定版本号）\n`
      + `· 更新过程中服务单元会重启一次，连接会断一下\n`
      + `· 不会动 PCC 自身，也不会动 kctl.sh（那是另一个动作）`)
    if (!ok) return
    if (isPty(r.kernel, r.update)) {
      navigate(consoleUrl(actionTarget(localHost?.id ?? 'local', r.kernel,
        currentRole === 'client' ? 'client' : 'server', r.update.id)))
      return
    }
    setRunnerKernel(r.kernel)
    setRunner(r.update)
  }, [isPty, navigate, localHost, currentRole])

  const installAll = async () => {
    if (!missing.length) { push('info', '没有缺失的内核'); return }
    const interactive = missing.filter((r) => isPty(r.kernel, r.action))
    const scripted = missing.filter((r) => !isPty(r.kernel, r.action))

    // 这些内核的安装是原项目的交互式装机器（要在终端里回答问题），批量只能逐个开。
    if (!scripted.length) {
      push('info', `缺失的 ${interactive.length} 个内核都需要交互式安装，正在打开第一个终端…`)
      if (interactive[0]) openInConsole(interactive[0])
      return
    }
    push('info', `开始依次安装 ${scripted.length} 个内核…`)
    for (const r of scripted) {
      const done = await installOne(r)
      if (!done) break           // 需要人工填表 / 开终端
      await load()
    }
    if (interactive.length) {
      push('info', `另有 ${interactive.length} 个内核是交互式安装，装完这轮后逐个点「安装」打开终端`)
    }
    await Promise.all([load(), refreshProjects()])
  }

  if (loading) {
    return <div className="flex h-24 items-center justify-center gap-2 text-[12.5px] text-muted"><Spinner /> 读取安装状态…</div>
  }

  const allInstalled = rows.every((r) => r.installed)

  return (
    <>
      <Card>
        <CardHeader
          title="内核安装 / 重装 / 更新（只动内核）"
          icon={<ServerCog size={13} />}
          dense={compact}
          subtitle={allInstalled
            ? '三个内核都已安装；重装 / 更新 / 卸载用每一行的按钮 —— 都只影响这一个内核'
            : `缺少 ${rows.filter((r) => !r.installed).length} 个内核；安装调用的是各项目自己的安装脚本`}
          right={
            <div className="flex items-center gap-1.5">
              <button className="btn-ghost btn-sm" onClick={() => void load()}>
                <RefreshCw size={12} /> 刷新
              </button>
              <button className="btn-primary btn-sm" onClick={() => void installAll()}
                disabled={!!busy || missing.length === 0}>
                {busy ? <Spinner /> : <Download size={13} />} 一键安装缺失（{missing.length}）
              </button>
            </div>
          }
        />
        {/* 语义条：用户原话"我无法分别是安装的是我的那个项目的东西，还是安装这个内核"。
            这张卡**只**装/更新内核；PCC 自身是另一件事，明确指出去哪里看。 */}
        <div className="grid gap-2 border-b border-line px-4 py-2.5 sm:grid-cols-2">
          <div className="flex items-start gap-1.5 text-[11px] leading-relaxed text-muted">
            <ShieldCheck size={12} className="mt-0.5 shrink-0 text-ok" />
            <span><b className="text-ink">这张卡只会动这三个内核</b>（xray / mihomo / sing-box）：
              调它们各自的安装脚本装二进制与服务单元。节点、证书、端口配置不在这一层。</span>
          </div>
          <div className="flex items-start gap-1.5 text-[11px] leading-relaxed text-faint">
            <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
            <span>它<b className="text-ink">不会更新 PCC 自己</b>（server / web / manifests）。
              PCC 的版本在<Link to="/settings" className="underline">设置 → 系统</Link>里看，
              更新要在这台机器上跑 <span className="font-mono">install.sh --mode update</span> —— 那条命令不影响内核。</span>
          </div>
        </div>
        <div className="divide-y divide-line">
          {rows.map((r) => (
            <div key={r.kernel} className="flex flex-wrap items-center gap-3 px-4 py-2.5">
              <ProjectMark projectId={r.kernel} name={KERNEL_LABEL[r.kernel]} size="sm" />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="text-[12.5px] font-medium">{KERNEL_LABEL[r.kernel]}</span>
                  {r.installed
                    ? <StatusPill state={r.status} />
                    : <Badge tone="warn">未安装</Badge>}
                </div>
                <div className="mt-0.5 truncate text-[10.5px] text-faint">
                  {r.installed
                    ? `${r.version || '版本未知'} · ${r.nodeCount} 节点${r.lastCheck ? ' · ' + fmtTime(r.lastCheck) : ''}`
                    : (r.action ? `安装入口：${r.action.title}` : '该项目未登记安装动作')}
                </div>
              </div>
              {r.installed ? (
                <div className="flex shrink-0 items-center gap-1.5">
                  <CheckCircle2 size={15} className="text-ok" />
                  {r.action && (
                    <button className="btn-ghost btn-sm" disabled={!!busy}
                      title="调用内核自己的安装入口重装这一个（不影响其它内核）"
                      onClick={() => void installOne(r)}>
                      {busy === r.kernel ? <Spinner /> : <Download size={12} />} 重装
                    </button>
                  )}
                  {/* 更新内核：清单里有 core.update_kernel 才给按钮，没有就说明原因 */}
                  <span className="inline-flex" title={r.update
                    ? '跑内核自己的更新脚本：当前版本 → 最新版本由内核脚本决定'
                    : '这个内核的清单没有登记 core.update_kernel，网页里没有更新入口'}>
                    <button className="btn-outline btn-sm" disabled={!r.update}
                      onClick={() => runUpdate(r)}>
                      <ArrowUpCircle size={12} /> 更新内核
                    </button>
                  </span>
                  <Link to={`/cores/${r.kernel}`} className="btn-ghost btn-sm"
                    title="卸载要去内核工作区：那里有影响预览 + 二次确认，再由内核自己的卸载脚本执行">
                    <Trash2 size={12} /> 卸载…
                  </Link>
                </div>
              ) : r.action ? (
                <button className="btn-outline btn-sm shrink-0" disabled={!!busy}
                  title={isPty(r.kernel, r.action)
                    ? '原项目的交互式安装器：点击后打开网页终端逐项确认'
                    : '调用内核自己的安装脚本'}
                  onClick={() => void installOne(r)}>
                  {busy === r.kernel ? <Spinner /> : <Download size={12} />}
                  {isPty(r.kernel, r.action) ? ' 安装（终端）' : ' 安装'}
                </button>
              ) : (
                <span className="flex items-center gap-1 text-[11px] text-faint">
                  <CircleSlash size={12} /> 无入口
                </span>
              )}
            </div>
          ))}
        </div>
        <div className="flex items-start gap-1.5 border-t border-line px-4 py-2 text-[10.5px] leading-relaxed text-faint">
          <TerminalSquare size={11} className="mt-0.5 shrink-0" />
          安装 / 更新 / 卸载都调用各项目自己的脚本（部分为交互菜单，会打开原生终端）；PCC 不在本地重新实现安装逻辑。
          单个内核的卸载在「内核工作区 → ① 这个内核」里，先看影响预览再确认；
          更新内核也在那里与工作区顶部的常用操作条（同一个动作，只有一份实现）。
        </div>
      </Card>

      <ActionRunner
        open={!!runner}
        action={runner}
        projectId={runnerKernel}
        role={currentRole}
        hosts={hosts as Host[]}
        defaultHostId={localHost?.id ?? 'local'}
        onClose={() => setRunner(null)}
        onDispatched={(id) => { setTaskId(id); void load() }}
      />
      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </>
  )
}

export default KernelInstallPanel
