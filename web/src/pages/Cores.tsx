import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import {
  AlertTriangle, Boxes, ChevronRight, Download, RefreshCw, RotateCcw, TerminalSquare,
  Trash2,
} from 'lucide-react'
import {
  api, fmtTime, KERNEL_LABEL, type CoreState, type Host, type ProjectDef,
  type UnfinishedAction,
} from '../lib/api'
import { useStore } from '../lib/store'
import {
  CORE_CARD_FIELDS, CORE_CARD_LABELS, buildCoreCards, healthLabel, healthTone,
  installSummary, listenRowLabel, missingCores, shouldAutoScan, unfinishedBanner,
} from '../lib/coreCards'
import { consoleUrl } from '../lib/consoleNav'
import { onCoresChanged } from '../lib/nodesChanged'
import {
  Badge, Card, CardHeader, EmptyState, Help, PageHeader, ProjectMark, StatusPill, useToast,
} from '../components/ui'
import { AsyncButton } from '../components/AsyncButton'
import { CoresSkeleton } from '../components/Skeleton'
import { SharedServiceBlock } from '../components/SharedServiceBlock'
import { TunnelBlock } from '../components/TunnelBlock'
import { VendorSyncBlock } from '../components/VendorSyncBlock'

/** 「内核管理」页。
 *
 *  ⚠️ 这一页的硬规则（用户报告过"内核管理那边压根看不见内核"）：**四个内核永远列出**。
 *  以前两处"看不见"的原因都在渲染层：
 *    1. 三个内核的卡虽然 map 了三个 id，但 `installed` 为假时状态显示成 n/a，
 *       用户看不出"是没装还是坏了"；
 *    2. HY2 那张卡是 `installed ? 渲染 : null` —— 未安装时**整张卡消失**，
 *       于是"四个内核"实际只剩三个，客户端角色下 HY2 客户端检测失败时更是直接少一个。
 *  现在四张卡由 `buildCoreCards()` 统一产出（纯函数，见 lib/coreCards.ts），
 *  页面只负责画：名称 / 角色 / 版本 / 安装状态 / 服务状态 / 入口。
 *
 *  ⚠️ 第三条硬规则（用户 2026-12-11）：**内核只指四个代理内核**。
 *  这一页只有上半部分是"代理内核（4）"；分享服务叫**共享服务**、Argo 叫**隧道**，
 *  各自是页面下方独立的一块（`category=service` / `category=tunnel`），
 *  既不进内核计数，也不共用内核的安装/删除/更新文案。
 *
 *  ⚠️ 第二条硬规则（用户："Hysteria2 的样式和其他的还是有点不一致"）：**四张卡同一个模板**。
 *  字段顺序由 `CORE_CARD_FIELDS` 决定，内核之间的差异只允许是 `c.badges` 里的语义徽标
 *  （单协议 / 无客户端订阅…）。页面里**不许**再出现"按内核名判断/换样式"的写法 ——
 *  那正是"版本那一列一半带 v、一半不带"、以及 HY2 卡上曾经多出一段重复服务状态
 *  说明的来源（见 tests/test_core_card_uniform.py 的差异清单）。 */
export default function Cores() {
  const { role, projects } = useStore()
  const { push } = useToast()
  const [cores, setCores] = useState<CoreState[]>([])
  const [hosts, setHosts] = useState<Host[]>([])
  const [loading, setLoading] = useState(true)
  const [scanning, setScanning] = useState(false)
  const [err, setErr] = useState('')
  /** 「上次操作（卸载 x）未完成，控制台已断开」——来自后端持久登记，
   *  刷新页面后仍然存在；不再是"内存里那个会话还在不在"的猜测。 */
  const [unfinished, setUnfinished] = useState<UnfinishedAction[]>([])

  /** 本会话上次自动清点的时间戳（毫秒）。放在 sessionStorage 而不是内存：
 *  刷新页面后仍然记得"刚扫过"，不至于每刷新一次就打一轮探测。 */
const AUTO_SCAN_KEY = 'pcc.cores.lastAutoScan'

const currentRole: 'server' | 'client' = role === 'client' ? 'client' : 'server'
  const localHost = useMemo(() => hosts.find((h) => h.kind === 'local') ?? hosts[0] ?? null, [hosts])

  const load = useCallback(async () => {
    try {
      const [c, h, u] = await Promise.all([
        api.get<{ cores: CoreState[] }>('/api/cores'),
        api.get<{ hosts: Host[] }>('/api/hosts'),
        api.get<{ runs: UnfinishedAction[] }>('/api/actions/unfinished')
          .catch(() => ({ runs: [] as UnfinishedAction[] })),
      ])
      setCores(c.cores ?? [])
      setHosts(h.hosts ?? [])
      setUnfinished((u.runs ?? []).filter((r) => r.state !== 'done'))
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  /** 装/卸内核、删节点之后重拉（审计 ❌-6 (b) / P1）：后端 `post_action` 已自动
   *  清点写库，这里只重拉，不重复触发扫描。 */
  useEffect(() => onCoresChanged(() => { void load() }), [load])

  /** **四个内核，永远四个**——`buildCoreCards` 不看"装没装"，只看常量顺序。
   *
   *  ⚠️ 必须把**本机 host_id** 传下去：`/api/cores` 返回库里**所有 host** 的行
   *  （`ORDER BY host_id, project_id, role`），历史 host 的行会按 host_id 排序先到，
   *  于是「内核版本」画的是那台离线老主机的空行（HY2 只在 local 上有行 → 看起来正常）。
   *  这正是 3a2ee04 那次"内核管理只看本机"修过、重构时又丢掉的口径。 */
  /** **内核区只渲染 category=kernel**：共享服务 / 隧道的行即便混在 /api/cores
   *  里也进不来（它们有各自的区块）。所以「代理内核（4）」这个标题是数据保证的。 */
  const cards = useMemo(
    () => buildCoreCards(cores, currentRole, { hostId: localHost?.id })
      .filter((c) => c.category === 'kernel'),
    [cores, currentRole, localHost])
  const missing = useMemo(() => missingCores(cards), [cards])
  const summary = useMemo(() => installSummary(cards), [cards])

  /** 清点本机 = `POST /api/hosts/{id}/scan`（唯一会刷新 DB 快照的入口）。
   *
   *  ⚠️ 用户"看不见内核"的**真正机制**在这里：`GET /api/cores` 读的是数据库快照，
   *  不是实时探测。旧页面进来自动调用的是 `load()`（只读快照），从不触发清点，
   *  于是探测逻辑修好了、页面也还是旧状态 —— 除非用户自己发现右上角那个按钮。
   *  所以客户端角色**进页面就自动清点一次**（`needsScan()` 控制频率，见 lib/coreCards）。 */
  const scan = React.useCallback(async (opts: { auto?: boolean } = {}) => {
    const id = localHost?.id ?? 'local'
    setScanning(true)
    try {
      const r = await api.post<{
        ok?: boolean; cores?: number; nodes?: number
        kernels?: number; services?: number; tunnels?: number
      }>(`/api/hosts/${id}/scan`)
      // 计数分开：`kernels` 只算 category=kernel；共享服务与隧道各自一个数，
      // 不再合并成"内核 N 个"（`cores` 是组件行数，仅作老接口兜底）。
      if (!opts.auto) {
        push('ok', `扫描完成：内核 ${r.kernels ?? r.cores ?? 0}，`
          + `共享服务 ${r.services ?? 0}，隧道 ${r.tunnels ?? 0}，节点 ${r.nodes ?? 0}`)
      }
      await load()
      return r
    } catch (e) {
      // 自动清点失败不弹错误（页面仍显示快照 + 上次清点时间），但手动点必须报
      if (!opts.auto) push('err', e instanceof Error ? e.message : String(e))
      return null
    } finally {
      setScanning(false)
    }
  }, [localHost, load, push])

  /** 首次进入**自动清点一次**：否则页面只会复述旧快照。
   *
   *  只看"快照年龄"不够（快照刚好很新时就不扫了，看起来像没生效），
   *  所以再加一层会话节流：本会话没扫过（或快照过旧）就扫，扫过 120s 内不重复。 */
  const autoScanRef = React.useRef(false)
  useEffect(() => {
    if (autoScanRef.current || !localHost) return
    autoScanRef.current = true
    let lastAuto = 0
    try {
      lastAuto = Number(window.sessionStorage.getItem(AUTO_SCAN_KEY) || 0)
    } catch { lastAuto = 0 }
    if (!shouldAutoScan(localHost.last_scan_at, lastAuto)) return
    try { window.sessionStorage.setItem(AUTO_SCAN_KEY, String(Date.now())) } catch { /* 隐私模式 */ }
    void scan({ auto: true })
  }, [localHost, scan])

  if (loading) {
    return <CoresSkeleton />
  }

  const kernelInfo = (id: string) => (projects as ProjectDef[]).find((p) => p.id === id)
  const roleLabel = currentRole === 'server' ? '服务端' : '客户端'

  return (
    <div className="space-y-4 fade-in-150">
      <PageHeader
        title="代理内核（4）"
        subtitle={`${localHost?.name || '本机'} · ${roleLabel} · 上次清点 ${
          localHost?.last_scan_at ? fmtTime(localHost.last_scan_at) : '从未（进入本页会自动清点一次）'}${
          scanning ? ' · 正在清点…' : ''}`}
        badge={<Badge tone={currentRole === 'server' ? 'accent' : 'info'}>{currentRole === 'server' ? 'Server' : 'Client'}</Badge>}
        actions={<AsyncButton variant="primary" size="sm" icon={<RefreshCw size={14} />}
          title="重新探测本机四个内核（只读，不改任何配置）"
          onAction={async () => {
            const r = await scan({})
            if (!r) throw new Error('清点没有完成：原因见页面顶部的错误提示')
          }}>
          扫描本机
        </AsyncButton>}
      />

      {err && (
        <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[12px] text-danger">{err}</div>
      )}

      {/* 「上次操作没做完」：红色横幅，刷新后仍然在（数据来自 action_runs 持久登记）。
          卸载/安装走控制台时，浏览器一断，内存里的会话就没了；以前这一页只会
          复述旧快照，用户不知道上次那个卸载停在半路。 */}
      {unfinished.length > 0 && (
        <div className="space-y-2">
          {unfinished.slice(0, 3).map((run) => {
            const info = unfinishedBanner({
              title: run.title ?? run.action_id,
              actionId: run.action_id,
              state: run.state,
              running: run.running,
              startedAt: run.started_at,
            })
            const pid = run.project_id
            const runRole = (run.role === 'client' ? 'client' : 'server') as 'server' | 'client'
            return (
              <div key={run.id} className={clsx(
                'rounded-lg border px-3 py-2.5',
                info.tone === 'bad'
                  ? 'border-danger/40 bg-danger-soft'
                  : 'border-warn/40 bg-warn-soft')}>
                <div className="flex items-start gap-2">
                  <AlertTriangle size={14} className={clsx('mt-0.5 shrink-0',
                    info.tone === 'bad' ? 'text-danger' : 'text-warn')} />
                  <div className="min-w-0 flex-1">
                    <div className={clsx('text-[12.5px] font-semibold',
                      info.tone === 'bad' ? 'text-danger' : 'text-warn')}>
                      {info.title}
                    </div>
                    <div className="mt-0.5 text-[11px] leading-relaxed text-muted">
                      {info.detail}
                      {run.reason ? ` · ${run.reason}` : ''}
                      {run.core?.state_health
                        ? ` · 当前内核状态：${run.core.state_health}` : ''}
                      {run.core?.health_reason ? `（${run.core.health_reason}）` : ''}
                    </div>
                    <div className="mt-2 flex flex-wrap gap-2">
                      <button className="btn-outline btn-sm" onClick={() => { void scan({}) }}>
                        <RefreshCw size={12} /> 查看当前状态
                      </button>
                      <Link className="btn-outline btn-sm"
                        to={consoleUrl({ hostId: localHost?.id ?? 'local', projectId: pid,
                          role: runRole, actionId: run.action_id })}
                        title="重新打开同一个动作的控制台">
                        <RotateCcw size={12} /> 重新执行
                      </Link>
                      <Link className="btn-outline btn-sm"
                        to={consoleUrl({ hostId: localHost?.id ?? 'local', projectId: pid,
                          role: runRole,
                          actionId: `core.uninstall.${runRole}` })}
                        title="跑内核自己的卸载器，把残留清掉">
                        <Trash2 size={12} /> 清理残留
                      </Link>
                      <button className="btn-ghost btn-sm ml-auto" title="只隐藏这条提示，不执行任何操作"
                        onClick={async () => {
                          try {
                            await api.del(`/api/actions/unfinished/${run.id}`)
                            setUnfinished((v) => v.filter((x) => x.id !== run.id))
                          } catch { /* 已处理过 */ }
                        }}>我知道了</button>
                    </div>
                  </div>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* 语义澄清（用户反馈："我无法分别是安装的是我的那个项目的东西，还是安装这个内核"）：
          这一页与这里的卡片**只**是内核。PCC 自己的版本/更新是另一件事，不在这页。 */}
      <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
        <Boxes size={12} className="mr-1 inline" />
        这里固定列出<b className="text-ink">四个内核</b>（Xray / Mihomo / Sing-box / Hysteria2）：
        版本、节点数、配置校验。<b className="text-ink">已装的进工作区，没装的那张卡直接给「安装」入口</b>。
        <b className="text-ink">PCC 自身的版本与更新不在这页</b>，它在「设置 → 系统」里（更新 PCC 不影响内核）。
      </div>

      {/* 状态条：四核全景一句话（全部已安装时明确说"全部已安装"，不留白） */}
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px]">
        <span className="text-muted">本机内核</span>
        <Help what="卡片上的「服务状态：」一律是本机 systemd 的读数（运行中（正常）/ 未运行），只是读数、不需要处理。" />
        <Badge tone={missing.length ? 'warn' : 'ok'} dot>{summary}</Badge>
        {missing.length > 0 && (
          <Link to="/setup" className="ml-auto flex items-center gap-1 font-medium text-accent-ink">
            <Download size={12} /> 去部署缺失的 {missing.length} 个内核
          </Link>
        )}
      </div>



      {/* 四个内核：**不按 installed 过滤**，一张都不能少；
          四张卡**同一个模板**（字段由 CORE_CARD_FIELDS 决定，差异只走语义徽标）。 */}
      <div className="grid gap-3 lg:grid-cols-2 xl:grid-cols-4">
        {cards.map((c) => {
          const info = kernelInfo(c.id)
          return (
            <div key={c.id} className={clsx(
              'card card-hover group flex flex-col p-4',
              c.needsAttention
                ? 'border-danger/50 bg-danger-soft/40'
                : (c.installed ? '' : 'border-dashed'))}>
              {/* 标题行：名称 + 状态 + 语义徽标（徽标由数据算，不按内核名特判） */}
              <div className="flex items-start gap-3">
                <ProjectMark projectId={c.id} name={c.name} size="lg" />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="truncate text-[14px] font-semibold">{c.name}</span>
                    {/* 半安装/失败**必须**红色直说，不再借 StatusPill 显示"运行中/已停止" */}
                    {c.needsAttention ? (
                      <Badge tone={healthTone(c.stateHealth)} dot>
                        {healthLabel(c.stateHealth, c.running)}
                      </Badge>
                    ) : (
                      <StatusPill state={c.installed ? c.serviceStatus : 'n/a'} />
                    )}
                    {c.badges.map((b) => (
                      <Badge key={b.id} tone={b.tone} title={b.title}>{b.label}</Badge>
                    ))}
                  </div>
                  <div className="mt-0.5 truncate font-mono text-[10px] text-faint">
                    {info?.repository ?? c.id}
                  </div>
                </div>
              </div>

              {c.needsAttention && (
                <div data-keep className="mt-2 rounded-md border border-danger/30 bg-danger-soft px-2 py-1.5 text-[10.5px] leading-relaxed text-danger"
                  title={c.healthReason || '安装不完整：缺单元/二进制/安装目录中的至少一件'}>
                  <AlertTriangle size={11} className="mr-1 inline" />
                  {c.healthReason || (c.stateHealth === 'failed'
                    ? '服务单元处于 failed：启动失败'
                    : '这套安装不完整（单元/内核/目录缺一件），需要清理残留或重新安装')}
                  {c.stateHealth === 'failed' && (
                    <div className="mt-1 text-muted">
                      启动失败常见原因：端口被占用（例如 443/UDP 被 nginx 占用）、证书或权限不足。
                      请进入工作区「日志」看内核原文；改端口或停掉占用方后再启动。
                    </div>
                  )}
                </div>
              )}

              {/* 固定字段组：顺序 = CORE_CARD_FIELDS，四核一个字段都不差
                  （角色 / 内核版本 / 安装状态 / 服务状态 / 开机自启 / 节点） */}
              <div className="mt-3 grid grid-cols-2 gap-x-2 gap-y-1.5 text-[11px]">
                <div>
                  <div className="text-faint">{CORE_CARD_LABELS[CORE_CARD_FIELDS[0]]}</div>
                  <div>{roleLabel}</div>
                </div>
                <div>
                  <div className="text-faint">{CORE_CARD_LABELS[CORE_CARD_FIELDS[1]]}</div>
                  {/* 这一格**永远有字**，而且要说清"为什么现在没有"：
                      有版本 → 显示版本；
                      正在清点 → 显示「清点中…」（刚进页面时会先看到上一次的快照，
                      清点完成后自动刷新，不该让用户以为是"内核坏了"）；
                      真没有 → 「—」+ 悬停说明。 */}
                  <div className={clsx('truncate tabular-nums', !c.version && 'text-faint')}
                    title={c.version
                      ? (c.engineVersion || c.version)
                      : (scanning
                        ? '正在清点本机，完成后会自动刷新'
                        : `${c.name} 没有上报内核版本：可能是没装、或还没「扫描本机」`)}>
                    {c.version || (scanning ? '清点中…' : '—')}
                  </div>
                  {/* 项目版本与内核版本**分开显示**：mihomo 的项目版本是提交哈希
                      （52f8a1b…）、xray 的 dialer 是 2.8.17，混在一起会被当成内核版本。
                      没有项目版本的内核（HY2 客户端）这一行不出现 —— 不是"少一个字段"。 */}
                  {c.projectVersion && c.projectVersion !== c.version && (
                    <div className="truncate text-[10px] text-faint" title={`项目版本 ${c.projectVersion}`}>
                      项目 {c.projectVersion}
                    </div>
                  )}
                </div>
                <div>
                  <div className="text-faint">{CORE_CARD_LABELS[CORE_CARD_FIELDS[2]]}</div>
                  <div>{c.installed ? <Badge tone="ok">已安装</Badge> : <Badge tone="warn">未安装</Badge>}</div>
                </div>
                <div>
                  <div className="text-faint">{CORE_CARD_LABELS[CORE_CARD_FIELDS[3]]}</div>
                  {/* 状态读数的口径说明在**页面级**只写一次（见上面那句），
                      卡片里只把这个读数放到 hover 上，不逐卡重复同一段话。 */}
                  <div data-keep className={clsx(c.needsAttention ? 'text-danger' : (c.installed ? (c.running ? 'text-ok' : 'text-warn') : 'text-faint'))}
                    title={c.needsAttention
                      ? (c.healthReason || '这套安装不完整/失败：需要清理残留或重新安装')
                      : (c.installed
                        ? (c.running ? '本机 systemd 读数：运行中（正常）'
                          : '本机 systemd 读数：未运行；需要的话进工作区点「启动」')
                        : `${KERNEL_LABEL[c.id] ?? c.id} 没装在本机，没有服务状态`)}>
                    {c.needsAttention
                      ? healthLabel(c.stateHealth, false)
                      : (c.installed
                        ? (c.running ? '运行中（正常）' : (c.serviceStatus || '未运行'))
                        : '—')}
                  </div>
                </div>
                <div>
                  <div className="text-faint">{CORE_CARD_LABELS[CORE_CARD_FIELDS[4]]}</div>
                  <div className={clsx(c.enabled == null ? 'text-faint' : c.enabled ? 'text-ok' : 'text-warn')}>
                    {c.enabled == null ? (c.installed ? '未知' : '—') : c.enabled ? '已启用' : '未启用'}
                  </div>
                </div>
                <div>
                  <div className="text-faint">{CORE_CARD_LABELS[CORE_CARD_FIELDS[5]]}</div>
                  <div className="tabular-nums">{c.nodeCount}</div>
                  <div className="truncate text-[10px] text-faint"
                    title={c.protocols.length ? `协议：${c.protocols.join(' / ')}` : `${KERNEL_LABEL[c.id] ?? c.id} 没上报协议`}>
                    协议 {c.protocols.length ? c.protocols.join(' / ') : '—'}
                  </div>
                </div>
              </div>

              {/* 「局域网接入」：四核**同一块**（有数据就列，没有就一条横线）。
                  以前这块只在 HY2 卡上出现，是"HY2 样式和别人不一样"的来源之一。 */}
              <div className="mt-2 rounded-md border border-line bg-elevated px-2 py-1.5 text-[10.5px] leading-relaxed">
                <div className="text-faint">{CORE_CARD_LABELS[CORE_CARD_FIELDS[6]]}</div>
                {c.listenRows.length === 0
                  ? <div className="text-muted">—（不向本页上报端口；完整入口见「局域网出口」）</div>
                  : c.listenRows.map((r) => (
                    <div key={`${r.kind}-${r.address}`} className="font-mono">{listenRowLabel(r)}</div>
                  ))}
              </div>

              <div className="mt-3 flex items-center justify-between border-t border-line pt-2.5 text-[11px]">
                <span className="flex items-center gap-1 text-faint">
                  <TerminalSquare size={11} />
                  {c.unit || (c.installed ? '—' : '未登记服务单元')}
                </span>
                {c.needsAttention ? (
                  /* 半安装/失败：**两个入口**（用户明确要求）——清理残留 / 重新安装，
                     不再只给一个"进入工作区"让用户去猜。 */
                  <span className="flex items-center gap-2">
                    <Link to={consoleUrl({
                      hostId: localHost?.id ?? 'local', projectId: c.id,
                      role: currentRole, actionId: `core.uninstall.${currentRole}`,
                    })}
                      className="flex items-center gap-1 font-medium text-danger"
                      title="跑内核自己的卸载器（保留数据），把单元/二进制/目录的残留收干净">
                      <Trash2 size={12} /> 清理残留
                    </Link>
                    <Link to="/setup" className="flex items-center gap-1 font-medium text-accent-ink"
                      title="去「一键安装」按内核自己的脚本重装">
                      <RotateCcw size={12} /> 重新安装
                    </Link>
                  </span>
                ) : c.installed ? (
                  <Link to={`/cores/${c.id}`}
                    className="flex items-center gap-1 font-medium text-accent-ink">
                    进入工作区 <ChevronRight size={12} className="transition-transform group-hover:translate-x-0.5" />
                  </Link>
                ) : (
                  <Link to="/setup" className="flex items-center gap-1 font-medium text-accent-ink"
                    title="本机没有安装：去「一键安装」里装（装的是内核自己的脚本）">
                    <Download size={12} /> 安装
                  </Link>
                )}
              </div>
            </div>
          )
        })}
      </div>

      {/* 四个都没装时仍然有内容：说清楚下一步去哪、为什么可能看着"空" */}
      {missing.length === cards.length && (
        <Card>
          <CardHeader title="四个内核都没在本机检测到" icon={<Boxes size={13} />} dense
            subtitle="这通常意味着还没装，也可能是没扫描过；两种情况的下一步都在下面" />
          <div className="space-y-1.5 px-4 py-3 text-[11.5px] leading-relaxed text-muted">
            <div>① 先点右上角<b className="text-ink">「扫描本机」</b>重新探测一次（只读，不改任何配置）。</div>
            <div>② 还是空的话，去<b className="text-ink">「一键安装」</b>装内核本体——装的是各项目自己的安装脚本。</div>
            <Link to="/setup" className="btn-primary btn-sm mt-1 inline-flex">
              <Download size={12} /> 去部署内核
            </Link>
          </div>
        </Card>
      )}

      {/* 只装了一部分：把"缺哪几个"点名，省得用户去猜 */}
      {missing.length > 0 && missing.length < cards.length && (
        <EmptyState icon={<Boxes size={18} />} title={`还缺 ${missing.length} 个内核`}
          hint={`${missing.map((c) => c.name).join('、')} 没在本机检测到；点卡片上的「安装」或去「一键安装」一次装齐。`} />
      )}

      {/* 「内核发布版」：vendor/ 里的内核仓库副本与内核仓库当前 HEAD 的差距。
          用户担心的是"某个内核更新了、我们这边没同步"——这一块把差距说清并给同步入口。
          它同样**不是第六个内核**：不进内核计数，只讲发布副本的来历。 */}
      <VendorSyncBlock />

      {/* 内核区到此结束。下面两块**不是内核**，各自独立：
          共享服务（category=service）与隧道（category=tunnel）。
          它们只在服务端实例上有意义，所以客户端角色不渲染。 */}
      {currentRole === 'server' && (
        <>
          <SharedServiceBlock cores={cores} hostId={localHost?.id} readOnly
            onRefresh={() => { void scan({ auto: true }) }}
            onChanged={() => { void load() }} />
          <TunnelBlock cores={cores} hostId={localHost?.id} readOnly
            onChanged={() => { void load() }} />
        </>
      )}
    </div>
  )
}
