import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, AlertTriangle, Boxes, ChevronLeft, Download, FileCode2, Info, Layers,
  ListTree, Play, RefreshCw, ScrollText, ServerCog, Settings2, Trash2, Plus, Search,
  TerminalSquare, Share2, ExternalLink, Wrench, Network, Route,
  type LucideIcon, Archive,
} from 'lucide-react'
import {
  api, fmtTime, KERNEL_LABEL, STATE_LABEL,
  type ActionDef, type CoreState, type Host, type NodeRow, type ProjectDef,
} from '../lib/api'
import { useStore } from '../lib/store'
import {
  actionTarget, consoleUrl, HY2_NODE_FORM_TAB, isNodeCreateAction, menuTarget,
  nodeCreateGoesToForm,
} from '../lib/consoleNav'
import {
  Badge, Card, CardHeader, EmptyState, Field, KV, PageHeader, ProjectMark,
  RiskBadge, Spinner, StatusPill, Tabs, Toolbar, useToast, CopyButton, Modal,
} from '../components/ui'
import { ActionRunner, ImpactPreview, TaskDrawer } from '../components/ActionRunner'
import {
  Hy2FeaturesCard, Hy2IntroBar, Hy2NodesRelayTab, Hy2NodesTab, Hy2ShuntTab,
} from '../components/Hy2Workspace'
import { Hy2Doctor } from '../components/Hy2Doctor'

interface ConfigFileRow { path: string; name: string; size: number; size_h: string; mtime: number }
interface BackupRow {
  path: string; name: string; dir: string; size: number; size_h?: string
  mtime: number; created_at?: string; paths?: string[]; restorable: boolean
}
interface ConfigDoc {
  path: string; name: string; text: string; size: number; size_h: string
  mtime: number | null; truncated: boolean; redacted: boolean
}

/** 只读内核集合。**当前为空**：2026-12-05 用户授权解除 Hysteria2 只读
 *  （见 decisions/architecture-decisions.md D-006 修订），四个内核都开完整工作区。
 *  这条通路保留而不是删掉，是因为"上游确实没有写能力"的内核将来还会出现，
 *  届时只需要把它加进这个集合，不必再把 `readonly` 一路补回每个 Tab。
 *
 *  注意：HY2 虽然解除了只读，但它仍然是**单协议、没有客户端订阅**的内核，
 *  这个差别由 `Hy2IntroBar` / 状态卡上的 Badge 如实说明，不靠"只读"来表达。 */
const READONLY: ReadonlySet<string> = new Set<string>()

type TabId = 'overview' | 'nodes' | 'hy2nodes' | 'hy2shunt' | 'structure' | 'protocols' | 'share'
  | 'config' | 'service' | 'logs' | 'native'

interface PanelInfo {
  kernel: string
  supported: boolean
  listening: boolean
  port: number
  url: string
  secret: string
  user?: string
  password?: string
  credential_source?: string
  reason: string
}

/** 只在 mihomo **客户端**出现的 Tab：内核真实的 provider / 策略组结构 */
const STRUCTURE_TAB: { id: TabId; label: string; icon: LucideIcon } =
  { id: 'structure', label: '来源与分组', icon: Layers }

/** 只在 hysteria2 出现的 Tab：**中继与分流**。
 *
 *  以前这里叫「节点与中继」并且渲染了第二张节点表 —— 用户直接问
 *  "我发现节点里面没有，而是在『节点与中继』里面有这个东西，这两个到底有什么区别？"
 *  答案就是：它们本来就是同一批磁盘节点，只是被放错了地方。
 *  PCC 2.1 起节点（含未启动的）只在「节点」Tab 出现一次，这里只剩
 *  中继产物（客户端 tcpForwarding/udpForwarding）与分流的指路。 */
const HY2_TAB: { id: TabId; label: string; icon: LucideIcon } =
  { id: 'hy2nodes', label: '中继与分流', icon: Network }

/** 只在 hysteria2 出现的 Tab：出站（outbounds）+ ACL 分流规则。
 *  单独一个 Tab 是因为它是用户真正会问的那件事 —— "我 gpt.com 能不能从指定出口出"：
 *  这里把「条件 → 出口」摊成一张表，并把"这个内核只支持 socks5 / http 出站"说清楚。
 *
 *  PCC 2.1 起这一页**可写**（内核补齐了 `kctl server shunt outbound add / rule add /
 *  rule delete / apply`）：能加 socks5/http 出站、加规则、删规则，写完单独一步「应用」。
 *  写仍然只透传 kctl —— PCC 不碰 `/etc/hysteria/*.yaml`。 */
const HY2_SHUNT_TAB: { id: TabId; label: string; icon: LucideIcon } =
  { id: 'hy2shunt', label: '出站与分流', icon: Route }

const TABS: { id: TabId; label: string; icon: LucideIcon }[] = [
  { id: 'overview', label: '概览', icon: Info },
  { id: 'nodes', label: '节点', icon: ListTree },
  { id: 'protocols', label: '协议', icon: Boxes },
  { id: 'share', label: '分享', icon: Share2 },
  { id: 'config', label: '配置', icon: Settings2 },
  { id: 'service', label: '服务', icon: ServerCog },
  { id: 'logs', label: '日志', icon: ScrollText },
  { id: 'native', label: '原生功能', icon: Wrench },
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
  const [panel, setPanel] = useState<PanelInfo | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  /** 交互式（PTY）动作的 id 集合：这些动作不能进任务队列，只能开网页终端。
   *  清单的 to_public() 不暴露 exec，所以用既有的 /api/pty/actions 取这份名单。 */
  const [ptyIds, setPtyIds] = useState<Set<string>>(new Set())

  const currentRole: 'server' | 'client' = role === 'client' ? 'client' : 'server'
  /** 入口文案用角色名，而不是"服务端 / 客户端"二选一 —— 这台机器是什么角色，
   *  点进去就是那个菜单（用户反馈：不该再问选哪个）。 */
  const roleLabel = currentRole === 'server' ? '服务端' : '客户端'
  const readonly = READONLY.has(projectId)
  /** provider / 策略组结构只对 mihomo 客户端有意义（服务端是 listeners 那套） */
  const showStructure = projectId === 'mihomo' && currentRole === 'client'
  /** HY2 的节点 / 中继 / 分流只读聚合：两种角色都给（client 侧的中继就是本机那个） */
  const isHy2 = projectId === 'hysteria2'
  const tabs = useMemo(() => {
    const extra: { id: TabId; label: string; icon: LucideIcon }[] = []
    if (isHy2) extra.push(HY2_TAB, HY2_SHUNT_TAB)
    if (showStructure) extra.push(STRUCTURE_TAB)
    if (!extra.length) return TABS
    const at = TABS.findIndex((t) => t.id === 'nodes')
    return [...TABS.slice(0, at + 1), ...extra, ...TABS.slice(at + 1)]
  }, [showStructure, isHy2])
  /** 切到别的心核时，只属于上一个内核的 Tab 不存在，回落到概览而不是空白 */
  const activeTab: TabId =
    ((tab === 'structure' && !showStructure)
      || ((tab === 'hy2nodes' || tab === 'hy2shunt') && !isHy2)) ? 'overview' : tab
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
      api.get<{ panels: PanelInfo[] }>(`/api/panels?host_id=${hostId}`)
        .then((r) => setPanel((r.panels ?? []).find((x) => x.kernel === projectId) ?? null))
        .catch(() => setPanel(null))
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [projectId, hostId, currentRole])

  useEffect(() => { void load() }, [load])

  /** 交互式动作名单（GET /api/pty/actions 只列 kind=pty 的动作）。 */
  useEffect(() => {
    api.get<{ actions: { project_id: string; action_id: string }[] }>('/api/pty/actions')
      .then((r) => setPtyIds(new Set((r.actions ?? []).map((a) => `${a.project_id}/${a.action_id}`))))
      .catch(() => setPtyIds(new Set()))
  }, [])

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

  /** 单内核生命周期：安装 / 重装 / 卸载（只取本角色的那一条） */
  const lifecycle = useMemo(() => {
    const find = (id: string) => actions.find((a) => a.id === id) ?? null
    return {
      install: find(`core.install.${currentRole}`),
      installBatch: find(`core.install.${currentRole}.batch`),
      uninstall: find(`core.uninstall.${currentRole}`),
    }
  }, [actions, currentRole])

  /** 优先选「带参数的结构化动作」做 Web 表单；纯 PTY 只作兜底 */
  const structuredOf = useCallback((list: ActionDef[]) => {
    const withParams = list.filter((a) => a.params && Object.keys(a.params).length > 0)
    return withParams.length ? withParams : list
  }, [])

  /** 交互式动作 → 网页终端（那里有真 TTY，服务端还会强制 confirm=<action_id>）；
   *  非交互动作 → 既有的任务弹窗。两条路各自保留确认机制，互不绕过。
   *
   *  两个"不能再错"的地方（都是用户实际踩过的）：
   *   1. **跳终端必须带 `intent=menu`**：不带的话 NodeConsole 会退回"先选主机 / 项目 /
   *      角色 / 菜单"的普通模式，用户点一下就以为又回到了原点。URL 一律由
   *      `consoleUrl()` 拼（`lib/consoleNav.ts`），不在页面里手写字符串。
   *   2. **HY2 的建节点不在这里**：走 Web 表单（切 `hy2nodes` Tab）。放在 `runAction`
   *      入口处判断，是为了让**任何**渲染 pty 动作的地方（协议 Tab / 原生功能 Tab /
   *      概览 Tab）都自动受这条规则约束，不必逐个改。
   */
  const runAction = (a: ActionDef) => {
    if (readonly) { push('err', '这个内核在 PCC 中为只读，请通过 SSH 用内核自己的菜单管理'); return }
    if (nodeCreateGoesToForm(projectId, a.id)) { setTab(HY2_NODE_FORM_TAB as TabId); return }
    if (ptyIds.has(`${projectId}/${a.id}`)) {
      navigate(consoleUrl(actionTarget(hostId, projectId, currentRole, a.id)))
      return
    }
    setRunner(a)
  }

  /** 「添加 / 创建节点」的**唯一**入口：`NodesTab` 与 `ProtocolsTab` 共用这一份。
   *
   *  为什么抽出来：HY2 的建节点有 Web 表单（走 kctl，带默认值与校验），点「添加节点」
   *  或协议行的「创建」都该切到 `hy2nodes` Tab；两处各写一份必然漂移 —— 上一轮只修了
   *  `NodesTab`，用户在「协议」Tab 点「创建」还是掉进终端，就是这个原因。
   */
  const openNodeCreate = useCallback((a?: ActionDef | null) => {
    if (readonly) { push('err', '这个内核在 PCC 中为只读，请通过 SSH 用内核自己的菜单管理'); return }
    if (nodeCreateGoesToForm(projectId, a?.id ?? null)) {
      setTab(HY2_NODE_FORM_TAB as TabId)
      return
    }
    let pick = a ?? null
    if (!pick) {
      const all = structuredOf(nodeActions.filter((x) => /create|add/.test(x.id)))
      // 优先批量/非交互动作（真正的 Web 表单），PTY 菜单兜底
      pick = all.find((x) => /\.batch$|-batch|batch_/.test(x.id)) ?? all[0] ?? null
    }
    if (pick) { runAction(pick); return }
    push('err', '该项目没有可用的结构化节点创建动作（清单未登记）')
  }, [readonly, projectId, structuredOf, nodeActions, runAction, push])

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
            {isHy2 && (
              <Badge tone="accent" className="cursor-help"
                title="Hysteria2 只有一种协议，且没有客户端订阅/导入 —— 与另外三家最大的区别">
                单协议内核 · {currentRole === 'server' ? '服务端可管理' : '无客户端订阅'}
              </Badge>
            )}
          </span>
        }
        badge={<StatusPill state={installed ? (core?.service_status ?? '') : 'n/a'} />}
        actions={
          <>
            <button className="btn-outline btn-sm" onClick={() => void load()}>
              <RefreshCw size={13} /> 刷新
            </button>
            {panel?.url ? (
              <a className="btn-outline btn-sm" href={panel.url} target="_blank" rel="noreferrer"
                title="该内核自带的 Web 管理界面（浏览器里打开，与 PCC 的角色无关）">
                <ExternalLink size={13} /> Web 面板
              </a>
            ) : panel ? (
              <button className="btn-outline btn-sm opacity-60" disabled
                title={panel.reason || '该内核未启用原生 Web 面板'}>
                <ExternalLink size={13} /> 无 Web 面板
              </button>
            ) : null}
            {!readonly && (
              <Link
                to={consoleUrl(menuTarget(hostId, projectId, currentRole))}
                className="btn-primary btn-sm"
                title={`PCC 已按角色部署：直接进入本机 ${roleLabel} 的原生菜单，`
                  + `不需要在终端里再选服务端 / 客户端`}>
                <TerminalSquare size={13} /> 进入{roleLabel}原生菜单
              </Link>
            )}
          </>
        }
      />

      {/* HY2：解除只读（D-006 修订）后仍然要让用户知道它跟另外三家不一样：
          单协议、没有客户端订阅。这段说明是"我看得懂我在干什么"的入口。 */}
      {isHy2 && <Hy2IntroBar role={currentRole} />}

      {/* HY2 一键体检：一次调用读全 14 项（服务/端口/防火墙/证书/ECH/obfs/跳跃/IPv6/中继/认证/磁盘/kctl）。
          默认收起成「体检」按钮 + 一行摘要；点开才是紧凑列表 + 详情 + 修复入口。
          放在工作区最顶部：任何 Tab 下都能一眼看到"这台机器哪里不对"。 */}
      {isHy2 && <Hy2Doctor />}

      {readonly && (
        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
          这个内核在 PCC 中仅作只读展示。节点、配置与协议请通过 SSH 使用内核自己的菜单管理。
        </div>
      )}

      <Tabs
        tabs={tabs.map((t) => ({
          id: t.id,
          label: <span className="flex items-center gap-1.5"><t.icon size={13} />{t.label}</span>,
          badge: t.id === 'nodes' && nodes.length && projectId !== 'hysteria2'
            ? <span className="rounded bg-elevated px-1 text-[10px] text-muted">{nodes.length}</span>
            : undefined,
        }))}
        value={activeTab}
        onChange={setTab}
      />

      <div className="pt-1">
        {activeTab === 'overview' && (
          <div className="space-y-3">
            <OverviewTab project={project} core={core} nodes={nodes} readonly={readonly}
              actions={serviceActions} onRun={runAction} currentRole={currentRole}
              panel={panel} lifecycle={lifecycle} />
            {/* HY2：9 项功能的逐条中文说明（端口跳跃 / obfs / ECH / 带宽 / congestion /
                中转 / relay / 分流 / masquerade）。文案转写自内核自己的 FEATURES.zh.md，
                每一项都标章节号 —— 概览页就是"我知道我在点什么"的入口。 */}
            {isHy2 && <Hy2FeaturesCard />}
          </div>
        )}
        {activeTab === 'nodes' && (
          isHy2 ? <Hy2NodesTab /> : (
            <NodesTab nodes={nodes} readonly={readonly} onChanged={load}
              onAdd={() => openNodeCreate()}
              onTask={setTaskId} />
          )
        )}
        {activeTab === 'hy2nodes' && isHy2 && <Hy2NodesRelayTab />}
        {activeTab === 'hy2shunt' && isHy2 && <Hy2ShuntTab />}
        {activeTab === 'structure' && showStructure && <MihomoStructureTab />}
        {activeTab === 'protocols' && (
          <ProtocolsTab project={project} actions={nodeActions} readonly={readonly}
            onRun={runAction} onCreate={openNodeCreate} nodeForm={isHy2}
            currentRole={currentRole} structuredOf={structuredOf} />
        )}
        {activeTab === 'share' && (
          <ShareTab kernel={projectId} role={currentRole} hostId={hostId}
            actions={shareActions} readonly={readonly} onRun={runAction} />
        )}
        {activeTab === 'config' && (
          <ConfigTab project={project} actions={byGroup('config', 'lifecycle')} readonly={readonly}
            onRun={runAction} core={core} hostId={hostId} currentRole={currentRole}
            projectId={projectId} />
        )}
        {activeTab === 'service' && (
          <ServiceTab project={project} core={core} actions={serviceActions}
            logs={logActions} readonly={readonly} onRun={runAction} />
        )}
        {activeTab === 'logs' && (
          <LogsTab project={project} actions={logActions} readonly={readonly} onRun={runAction} />
        )}
      </div>

        {activeTab === 'native' && (
          <NativeTab actions={actions} readonly={readonly} onRun={runAction} />
        )}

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
interface LifecycleActions {
  install: ActionDef | null
  installBatch: ActionDef | null
  uninstall: ActionDef | null
}

function OverviewTab({ project, core, nodes, readonly, actions, onRun, currentRole, panel,
                       lifecycle }:
  { project: ProjectDef | null; core: CoreState | null; nodes: NodeRow[]
    readonly: boolean; actions: ActionDef[]; onRun: (a: ActionDef) => void
    currentRole: 'server' | 'client'; panel?: PanelInfo | null
    lifecycle: LifecycleActions }) {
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
        {/* 中性说明（不是错误）：中文、讲清"这意味着什么、要不要管"，
            例如 HY2 多节点下"默认单元没跑、真正在跑的是实例单元"。 */}
        {core?.status_note && (
          <div className="mx-4 mb-2 flex items-start gap-2 rounded-lg border border-line bg-elevated px-2.5 py-1.5 text-[11.5px] leading-relaxed text-muted">
            <Info size={12} className="mt-0.5 shrink-0 text-accent" />
            <span className="min-w-0">{core.status_note}</span>
          </div>
        )}
        {core?.last_error && (
          <div className="mx-4 mb-4 rounded-lg border border-warn/25 bg-warn-soft px-2.5 py-1.5 text-[11.5px] text-warn">
            {core.last_error}
          </div>
        )}
      </Card>

      <div className="space-y-3">
        <Card>
          <CardHeader title="原生 Web 面板" icon={<ExternalLink size={13} />} dense
            subtitle="该内核自带的管理 UI（PCC 不接管）" />
          <div className="p-3">
            {panel?.url ? (
              <div className="space-y-2">
                <code className="block truncate rounded bg-elevated px-2 py-1 font-mono text-[10.5px]">
                  {panel.url}
                </code>
                <div className="flex flex-wrap items-center gap-1.5">
                  <a className="btn-primary btn-sm" href={panel.url} target="_blank" rel="noreferrer">
                    <ExternalLink size={12} /> 打开
                  </a>
                  <CopyButton text={panel.url} label="复制地址" />
                  {panel.secret && <CopyButton text={panel.secret} label="复制密钥" />}
                </div>
                {(panel.user || panel.password || panel.secret) && (
                  <div className="space-y-1 rounded-lg border border-line px-2.5 py-2">
                    {panel.user && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[10.5px] text-muted">用户名</span>
                        <div className="flex items-center gap-1">
                          <code className="font-mono text-[10.5px]">{panel.user}</code>
                          <CopyButton text={panel.user} label="复制" />
                        </div>
                      </div>
                    )}
                    {panel.password && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[10.5px] text-muted">密码</span>
                        <div className="flex items-center gap-1">
                          <code className="font-mono text-[10.5px]">{panel.password}</code>
                          <CopyButton text={panel.password} label="复制" />
                        </div>
                      </div>
                    )}
                    {panel.secret && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[10.5px] text-muted">密钥 / Token</span>
                        <div className="flex items-center gap-1">
                          <code className="max-w-[160px] truncate font-mono text-[10.5px]">{panel.secret}</code>
                          <CopyButton text={panel.secret} label="复制" />
                        </div>
                      </div>
                    )}
                    {panel.credential_source && (
                      <div className="text-[10px] text-faint">来源：{panel.credential_source}</div>
                    )}
                  </div>
                )}
              </div>
            ) : (
              <div className="text-[11.5px] leading-relaxed text-muted">
                {panel?.reason || '未检测到该内核的原生 Web 面板。'}
              </div>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader title="协议" icon={<Boxes size={13} />} dense
            subtitle={`${protocols.length} 种`} />
          <div className="flex flex-wrap gap-1.5 p-3">
            {protocols.length ? protocols.map((p) => (
              <span key={p} className="tag">{p}</span>
            )) : <span className="text-[11.5px] text-faint">清单未登记协议</span>}
          </div>
        </Card>

        {!readonly && (
          <LifecycleCard name={project?.name ?? ''} role={currentRole}
            installed={Boolean(core?.installed)} lifecycle={lifecycle} onRun={onRun} />
        )}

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
          hint="这个内核在 PCC 中为只读；请通过 SSH 用内核自己的菜单增删节点。" />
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
/** 「协议」Tab。
 *
 *  用户的操作路径就是这里：内核 → 工作区 → 「协议」→ 点里面的项 → 结果跳进了终端。
 *  根因是这里拿到的 `nodeActions` 全是 **pty** 动作（manifest 的 `node.create` 等），
 *  点「创建」等于开终端，既没有直达也没用上 Web 表单。
 *
 *  修法（与「节点」Tab **共用同一个函数**，不各写一份）：
 *   * 创建类的点击一律交给 `onCreate`（= KernelWorkspace.openNodeCreate）；
 *   * HY2 的建节点由那个函数切到 `hy2nodes` Tab 的 Web 表单；
 *   * `nodeForm=true` 时这一页不再把 pty 创建菜单摆成一排，而是给一个明确的
 *     "在 Web 里新建节点"入口 + 一句为什么（导出/删除仍在原生菜单）。
 */
function ProtocolsTab({ project, actions, readonly, onRun, onCreate, nodeForm, currentRole,
                        structuredOf }:
  { project: ProjectDef | null; actions: ActionDef[]; readonly: boolean
    onRun: (a: ActionDef) => void; onCreate: (a?: ActionDef | null) => void
    nodeForm: boolean
    currentRole: 'server' | 'client'
    structuredOf: (l: ActionDef[]) => ActionDef[] }) {
  const protocols = project?.roles?.[currentRole]?.protocols ?? []
  const creators = structuredOf(actions.filter((a) => /create|add|batch/.test(a.id)))
  /** 只把真正"建节点"的动作当创建入口（`node.batch_create` 在 HY2 里是导出全部） */
  const primaryCreate = creators.find((a) => isNodeCreateAction(a.id)) ?? creators[0] ?? null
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
                  const a = creators.find((x) => (x.params?.protocol?.values ?? []).includes(p))
                    ?? primaryCreate
                  onCreate(a)
                }}>{nodeForm ? '新建' : '创建'}</button>}
            </div>
          )) : <div className="text-[11.5px] text-faint">清单未登记协议列表</div>}
        </div>
      </Card>

      <Card>
        <CardHeader title="创建入口" icon={<Plus size={13} />} dense
          subtitle={nodeForm ? 'Web 表单' : `${creators.length} 个`} />
        <div className="space-y-1.5 p-3">
          {readonly ? (
            <div className="text-[11.5px] text-muted">只读内核，无创建入口</div>
          ) : nodeForm ? (
            /* HY2：建节点走 kctl 的非交互写命令，Web 里有带默认值/校验的表单，
               不需要（也不应该）再把人扔进终端。 */
            <>
              <button className="btn-primary btn-sm w-full" onClick={() => onCreate(primaryCreate)}>
                <Plus size={12} /> 在 Web 里新建节点
              </button>
              <div className="text-[11px] leading-relaxed text-muted">
                这个内核只有一种协议，建节点调内核自己的
                <span className="font-mono"> kctl server node create </span>
                （PCC 不写 yaml）。点击后切到「节点与中继」的建节点表单，
                <b className="text-ink">不再打开终端</b>。
              </div>
              <div className="text-[10.5px] leading-relaxed text-faint">
                端口跳跃 / ECH / 拥塞控制 kctl 不接受，这几项仍在内核原生菜单里；
                删除节点、导出全部节点也在原生菜单。
              </div>
            </>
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
function ConfigTab({ project, actions, readonly, onRun, core, hostId, currentRole, projectId }:
  { project: ProjectDef | null; actions: ActionDef[]; readonly: boolean
    onRun: (a: ActionDef) => void; core: CoreState | null
    hostId: string; currentRole: string; projectId: string }) {
  const [files, setFiles] = useState<ConfigFileRow[]>([])
  const [reason, setReason] = useState('')
  const [picked, setPicked] = useState<string>('')
  const [doc, setDoc] = useState<ConfigDoc | null>(null)
  const [showSecret, setShowSecret] = useState(false)
  const [busy, setBusy] = useState(false)
  const [backups, setBackups] = useState<BackupRow[]>([])
  const [backupReason, setBackupReason] = useState('')
  const [restoring, setRestoring] = useState('')
  const [err, setErr] = useState('')
  const toast = useToast()

  const load = useCallback(async () => {
    if (!hostId || !projectId) return
    setBusy(true); setErr('')
    try {
      const res = await api.get<{ files: ConfigFileRow[]; reason?: string }>(
        `/api/hosts/${hostId}/configs?project_id=${encodeURIComponent(projectId)}` +
        `&role=${encodeURIComponent(currentRole)}`)
      setFiles(res.files ?? [])
      setReason(res.reason ?? '')
      if (!picked && (res.files ?? []).length) setPicked(res.files[0].path)
      try {
        const bk = await api.get<{ backups: BackupRow[]; reason?: string }>(
          `/api/hosts/${hostId}/backups?project_id=${encodeURIComponent(projectId)}` +
          `&role=${encodeURIComponent(currentRole)}`)
        setBackups(bk.backups ?? [])
        setBackupReason(bk.reason ?? '')
      } catch { setBackups([]) }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }, [hostId, projectId, currentRole, picked])

  useEffect(() => { void load() }, [hostId, projectId, currentRole])  // eslint-disable-line

  const openWith = useCallback(async (path: string, raw: boolean) => {
    setPicked(path); setBusy(true); setErr(''); setDoc(null)
    try {
      const res = await api.get<ConfigDoc>(
        `/api/hosts/${hostId}/config?project_id=${encodeURIComponent(projectId)}` +
        `&role=${encodeURIComponent(currentRole)}&redact=${raw ? 0 : 1}` +
        `&path=${encodeURIComponent(path)}`)
      setDoc(res)
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }, [hostId, projectId, currentRole])

  const open = useCallback((path: string) => openWith(path, showSecret),
                           [openWith, showSecret])

  const restore = useCallback(async (b: BackupRow) => {
    const actionId = currentRole === 'client' ? 'config.restore.client' : 'config.restore'
    if (!confirm(`从归档恢复 ${projectId}/${currentRole}？\n\n${b.name}\n\n恢复前会自动做一次安全快照。`)) return
    setRestoring(b.path)
    try {
      await api.post('/api/actions', {
        host_id: hostId, project_id: projectId, action_id: actionId,
        role: currentRole, params: { path: b.path }, confirm: actionId,
      })
      toast.push('ok', `已发起恢复：${b.name}（见任务日志）`)
    } catch (e) {
      toast.push('err', e instanceof Error ? e.message : '恢复失败')
    } finally { setRestoring('') }
  }, [hostId, projectId, currentRole, toast])

  return (
    <div className="space-y-3">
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
              下方「配置文件」是内核真实落盘的原文，<b>只读</b>。修改请走原生菜单或上方动作，
              PCC 不写回任何配置。
            </div>
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="配置文件" icon={<FileCode2 size={13} />} dense
          subtitle={`只读 · ${files.length} 个文件`}
          right={
            <div className="flex items-center gap-2">
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted">
                <input type="checkbox" className="h-3 w-3 accent-[var(--accent)]"
                  checked={showSecret}
                  onChange={(e) => {
                    const next = e.target.checked
                    setShowSecret(next)
                    // 切换后必须**重新读取**当前文件，否则用户看到空白/旧内容
                    if (picked) void openWith(picked, next)
                  }} />
                显示敏感值
              </label>
              <button className="btn-ghost btn-sm" onClick={() => void load()} disabled={busy}>
                刷新
              </button>
            </div>
          } />
        <div className="grid gap-0 border-t border-line md:grid-cols-[260px_1fr]">
          <div className="border-line p-2 md:border-r md:max-h-[460px] md:overflow-auto">
            {busy && !files.length ? <div className="flex items-center gap-2 p-2 text-[11.5px] text-muted">
              <Spinner /> 读取中…</div> : null}
            {!files.length && !busy ? (
              <div className="p-2 text-[11.5px] text-faint">
                {reason || err || '没有找到配置文件'}
              </div>
            ) : null}
            {files.map((f) => (
              <button key={f.path}
                onClick={() => void open(f.path)}
                className={`flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-[11.5px] transition
                  ${picked === f.path ? 'bg-accent/10 text-fg' : 'text-muted hover:bg-elevated'}`}>
                <span className="truncate font-mono">{f.name}</span>
                <span className="shrink-0 text-[10.5px] text-faint">{f.size_h}</span>
              </button>
            ))}
          </div>
          <div className="min-w-0 p-3">
            {err ? <div className="text-[11.5px] text-danger">{err}</div> : null}
            {!doc && !err ? (
              <div className="text-[11.5px] text-faint">选择左侧文件查看原文</div>
            ) : null}
            {doc && (
              <>
                <div className="mb-2 flex flex-wrap items-center gap-2 text-[11px] text-faint">
                  <span className="font-mono text-muted">{doc.path}</span>
                  <Badge>{doc.size_h}</Badge>
                  {doc.truncated && <Badge tone="warn">已截断</Badge>}
                  {doc.redacted ? <Badge tone="info">敏感值已脱敏</Badge>
                    : <Badge tone="warn">含原始敏感值</Badge>}
                  <CopyButton text={doc.text} label="复制" />
                </div>
                <pre className="max-h-[420px] overflow-auto rounded-lg border border-line bg-elevated p-3
                  font-mono text-[11.5px] leading-relaxed text-fg whitespace-pre-wrap break-all">
{doc.text}
                </pre>
                {showSecret && (
                  <div className="mt-2 text-[11px] text-warn">
                    当前显示的是原始值（包含口令/密钥）。切换回来请取消勾选。
                  </div>
                )}
              </>
            )}
            {busy && doc === null && files.length > 0 && (
              <div className="flex items-center gap-2 text-[11.5px] text-muted">
                <Spinner /> 读取中…</div>
            )}
          </div>
        </div>
      </Card>

      <Card>
        <CardHeader title="备份归档" icon={<Archive size={13} />} dense
          subtitle="PCC 自己做的一致性备份 · 可从这里恢复" />
        <div className="border-t border-line">
          {!backups.length ? (
            <div className="p-3 text-[11.5px] text-faint">
              {backupReason || '还没有归档。用上方「配置操作 → 备份」创建一个。'}
            </div>
          ) : (
            <div className="max-h-[260px] overflow-auto">
              <table className="w-full text-[11.5px]">
                <thead className="sticky top-0 bg-card text-[10.5px] uppercase tracking-wide text-faint">
                  <tr>
                    <th className="px-3 py-1.5 text-left font-medium">归档</th>
                    <th className="px-2 py-1.5 text-left font-medium">大小</th>
                    <th className="px-2 py-1.5 text-left font-medium">时间</th>
                    <th className="px-3 py-1.5 text-right font-medium">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {backups.map((b) => (
                    <tr key={b.path} className="border-t border-line/60">
                      <td className="px-3 py-1.5 font-mono text-[11px] text-muted">{b.name}</td>
                      <td className="px-2 py-1.5 text-faint">{b.size_h || '—'}</td>
                      <td className="px-2 py-1.5 text-faint">{fmtTime(b.mtime)}</td>
                      <td className="px-3 py-1.5 text-right">
                        <button className="btn-ghost btn-sm"
                          disabled={!b.restorable || restoring === b.path}
                          title={b.restorable ? '恢复这个归档' : '缺少 .json 元数据，拒绝恢复'}
                          onClick={() => void restore(b)}>
                          {restoring === b.path ? '恢复中…' : '恢复'}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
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
function ShareTab({ kernel, role, hostId, actions, readonly, onRun }:
  { kernel: string; role: 'server' | 'client'; hostId: string
    actions: ActionDef[]; readonly: boolean; onRun: (a: ActionDef) => void }) {
  if (readonly) {
    return (
      <Card>
        <EmptyState compact icon={<Share2 size={18} />} title="只读内核"
          hint="这个内核在 PCC 中为只读；分享请通过 SSH 用内核自己的菜单处理。" />
      </Card>
    )
  }
  return role === 'client'
    ? <ClientLanShare kernel={kernel} hostId={hostId} />
    : <ServerShareManage kernel={kernel} actions={actions} onRun={onRun} />
}

/** 服务端「分享管理」：对齐原面板的 生成/列表/启停/改次数/改有效期/服务状态 */
function ServerShareManage({ kernel, actions, onRun }:
  { kernel: string; actions: ActionDef[]; onRun: (a: ActionDef) => void }) {
  const { push } = useToast()
  const [shares, setShares] = useState<any[]>([])
  const [serviceOk, setServiceOk] = useState<boolean | null>(null)
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [editing, setEditing] = useState<{ row: any; kind: 'max' | 'ttl' } | null>(null)
  const [value, setValue] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get<{ ok: boolean; service_ok?: boolean; shares: any[]; error?: string }>(
        `/api/shares/live?provider=${kernel}`)
      setShares(r.shares ?? [])
      setServiceOk(Boolean(r.service_ok))
      setErr(r.ok ? '' : (r.error || '分享服务不可用'))
    } catch (e) {
      setServiceOk(false)
      setErr(e instanceof Error ? e.message : String(e))
    } finally { setLoading(false) }
  }, [kernel])
  useEffect(() => { void load() }, [load])

  const act = async (row: any, op: string) => {
    if (['revoke', 'delete', 'regenerate'].includes(op)) {
      const label = op === 'delete' ? '删除' : op === 'revoke' ? '撤销' : '重新生成'
      if (!confirm(`确认${label}分享 ${row.token_masked}？${op === 'delete' ? '不可恢复。' : ''}`)) return
    }
    setBusy(op + row.token_masked)
    try {
      await api.post('/api/shares/live/action', { op, token: row.token, provider: kernel })
      push('ok', '已执行：' + op)
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const saveEdit = async () => {
    if (!editing) return
    setBusy('edit')
    try {
      const body: any = { token: editing.row.token, provider: kernel }
      if (editing.kind === 'max') { body.op = 'set_max_uses'; body.max_uses = Number(value) || 0 }
      else { body.op = 'set_ttl'; body.ttl_hours = Number(value) || 0 }
      await api.post('/api/shares/live/action', body)
      push('ok', '已更新')
      setEditing(null); await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(null) }
  }

  const generate = () => {
    const a = actions.find((x) => /share/i.test(x.id)) ?? actions[0]
    if (a) onRun(a)
    else push('err', '该项目未登记分享动作')
  }

  return (
    <div className="space-y-3">
      <Card>
        <CardHeader title="分享管理" icon={<Share2 size={13} />} dense
          subtitle={`provider = ${kernel} · 数据来自 Share-Service（实时）`}
          right={
            <div className="flex items-center gap-1.5">
              <button className="btn-ghost btn-sm" onClick={() => void load()}>
                <RefreshCw size={12} /> 刷新
              </button>
              <button className="btn-primary btn-sm" onClick={generate}>
                <Plus size={12} /> 生成分享
              </button>
            </div>
          } />
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2 text-[11.5px]">
          <span className="text-muted">分享服务</span>
          {serviceOk === null ? <Badge>检测中</Badge>
            : serviceOk ? <Badge tone="ok" dot>可达</Badge> : <Badge tone="bad" dot>不可达</Badge>}
          <span className="text-faint">·</span>
          <span className="text-muted">共 {shares.length} 条</span>
          {err && <span className="text-danger">{err}</span>}
        </div>

        {loading ? (
          <div className="flex h-24 items-center justify-center"><Spinner /></div>
        ) : shares.length === 0 ? (
          <EmptyState compact icon={<Share2 size={18} />} title="还没有分享"
            hint="点右上「生成分享」进入原项目分享菜单；生成后的链接会出现在这里" />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>Token</th><th>类型</th><th>已用 / 上限</th><th>到期</th>
                  <th>状态</th><th>链接</th><th className="text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {shares.map((r) => (
                  <tr key={r.token}>
                    <td className="font-mono text-[11px]">{r.token_masked}</td>
                    <td><span className="tag">{r.type || '—'}</span></td>
                    <td className="tabular-nums">{r.used_count ?? 0} / {r.max_uses || '∞'}</td>
                    <td className="text-[11px] text-muted">
                      {r.expires_at ? fmtTime(r.expires_at) : '永久'}
                    </td>
                    <td>
                      <Badge tone={r.state === 'active' ? 'ok' : r.state === 'used_up' ? 'warn' : 'neutral'}>
                        {r.state || '—'}
                      </Badge>
                    </td>
                    <td className="max-w-[200px]">
                      {r.url
                        ? <CopyButton text={r.url} label="复制链接" />
                        : <span className="text-[11px] text-faint">—</span>}
                    </td>
                    <td className="text-right">
                      <div className="flex flex-wrap justify-end gap-1">
                        <button className="btn-ghost btn-sm"
                          onClick={() => { setEditing({ row: r, kind: 'max' }); setValue(String(r.max_uses ?? 0)) }}>
                          改次数
                        </button>
                        <button className="btn-ghost btn-sm"
                          onClick={() => { setEditing({ row: r, kind: 'ttl' }); setValue('24') }}>
                          改有效期
                        </button>
                        {r.state === 'active'
                          ? <button className="btn-ghost btn-sm" onClick={() => void act(r, 'disable')}>停用</button>
                          : <button className="btn-ghost btn-sm" onClick={() => void act(r, 'enable')}>启用</button>}
                        <button className="btn-ghost btn-sm text-danger"
                          onClick={() => void act(r, 'revoke')}>撤销</button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Modal open={!!editing} onClose={() => setEditing(null)}
        title={editing?.kind === 'max' ? '修改最大使用次数' : '修改有效期'}
        footer={<>
          <button className="btn-ghost btn-sm" onClick={() => setEditing(null)}>取消</button>
          <button className="btn-primary btn-sm" disabled={busy === 'edit'} onClick={() => void saveEdit()}>
            {busy === 'edit' ? <Spinner /> : null} 保存
          </button>
        </>}>
        <Field label={editing?.kind === 'max' ? '最大使用次数（0 = 不限）' : '有效期（小时，0 = 永久）'}>
          <input className="input" value={value} onChange={(e) => setValue(e.target.value)} />
        </Field>
      </Modal>
    </div>
  )
}

/** 客户端「分享」= 局域网分发：LAN 设备可通过下列地址直接取配置 */
function ClientLanShare({ kernel, hostId }: { kernel: string; hostId: string }) {
  const { push } = useToast()
  const [rows, setRows] = useState<any[]>([])
  const [lanIp, setLanIp] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get<{ host: any; lan: any[] }>(`/api/hosts/${hostId}/lan`)
      setRows(r.lan ?? [])
      setLanIp(r.host?.lan_ip ?? '')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setLoading(false) }
  }, [hostId, push])
  useEffect(() => { void load() }, [load])

  const refresh = async () => {
    setBusy(true)
    try {
      await api.post(`/api/hosts/${hostId}/clients/${kernel}/refresh`)
      push('ok', '已请求刷新')
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  const mine = rows.filter((r) => r.client_id === kernel)

  return (
    <div className="space-y-3">
      <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
        客户端的「分享」是**局域网分发**：本机已经有原项目自己的分发服务，
        同一局域网内的设备可以直接用下列地址取到配置。PCC 只读取与展示，不接管该服务。
      </div>
      <Card>
        <CardHeader title="局域网分发" icon={<Share2 size={13} />} dense
          subtitle={lanIp ? `本机局域网地址 ${lanIp}` : '未识别到局域网地址'}
          right={<button className="btn-outline btn-sm" onClick={() => void refresh()} disabled={busy}>
            {busy ? <Spinner /> : <RefreshCw size={12} />} 刷新
          </button>} />
        {loading ? (
          <div className="flex h-24 items-center justify-center"><Spinner /></div>
        ) : mine.length === 0 ? (
          <EmptyState compact icon={<Share2 size={18} />} title="该内核没有局域网分发入口"
            hint="可能要安装/启用该项目的客户端分发服务" />
        ) : mine.map((r) => (
          <div key={r.client_id} className="border-b border-line px-4 py-3 last:border-b-0">
            <div className="flex flex-wrap items-center gap-2">
              <ProjectMark projectId={kernel} name={KERNEL_LABEL[kernel]} size="sm" />
              <span className="text-[12.5px] font-medium">{r.service || '无 systemd 单元'}</span>
              <Badge tone={r.status === 'active' ? 'ok' : r.status ? 'warn' : 'neutral'} dot>
                {r.status || '未知'}
              </Badge>
              {r.pid ? <span className="text-[10.5px] text-faint">pid {r.pid}</span> : null}
              {r.port ? <span className="text-[10.5px] text-faint">端口 {r.port}</span> : null}
            </div>
            <div className="mt-1.5 flex flex-wrap items-center gap-2">
              {r.url ? (
                <>
                  <code className="min-w-0 flex-1 truncate rounded bg-elevated px-2 py-1 font-mono text-[10.5px]">
                    {r.url}
                  </code>
                  <CopyButton text={r.url} label="复制" />
                </>
              ) : (
                <span className="text-[11px] text-faint">
                  {r.url_masked || '暂无可用地址'}{r.notes ? ` · ${r.notes}` : ''}
                </span>
              )}
            </div>
            {r.token_path && (
              <div className="mt-1 text-[10px] text-faint">token 文件：{r.token_path}</div>
            )}
          </div>
        ))}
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

/* ------------------------------------------------------------------ 原生功能 */
/** 把 manifest 里登记的全部原项目动作列出来（按 group 分组 + 搜索）。
 *  目的：原面板有什么，Web 里就能找到什么，不因为导航设计而藏功能。 */
function NativeTab({ actions, readonly, onRun }:
  { actions: ActionDef[]; readonly: boolean; onRun: (a: ActionDef) => void }) {
  const [q, setQ] = useState('')
  const groups = useMemo(() => {
    const kw = q.trim().toLowerCase()
    const list = kw
      ? actions.filter((a) => (a.id + ' ' + a.title + ' ' + (a.description || ''))
        .toLowerCase().includes(kw))
      : actions
    const map = new Map<string, ActionDef[]>()
    for (const a of list) {
      const g = a.group || 'other'
      if (!map.has(g)) map.set(g, [])
      map.get(g)!.push(a)
    }
    return [...map.entries()].sort((a, b) => a[0].localeCompare(b[0]))
  }, [actions, q])

  const GROUP_LABEL: Record<string, string> = {
    service: '服务', config: '配置', nodes: '节点', lifecycle: '安装与内核',
    sharing: '分享', system: '诊断', pull: '订阅产物', core: '内核', other: '其它',
  }

  if (readonly) {
    return (
      <Card>
        <EmptyState compact icon={<Wrench size={18} />} title="只读内核"
          hint="Hysteria2 在 PCC 中不提供功能入口，请用 SSH。" />
      </Card>
    )
  }

  return (
    <div className="space-y-3">
      <Card>
        <Toolbar>
          <div className="relative">
            <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-faint" />
            <input className="input h-8 w-64 pl-8 text-[12.5px]" placeholder="搜索原项目功能（如：证书 / DNS / 测速）"
              value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
          <span className="text-[11px] text-faint">共 {actions.length} 项</span>
        </Toolbar>
        <div className="divide-y divide-line">
          {groups.length === 0 && (
            <EmptyState compact icon={<Search size={18} />} title="没有匹配的功能" />
          )}
          {groups.map(([g, list]) => (
            <div key={g} className="p-3">
              <div className="mb-1.5 flex items-center gap-1.5">
                <span className="label">{GROUP_LABEL[g] ?? g}</span>
                <span className="text-[10px] text-faint">{list.length}</span>
              </div>
              <div className="grid gap-1.5 sm:grid-cols-2">
                {list.map((a) => (
                  <div key={a.id} className="flex items-center justify-between gap-2 rounded-lg border border-line px-2.5 py-1.5">
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate text-[12px] font-medium">{a.title}</span>
                        {['high', 'critical'].includes(a.risk) && <RiskBadge risk={a.risk} />}
                      </div>
                      <div className="truncate text-[10px] text-faint">{a.id}</div>
                    </div>
                    <button className="btn-outline btn-sm shrink-0" onClick={() => onRun(a)}>执行</button>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      </Card>
    </div>
  )
}

/* ------------------------------------------------------------------ 单内核安装 / 卸载 */
/** 只影响当前内核 + 当前角色的一张卡。
 *
 *  设计口径（与用户要求一致）：
 *    * 安装 / 重装 → 直接调用内核自己的安装入口（交互式的会进网页终端）；
 *    * 卸载 → 先在 Web 里做一次**影响预览 + 显式确认**，再跳去原生终端，
 *      由内核自己的卸载脚本执行删除（PCC 从不自己 rm）。
 *    * 一键部署页仍然保留，这里只是"为了一个内核不用跑全套"。
 */
function LifecycleCard({ name, role, installed, lifecycle, onRun }:
  { name: string; role: 'server' | 'client'; installed: boolean
    lifecycle: LifecycleActions; onRun: (a: ActionDef) => void }) {
  const [confirming, setConfirming] = useState(false)
  const { install, installBatch, uninstall } = lifecycle
  if (!install && !uninstall) return null
  const roleLabel = role === 'server' ? '服务端' : '客户端'
  return (
    <>
      <Card>
        <CardHeader title="安装 / 卸载" icon={<Download size={13} />} dense
          subtitle={`只动 ${name || '本内核'} 的${roleLabel}这一个，不连带其它内核`} />
        <div className="space-y-2 p-3">
          {install && (
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="text-[12px] font-medium">{installed ? '重新安装' : '安装'}</div>
                <div className="truncate text-[10.5px] text-faint" title={install.title}>
                  {install.title}
                </div>
              </div>
              <button className="btn-outline btn-sm shrink-0" onClick={() => onRun(install)}>
                <Download size={12} /> {installed ? '重装' : '安装'}
              </button>
            </div>
          )}
          {installBatch && installBatch.id !== install?.id && (
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="text-[12px] font-medium">非交互安装</div>
                <div className="truncate text-[10.5px] text-faint" title={installBatch.title}>
                  {installBatch.title}
                </div>
              </div>
              <button className="btn-ghost btn-sm shrink-0" onClick={() => onRun(installBatch)}>
                <Play size={12} /> 执行
              </button>
            </div>
          )}
          {uninstall && (
            <div className="flex items-center justify-between gap-2 border-t border-line pt-2">
              <div className="min-w-0">
                <div className="text-[12px] font-medium text-danger">卸载</div>
                <div className="truncate text-[10.5px] text-faint" title={uninstall.title}>
                  {uninstall.title}
                </div>
              </div>
              <button className="btn-danger btn-sm shrink-0" onClick={() => setConfirming(true)}>
                <Trash2 size={12} /> 卸载…
              </button>
            </div>
          )}
        </div>
      </Card>

      {uninstall && (
        <Modal open={confirming} onClose={() => setConfirming(false)} width="lg"
          title={<span className="flex items-center gap-2">
            <Trash2 size={14} className="text-danger" /> 卸载 {name}（{roleLabel}）
          </span>}
          footer={<>
            <button className="btn-outline" onClick={() => setConfirming(false)}>取消</button>
            <button className="btn-danger" onClick={() => { setConfirming(false); onRun(uninstall) }}>
              去原生终端卸载
            </button>
          </>}>
          <div className="space-y-3">
            <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-[11.5px] leading-relaxed text-amber-300">
              <AlertTriangle size={14} className="mt-0.5 shrink-0" />
              <div>
                这次卸载由<b className="text-ink">内核自己的卸载脚本</b>执行：下一步会打开网页终端，
                脚本会再列一遍清单并要求你输入 <span className="kbd">yes</span>（部分内核要输 DELETE / DEL 等字面量）。
                PCC 不做任何删除，也不会替你回答确认。
              </div>
            </div>
            <ImpactPreview action={uninstall} />
            {uninstall.description && (
              <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2.5 text-[11.5px] leading-relaxed text-muted">
                {uninstall.description}
              </div>
            )}
            <div className="text-[11px] text-faint">
              只想停止服务、不想删文件？用「服务」页的「停止服务」（{roleLabel}）。
            </div>
          </div>
        </Modal>
      )}
    </>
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

/* ------------------------------------------------------------------ mihomo 来源与分组 */
/** 内核侧 Provider / 策略组的**只读**结构（GET /api/client/mihomo/structure）。
 *
 *  数据全部来自 mihomo 自己落盘的产物（conf/config.yaml + conf/providers/*.yaml
 *  + subscriptions.json）。PCC 不生成配置、不写文件，也不提供"在 Web 里选节点"
 *  的入口 —— 选中项在内核 API 里，这里只给 null 并说明原因。 */
interface MihomoProviderRow {
  name: string; type: string; path: string; path_abs: string
  file_present: boolean; file_expected: boolean; path_readable: boolean
  node_count: number; node_count_known: boolean; node_format: string
  node_names_sample: string[]
  health_check: { enable: boolean; url: string; interval: number | null; timeout: number | null } | null
  interval: number | null
  url_host: string
  source_name: string; source_kind: string; imported_at: string | null
  matched_by_group: string[]
  declared: boolean
  [k: string]: unknown
}
interface MihomoGroupRow {
  name: string; type: string; use: string[]; proxies: string[]
  selected: string | null; selected_known: boolean
  node_count: number; member_count: number
  use_count: number; proxies_count: number
  resolved: { nodes: string[]; groups: string[]; builtins: string[] }
  missing: { providers: string[]; proxies: string[]; provider_files: string[] }
  health_url: string
  interval: number | null
  [k: string]: unknown
}
interface MihomoStructure {
  available: boolean
  installed: boolean
  state: string
  reason: string | null
  source: string
  root: string
  conf_dir: string
  providers: MihomoProviderRow[]
  groups: MihomoGroupRow[]
  orphans: {
    providers_not_used: string[]
    groups_with_missing_provider: {
      group: string; missing_providers: string[]; missing_proxies: string[]
      missing_provider_files: string[]
    }[]
    provider_files_not_declared: { name: string; path: string; node_count: number; node_count_known: boolean }[]
  }
  counts: { node_total: number; providers: number; groups: number; provider_files: number }
  ledger: { path: string; present: boolean; error: string; entries: number }
  partial: boolean
  partial_fields: string[]
  extra: { selected_available: boolean; selected_note: string; notes: string[]; partial_total?: number }
}

const STATE_HINT: Record<string, { title: string; tone: 'neutral' | 'warn' | 'bad' }> = {
  not_installed: { title: '未找到 mihomo 客户端', tone: 'neutral' },
  config_missing: { title: '读不到 conf/config.yaml', tone: 'warn' },
  config_unparsed: { title: '配置解析不了', tone: 'warn' },
  role_not_client: { title: '仅客户端实例可看', tone: 'neutral' },
  empty: { title: '内核里还没有声明来源', tone: 'neutral' },
}

function MihomoStructureTab() {
  const [view, setView] = useState<MihomoStructure | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')

  const load = useCallback(async () => {
    setLoading(true); setErr('')
    try {
      setView(await api.get<MihomoStructure>('/api/client/mihomo/structure'))
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally { setLoading(false) }
  }, [])
  useEffect(() => { void load() }, [load])

  if (loading && !view) {
    return <div className="flex h-32 items-center justify-center gap-2 text-[12px] text-muted">
      <Spinner /> 读取内核的 provider / 策略组结构…
    </div>
  }
  if (err) {
    return (
      <Card>
        <EmptyState compact icon={<Layers size={18} />} title="读取失败"
          hint={err} />
      </Card>
    )
  }
  if (!view) return null

  const c = view.counts
  const head = (
    <CardHeader title="Provider" icon={<Layers size={13} />} dense
      subtitle={view.available
        ? `${c.providers} 个来源 · ${c.node_total} 个节点 · ${view.source}`
        : '内核结构读取不到'}
      right={<button className="btn-ghost btn-sm" onClick={() => void load()} disabled={loading}>
        <RefreshCw size={12} /> 刷新
      </button>} />
  )

  if (!view.available) {
    const hint = STATE_HINT[view.state] ?? { title: '内核结构不可用', tone: 'warn' as const }
    return (
      <Card>
        {head}
        <EmptyState compact icon={<Layers size={18} />} title={hint.title}
          hint={view.reason || '原因未知（内核侧没有返回说明）'} />
      </Card>
    )
  }

  return (
    <div className="space-y-3">
      {view.partial && (
        <div className="rounded-lg border border-warn/40 bg-warn-soft/40 px-3 py-2 text-[11.5px] leading-relaxed text-warn">
          <AlertTriangle size={12} className="mr-1 inline align-[-1px]" />
          部分解析失败：mihomo 的 YAML 里有 PCC 最小解析器不覆盖的写法，内容已跳过（不猜）。
          {view.partial_fields.length > 0 && (
            <span className="ml-1 font-mono text-[10.5px]">
              {view.partial_fields.slice(0, 4).join('；')}
              {(view.extra.partial_total ?? view.partial_fields.length) > 4 ? ' …' : ''}
            </span>
          )}
        </div>
      )}

      <Card>
        {head}
        {view.providers.length === 0 ? (
          <EmptyState compact icon={<Layers size={18} />} title="config.yaml 里没有 proxy-providers"
            hint="客户端还没有导入任何订阅；用「Web 面板」或「订阅来源」导入后这里会出现来源。" />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>来源</th><th>类型</th>
                  <th className="text-right">节点数</th><th>被哪些组引用</th>
                </tr>
              </thead>
              <tbody>
                {view.providers.map((p) => {
                  const broken = p.file_expected && !p.file_present
                  return (
                    <tr key={p.name}>
                      <td>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-medium">{p.source_name || p.name}</span>
                          {p.source_name && p.source_name !== p.name && (
                            <span className="tag font-mono">{p.name}</span>
                          )}
                          {broken && <Badge tone="bad">provider 文件缺失</Badge>}
                          {!p.file_expected && !p.file_present && <Badge tone="neutral">由内核拉取</Badge>}
                          {p.node_format === 'uri-list' && <Badge tone="info">URI 列表</Badge>}
                        </div>
                        <div className="mt-0.5 max-w-[320px] truncate font-mono text-[10.5px] text-faint"
                          title={p.path_abs || p.path}>
                          {p.path || '（未声明 path）'}
                        </div>
                      </td>
                      <td>
                        <span className="tag">{p.type || '—'}</span>
                        {p.url_host && (
                          <div className="mt-0.5 text-[10px] text-faint">{p.url_host}</div>
                        )}
                      </td>
                      <td className="text-right tabular-nums">
                        {p.node_count_known
                          ? p.node_count
                          : <span className="text-faint" title="文件缺失或解析不了，节点数未知">—</span>}
                      </td>
                      <td>
                        {p.matched_by_group.length ? (
                          <div className="flex flex-wrap gap-1">
                            {p.matched_by_group.map((g) => <span key={g} className="tag">{g}</span>)}
                          </div>
                        ) : (
                          <span className="text-[11px] text-warn">未被任何组引用</span>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card>
        <CardHeader title="策略组" icon={<ListTree size={13} />} dense
          subtitle={`${c.groups} 个组 · 成员数来自 provider 的真实节点数`}
          right={<span className="text-[10.5px] text-faint">选中项需要内核 API</span>} />
        {view.groups.length === 0 ? (
          <EmptyState compact icon={<ListTree size={18} />} title="config.yaml 里没有 proxy-groups"
            hint="没有策略组的客户端无法分流；先在 Web 面板里应用一次配置。" />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>组名</th><th>类型</th>
                  <th className="text-right">节点 / 成员</th>
                  <th>引用</th><th>当前选中</th>
                </tr>
              </thead>
              <tbody>
                {view.groups.map((g) => {
                  const miss = [
                    ...g.missing.providers.map((x) => ({ x, kind: 'provider' })),
                    ...g.missing.provider_files.map((x) => ({ x, kind: 'file' })),
                    ...g.missing.proxies.map((x) => ({ x, kind: 'proxy' })),
                  ]
                  return (
                    <tr key={g.name}>
                      <td className="font-medium">{g.name}</td>
                      <td><span className="tag">{g.type || '—'}</span></td>
                      <td className="text-right tabular-nums">
                        {g.node_count}
                        <span className="text-faint"> / {g.member_count}</span>
                      </td>
                      <td>
                        <div className="flex flex-wrap items-center gap-1">
                          {g.use.map((u) => <span key={'u' + u} className="tag">use: {u}</span>)}
                          {g.resolved.groups.map((u) => <span key={'g' + u} className="tag">{u}</span>)}
                          {g.resolved.builtins.map((u) => (
                            <span key={'b' + u} className="tag text-faint">{u}</span>
                          ))}
                          {g.resolved.nodes.map((u) => (
                            <span key={'n' + u} className="tag font-mono text-[10px]">{u}</span>
                          ))}
                          {miss.map((m) => (
                            <span key={m.kind + m.x}
                              className="rounded-md border border-danger/30 bg-danger-soft px-1.5 py-0.5 text-[10.5px] font-medium text-danger"
                              title={m.kind === 'proxy' ? '组里引用了不存在的节点名'
                                : m.kind === 'file' ? '声明了 provider 但文件不存在（内核会加载 0 个节点）'
                                  : '组里引用了不存在的 provider'}>
                              {m.kind === 'proxy' ? '缺失节点: ' : m.kind === 'file' ? '缺文件: ' : '缺失来源: '}
                              {m.x}
                            </span>
                          ))}
                          {!g.use.length && !g.proxies.length && (
                            <span className="text-[11px] text-warn">空组</span>
                          )}
                        </div>
                      </td>
                      <td className="text-[11px] text-faint">
                        {g.selected ?? '—'}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {(view.orphans.providers_not_used.length > 0
        || view.orphans.provider_files_not_declared.length > 0
        || view.orphans.groups_with_missing_provider.length > 0) && (
        <Card className="border-warn/40">
          <CardHeader title="对不上的地方" icon={<AlertTriangle size={13} />} dense
            subtitle="这些是真实排障线索：内核加载的不是你以为的那份结构" />
          <div className="divide-y divide-line">
            {view.orphans.groups_with_missing_provider.length > 0 && (
              <div className="px-4 py-2 text-[11.5px]">
                <span className="label">组引用了不存在的对象</span>
                {view.orphans.groups_with_missing_provider.map((m) => (
                  <div key={m.group} className="mt-1 flex flex-wrap items-center gap-1.5">
                    <span className="font-medium">{m.group}</span>
                    {m.missing_providers.map((x) => (
                      <Badge key={'p' + x} tone="bad">不存在的 provider：{x}</Badge>
                    ))}
                    {m.missing_provider_files.map((x) => (
                      <Badge key={'f' + x} tone="bad">provider 文件缺失：{x}</Badge>
                    ))}
                    {m.missing_proxies.map((x) => (
                      <Badge key={'x' + x} tone="bad">不存在的节点：{x}</Badge>
                    ))}
                  </div>
                ))}
              </div>
            )}
            {view.orphans.providers_not_used.length > 0 && (
              <div className="px-4 py-2 text-[11.5px]">
                <span className="label">provider 没被任何组引用</span>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {view.orphans.providers_not_used.map((x) => (
                    <span key={x} className="tag">{x}</span>
                  ))}
                </div>
                <div className="mt-1 text-[10.5px] text-faint">
                  内核会加载它们，但界面上选不到 —— 通常是组被删了或改名了。
                </div>
              </div>
            )}
            {view.orphans.provider_files_not_declared.length > 0 && (
              <div className="px-4 py-2 text-[11.5px]">
                <span className="label">文件在但 config.yaml 没声明</span>
                <div className="mt-1 flex flex-wrap gap-1.5">
                  {view.orphans.provider_files_not_declared.map((x) => (
                    <span key={x.name} className="tag">
                      {x.name}{x.node_count_known ? ` · ${x.node_count} 节点` : ''}
                    </span>
                  ))}
                </div>
                <div className="mt-1 text-[10.5px] text-faint">
                  这些节点现在不生效；在 Web 面板里应用一次配置才会被写进 proxy-providers。
                </div>
              </div>
            )}
          </div>
        </Card>
      )}

      <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[10.5px] leading-relaxed text-faint">
        只读：数据直接来自内核的 <code className="font-mono">{view.source || 'conf/config.yaml'}</code>
        {' + '}<code className="font-mono">conf/providers/*.yaml</code>
        {' + '}<code className="font-mono">subscriptions.json</code>
        {view.root ? <>，根目录 <code className="font-mono">{view.root}</code></> : null}。
        PCC 不写任何内核文件，也不代你在 Web 里选节点（请用内核自己的 Web 面板）。
        {view.extra.notes.length > 0 && <> {view.extra.notes.join('；')}</>}
        {!view.extra.selected_available && view.groups.length > 0 && (
          <div className="mt-1">「当前选中」暂不可见：{view.extra.selected_note}</div>
        )}
      </div>
    </div>
  )
}
