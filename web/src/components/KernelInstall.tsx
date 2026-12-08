import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { Link, useNavigate } from 'react-router-dom'
import {
  AlertTriangle, ArrowUpCircle, CheckCircle2, CircleSlash, Download, RefreshCw,
  ServerCog, ShieldCheck, TerminalSquare, Trash2, XCircle,
} from 'lucide-react'
import { api, fmtTime, KERNEL_LABEL, type ActionDef, type CoreState, type Host, type ProjectDef } from '../lib/api'
import { useStore } from '../lib/store'
import {
  KERNEL_NAMES, KERNEL_ORDER, buildCoreCards, installSummary, needsScan,
} from '../lib/coreCards'
import { actionTarget, consoleUrl } from '../lib/consoleNav'
import { Badge, Card, CardHeader, ProjectMark, Spinner, StatusPill, useToast } from '../components/ui'
import { ActionRunner, TaskDrawer } from './ActionRunner'

/** 面板里**必须列出全部四个内核**（含 Hysteria2）。
 *
 *  用户报告："「安装缺失」那边也没有缺失选项。不知道是已经装了所以没有缺失、
 *  只是没显示，还是什么。"
 *  根因就是这里以前只写死了三个内核，HY2 从来不在列表里；三个都装好时列表为空、
 *  只留一句"没有缺失的内核"，用户没法判断是"都装好了"还是"这里不显示"。
 *  现在四个都在（顺序与「内核管理」页同一个常量），并且**全部已安装时有明确文案**
 *  （见 `installSummary()` → "全部已安装（…）"）。 */
const MANAGED = KERNEL_ORDER

/** 后台安装计划（GET /api/install/plan）与运行状态（/api/install/runs/{id}）。
 *  mode: exec=非交互 / pty=PTY 自动驱动（fragile）/ manual=只能手动进终端 */
interface InstallKernelState {
  kernel: string
  label?: string
  mode: 'exec' | 'pty' | 'manual'
  fragile: boolean
  script: string
  argv: string[]
  install_dir: string
  basis: string
  note: string
  reason: string
  state: 'pending' | 'running' | 'succeeded' | 'failed' | 'skipped' | 'manual'
  progress: number
  message: string
  version: string
  duration: number
  exit_code: number | null
  log_lines: number
}
interface InstallRun {
  run_id: string
  state: string
  role: string
  summary: { ok: number; failed: number; skipped: number; total: number; text: string }
  kernels: InstallKernelState[]
}

interface Row {
  kernel: string
  installed: boolean
  version: string
  status: string
  /** systemd 单元名（HY2 客户端是 hysteria-client.service） */
  unit: string
  /** 开机自启：true / false / null(=这台机器判不了) */
  enabled: boolean | null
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
  /** 四核卡模型（与「内核管理」页同源）：用来算「全部已安装 / 缺少 N 个」 */
  const [cards, setCards] = useState(() => buildCoreCards([], currentRole))
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [runner, setRunner] = useState<ActionDef | null>(null)
  /** 弹窗里那条动作属于哪个内核（更新/重装都可能开弹窗，不能靠 actionId 反查） */
  const [runnerKernel, setRunnerKernel] = useState('')
  /** kind=pty 的动作只能开网页终端（服务端也会拒绝把它们塞进任务队列） */
  const [ptyIds, setPtyIds] = useState<Set<string>>(new Set())
  /** 后台安装：run id + 最近一次快照 + 展开的日志（不打开任何终端页面） */
  const [installRunId, setInstallRunId] = useState('')
  const [installRun, setInstallRun] = useState<InstallRun | null>(null)
  const [installLogs, setInstallLogs] = useState<Record<string, string>>({})
  const [openLog, setOpenLog] = useState<Set<string>>(new Set())
  /** 已处理过终态的 run id：防止 push 的引用变化让轮询 effect 重启，
   *  重启后每次都看到终态 → 无限重复弹"4 个内核：4 成功"的 toast。 */
  const runFinishedRef = useRef('')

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
          // 版本：项目版本优先，其次内核二进制版本（HY2 客户端只报得出后者）
          version: core?.project_version || core?.engine_version || '',
          status: core?.service_status || '',
          unit: core?.unit || core?.service_name || '',
          enabled: core?.enabled ?? null,
          nodeCount: core?.node_count ?? 0,
          lastCheck: core?.last_check ?? null,
          action: want,
          actionId: want?.id ?? '',
          update,
          uninstallId: uninstall?.id ?? '',
        }
      })
      setRows(list)
      // 四核卡模型与「内核管理」页共用一份实现（纯函数，测试可直接断言）
      setCards(buildCoreCards(cs.cores ?? [], currentRole))
    } finally {
      setLoading(false)
    }
  }, [currentRole, localHost, projects])

  useEffect(() => { void load() }, [load])

  /** 首次进入自动清点一次：`/api/hosts/{id}/cores` 读的是 DB 快照。
   *
   *  不这么做的话，「安装缺失」永远复述上一次清点的结果 —— 用户看到"没有缺失项"
   *  其实可能是"快照太旧"（HY2 客户端明明装着却显示未安装就是这么来的）。
   *  `needsScan()` 2 分钟内不重复清点，避免反复挂载时打爆探测。 */
  const autoScanRef = React.useRef(false)
  useEffect(() => {
    if (autoScanRef.current || !localHost || localHost.kind !== 'local') return
    autoScanRef.current = true
    if (!needsScan(localHost.last_scan_at)) return
    api.post<{ cores?: number }>(`/api/hosts/${localHost.id}/scan`)
      .then(() => load())
      .catch(() => { /* 清点失败就用现有快照，页面照常显示 + 可手动刷新 */ })
  }, [localHost, load])

  const missing = rows.filter((r) => !r.installed && r.action)

  /** 后台一键安装：只调接口 + 轮询进度，**不做任何前端跳转**。
   *  这是用户抱怨的修复点：以前 installAll 对 pty 动作直接 navigate(/console)，
   *  用户点一下就被带到 Xray 安装终端（并且脚本在终端里等输入）。 */
  const startInstall = useCallback(async (kernels: string[]) => {
    if (!kernels.length) return
    setBusy(kernels.length === 1 ? kernels[0] : '__all__')
    setInstallRun(null)
    setInstallLogs({})
    setOpenLog(new Set())
    try {
      const r = await api.post<{ run_id: string; run: InstallRun }>('/api/install/run', {
        kernels, role: currentRole,
      })
      setInstallRun(r.run)
      setInstallRunId(r.run_id)
    } catch (e) {
      push('err', `启动后台安装失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setBusy(null)
    }
  }, [currentRole, push])

  /** 轮询安装进度直到终态；结束后重新清点内核状态（安装结果由后端校验）。 */
  useEffect(() => {
    if (!installRunId || runFinishedRef.current === installRunId) return
    let stopped = false
    let timer: ReturnType<typeof setInterval> | null = null
    const tick = async () => {
      try {
        const s = await api.get<InstallRun>(`/api/install/runs/${installRunId}`)
        if (stopped) return
        setInstallRun(s)
        if (s.state !== 'running') {
          stopped = true
          runFinishedRef.current = installRunId
          if (timer) clearInterval(timer)
          // 只弹一次：终态后 effect 可能因 push 引用变化重跑，靠上面的 ref 挡住
          push(s.summary.failed ? 'err' : 'ok', s.summary.text)
          void load()
          void refreshProjects()
        }
      } catch { /* 瞬时错误继续轮询 */ }
    }
    void tick()
    timer = setInterval(() => { void tick() }, 1500)
    return () => { stopped = true; if (timer) clearInterval(timer) }
  }, [installRunId, push, load, refreshProjects])

  const toggleLog = useCallback(async (kernel: string) => {
    const next = new Set(openLog)
    if (next.has(kernel)) next.delete(kernel)
    else {
      next.add(kernel)
      if (!installLogs[kernel] && installRunId) {
        try {
          const r = await api.get<{ log: string }>(
            `/api/install/runs/${installRunId}/log?kernel=${encodeURIComponent(kernel)}`)
          setInstallLogs((prev) => ({ ...prev, [kernel]: r.log || '（没有输出）' }))
        } catch (e) {
          setInstallLogs((prev) => ({ ...prev, [kernel]:
            `读取日志失败：${e instanceof Error ? e.message : String(e)}` }))
        }
      }
    }
    setOpenLog(next)
  }, [openLog, installLogs, installRunId])

  const installStateOf = useCallback((kernel: string): InstallKernelState | null =>
    (installRun?.kernels ?? []).find((k) => k.kernel === kernel) ?? null,
  [installRun])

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
    // 单核安装也走后台（同样的非交互/PTY 驱动），不再因为动作是 pty 就跳终端。
    await startInstall([r.kernel])
    return true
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
    if (!missing.length) {
      push('info', allInstalled
        ? `${installSummary(cards)}——没有缺失项`
        : '没有缺失的内核（未安装的那几个没有登记安装动作，请看行内的「无入口」）')
      return
    }
    // 全部交给后端：非交互优先、PTY 自动驱动兜底；前端只显示进度。
    // **这里绝不能 navigate()** —— 那正是"点一下就跳进 Xray 安装终端"的根因。
    await startInstall(missing.map((r) => r.kernel))
  }

  /** 每核安装状态：一行状态 + 进度条 + 失败动作（重试 / 手动 / 展开日志）。 */
  const renderInstallStatus = (r: Row) => {
    const inst = installStateOf(r.kernel)
    if (!inst) return null
    const failed = inst.state === 'failed'
    const done = inst.state === 'succeeded'
    const running = inst.state === 'running' || inst.state === 'pending'
    return (
      <div className="mt-1.5 space-y-1">
        <div className="flex flex-wrap items-center gap-2 text-[10.5px]">
          {inst.state === 'pending' && <Badge tone="neutral">未开始</Badge>}
          {running && <span className="inline-flex items-center gap-1 text-accent"><Spinner /> 安装中</span>}
          {done && <span className="inline-flex items-center gap-1 text-ok"><CheckCircle2 size={12} /> 成功</span>}
          {failed && <span className="inline-flex items-center gap-1 text-danger"><XCircle size={12} /> 失败</span>}
          {inst.state === 'manual' && <Badge tone="warn">需手动安装</Badge>}
          {inst.fragile && (
            <span className="rounded border border-warn/40 bg-warn-soft/50 px-1.5 py-0.5 text-warn"
              title="这个内核没有非交互入口，PCC 在后台用 PTY 按菜单自动应答；内核改菜单后可能失配">
              PTY 自动驱动（脆弱）
            </span>
          )}
          {done && inst.version && <span className="text-faint">版本 {inst.version}</span>}
          {inst.duration > 0 && <span className="text-faint">· {inst.duration.toFixed(1)}s</span>}
          {inst.message && !running && (
            <span className={clsx('min-w-0 flex-1 truncate', failed ? 'text-danger' : 'text-muted')}
              title={inst.message}>{inst.message}</span>
          )}
        </div>
        {running && (
          <div className="flex items-center gap-2">
            <div className="h-1.5 w-32 overflow-hidden rounded-full bg-line">
              <div className="h-full bg-accent transition-all" style={{ width: `${Math.max(3, inst.progress)}%` }} />
            </div>
            <span className="text-[10px] text-faint">{inst.progress}%</span>
          </div>
        )}
        {(failed || inst.state === 'manual') && (
          <div className="flex flex-wrap items-center gap-1.5">
            <button className="btn-ghost btn-sm" onClick={() => void startInstall([r.kernel])}>
              <RefreshCw size={11} /> 重试
            </button>
            {r.action && (
              <button className="btn-ghost btn-sm" onClick={() => openInConsole(r)}
                title="打开网页终端，由你亲手在原项目菜单里安装（兜底，不自动跳转）">
                <TerminalSquare size={11} /> 手动安装
              </button>
            )}
            <button className="btn-ghost btn-sm" onClick={() => void toggleLog(r.kernel)}>
              {openLog.has(r.kernel) ? '收起日志' : '展开日志'}
            </button>
          </div>
        )}
        {done && (
          <button className="btn-ghost btn-sm" onClick={() => void toggleLog(r.kernel)}>
            {openLog.has(r.kernel) ? '收起日志' : '展开日志'}
          </button>
        )}
        {openLog.has(r.kernel) && (
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-line bg-elevated/40 p-2 text-[10px] leading-relaxed text-muted">
            {installLogs[r.kernel] ?? '读取中…'}
          </pre>
        )}
      </div>
    )
  }

  if (loading) {
    return <div className="flex h-24 items-center justify-center gap-2 text-[12.5px] text-muted"><Spinner /> 读取安装状态…</div>
  }

  const allInstalled = rows.length > 0 && rows.every((r) => r.installed)
  /** 「全部已安装（四个名字）」/「缺少 N 个：…」——**必须始终有一句话**，不留白 */
  const summary = installSummary(cards.length ? cards : buildCoreCards([], currentRole))
  const uninstalled = rows.filter((r) => !r.installed)

  return (
    <>
      <Card>
        <CardHeader
          title="内核安装 / 重装 / 更新（只动内核）"
          icon={<ServerCog size={13} />}
          dense={compact}
          subtitle={allInstalled
            ? `${summary}；重装 / 更新 / 卸载用每一行的按钮 —— 都只影响这一个内核`
            : `${summary}；安装调用的是各项目自己的安装脚本`}
          right={
            <div className="flex items-center gap-1.5">
              <button className="btn-ghost btn-sm" onClick={() => void load()}>
                <RefreshCw size={12} /> 刷新
              </button>
              <button className="btn-primary btn-sm" onClick={() => void installAll()}
                disabled={!!busy || missing.length === 0 || installRun?.state === 'running'}
                title={missing.length === 0
                  ? (allInstalled ? `${summary}——没有缺失项` : '未安装的内核没有登记安装动作')
                  : `后台安装：${missing.map((r) => KERNEL_NAMES[r.kernel] ?? r.kernel).join('、')}`}>
                {busy || installRun?.state === 'running' ? <Spinner /> : <Download size={13} />}
                {installRun?.state === 'running' ? ' 后台安装中…' : ` 一键安装缺失（${missing.length}）`}
              </button>
            </div>
          }
        />
        {/* 语义条：用户原话"我无法分别是安装的是我的那个项目的东西，还是安装这个内核"。
            这张卡**只**装/更新内核；PCC 自身是另一件事，明确指出去哪里看。 */}
        <div className="grid gap-2 border-b border-line px-4 py-2.5 sm:grid-cols-2">
          <div className="flex items-start gap-1.5 text-[11px] leading-relaxed text-muted">
            <ShieldCheck size={12} className="mt-0.5 shrink-0 text-ok" />
            <span><b className="text-ink">这张卡只会动这四个内核</b>（Xray / Mihomo / Sing-box / Hysteria2，
              含 HY2 客户端）：调它们各自的安装脚本装二进制与服务单元。节点、证书、端口配置不在这一层。</span>
          </div>
          <div className="flex items-start gap-1.5 text-[11px] leading-relaxed text-faint">
            <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
            <span>它<b className="text-ink">不会更新 PCC 自己</b>（server / web / manifests）。
              PCC 的版本在<Link to="/settings" className="underline">设置 → 系统</Link>里看，
              更新要在这台机器上跑 <span className="font-mono">install.sh --mode update</span> —— 那条命令不影响内核。</span>
          </div>
        </div>
        {/* 状态条：**这一行是「安装缺失」不再留白的关键**。
            以前四个内核的三个装好、HY2 根本不在列表里时，面板上什么都没有，
            用户无法判断"是都装好了还是这里不显示"。现在无论哪种状态都有一句话。 */}
        <div className={clsx('flex flex-wrap items-center gap-2 border-b border-line px-4 py-2 text-[11.5px]',
          allInstalled ? 'bg-ok-soft/40' : 'bg-warn-soft/30')}>
          {allInstalled
            ? <CheckCircle2 size={13} className="shrink-0 text-ok" />
            : <AlertTriangle size={13} className="shrink-0 text-warn" />}
          <span className="font-medium text-ink">{summary}</span>
          <span className="text-faint">·</span>
          <span className="text-muted">
            {allInstalled
              ? '四个内核都在本机；下面每一行仍然可以单独重装 / 更新 / 卸载'
              : `未安装：${uninstalled.map((r) => KERNEL_NAMES[r.kernel] ?? r.kernel).join('、')}`}
          </span>
        </div>
        {/* 后台安装汇总：用户要的是"4 个内核：3 成功 1 失败"这种一眼能懂的一句话，
            而不是被丢进一个终端页面自己看输出。 */}
        {installRun && (
          <div className={clsx('space-y-1.5 border-b border-line px-4 py-2.5',
            installRun.state === 'running' ? 'bg-accent-soft/20'
              : installRun.summary.failed ? 'bg-danger-soft/20' : 'bg-ok-soft/30')}>
            <div className="flex flex-wrap items-center gap-2 text-[12px]">
              {installRun.state === 'running'
                ? <Spinner />
                : installRun.summary.failed
                  ? <XCircle size={14} className="text-danger" />
                  : <CheckCircle2 size={14} className="text-ok" />}
              <b className="text-ink">{installRun.summary.text}</b>
              <span className="text-faint">· 全程后台安装，不会打开终端页面</span>
              <button className="btn-ghost btn-sm ml-auto"
                onClick={() => {
                  const target = installRun.kernels.find((k) => k.state === 'failed')
                    ?? installRun.kernels[0]
                  if (target) void toggleLog(target.kernel)
                }}>
                查看详情
              </button>
            </div>
            {installRun.kernels.filter((k) => k.state === 'failed').map((k) => (
              <div key={k.kernel} className="text-[11px] leading-relaxed text-danger">
                {KERNEL_LABEL[k.kernel] ?? k.kernel}：{k.message || '安装失败'}
              </div>
            ))}
          </div>
        )}
        <div className="divide-y divide-line">
          {rows.map((r) => (
            <div key={r.kernel} className="flex flex-wrap items-center gap-3 px-4 py-2.5">
              <ProjectMark projectId={r.kernel} name={KERNEL_LABEL[r.kernel]} size="sm" />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[12.5px] font-medium">{KERNEL_LABEL[r.kernel]}</span>
                  {r.installed
                    ? <StatusPill state={r.status} />
                    : <Badge tone="warn">未安装</Badge>}
                  {r.installed && r.enabled != null && (
                    <span className={clsx('text-[10.5px]', r.enabled ? 'text-ok' : 'text-warn')}>
                      开机自启：{r.enabled ? '已启用' : '未启用'}
                    </span>
                  )}
                </div>
                <div className="mt-0.5 truncate text-[10.5px] text-faint">
                  {r.installed
                    ? `${r.version || '版本未知'} · ${r.nodeCount} 节点${r.lastCheck ? ' · ' + fmtTime(r.lastCheck) : ''}`
                    : (r.action ? `安装入口：${r.action.title}` : '该项目未登记安装动作（没有网页安装入口）')}
                </div>
                {r.installed && r.unit && (
                  <div className="truncate font-mono text-[10px] text-faint">{r.unit}</div>
                )}
                {renderInstallStatus(r)}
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
                <div className="flex shrink-0 items-center gap-1.5">
                  <button className="btn-outline btn-sm" disabled={!!busy}
                    title="后台安装：非交互优先，没有非交互入口的内核由 PCC 用 PTY 自动应答；不会打开终端"
                    onClick={() => void installOne(r)}>
                    {busy === r.kernel ? <Spinner /> : <Download size={12} />} 安装
                  </button>
                  <button className="btn-ghost btn-sm" onClick={() => openInConsole(r)}
                    title="需要亲手在原项目菜单里操作时用（只有点这个按钮才会进终端）">
                    <TerminalSquare size={12} /> 手动
                  </button>
                </div>
              ) : (
                <span className="flex items-center gap-1 text-[11px] text-faint"
                  title="这个内核未安装，而清单里没有登记该角色的安装动作；只能用内核自己的脚本/菜单装">
                  <CircleSlash size={12} /> 未安装 · 无网页安装入口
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
