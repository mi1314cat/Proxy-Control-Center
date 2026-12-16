import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import clsx from 'clsx'
import {
  Activity, AlertTriangle, ArrowUpCircle, Ban, Boxes, ChevronLeft, ChevronRight, Download,
  FileCode2, Info, Layers, ListTree, Play, Power, RefreshCw, RotateCw, ScrollText, ServerCog,
  Settings2, ShieldCheck, SlidersHorizontal, Square, Trash2, Plus, Search,
  TerminalSquare, Share2, ExternalLink, Wrench, Network, Route, XCircle,
  type LucideIcon, Archive, PackageCheck, FolderSync,
} from 'lucide-react'
import {
  api, ApiError, fmtBytes, fmtTime, timeAgo, KERNEL_LABEL, NODE_DELETE_CONFIRM, STATE_LABEL,
  type ActionDef, type CoreState, type Host, type NodeClientConfig as NodeClientConfigData,
  type NodeRow, type ProjectDef,
} from '../lib/api'
import { withBase } from '../lib/base'
import { useStore } from '../lib/store'
import {
  actionTarget, consoleUrl, HY2_NODE_FORM_TAB, isNodeCreateAction, menuTarget,
  nodeCreateGoesToForm,
} from '../lib/consoleNav'
import {
  isServiceOp, SERVICE_OP_BUSY, serviceOpOf, serviceToast,
  type ServiceOp, type ServiceOpResult,
} from '../lib/serviceOps'
import {
  actionEffect, actionTier, TIER_META, type ActionTier,
} from '../lib/actionTiers'
import { pickNodeCreate } from '../lib/nodeCreateChoice'
import { onCoresChanged } from '../lib/nodesChanged'

import {
  Badge, BlankState, Card, CardHeader, EmptyState, Field, Help, KV, LoadingState, PageHeader,
  ProjectMark, RiskBadge, Spinner, StatusPill, Tabs, Toolbar, useToast, CopyButton, Modal, Progress,
  RowActions,
  type HelpSpec,
} from '../components/ui'
import { AsyncButton } from '../components/AsyncButton'
import { ActionRunner, ImpactPreview, TaskDrawer } from '../components/ActionRunner'
import {
  Hy2ClientAccessCard, Hy2FeaturesCard, Hy2IntroBar, Hy2NodesRelayTab, Hy2NodesTab,
  Hy2ShuntTab,
} from '../components/Hy2Workspace'
import { Hy2Doctor } from '../components/Hy2Doctor'
import { DownloadButton } from '../components/DownloadButton'
import { NodeTableSkeleton } from '../components/Skeleton'
import { NodeSchemaForm } from '../components/NodeSchemaForm'
import { NodeClientConfig } from '../components/NodeClientConfig'
import { NodeShareDialog } from '../components/NodeShareDialog'
import {
  fieldsOf as nodeFieldsOf, presetsOf as nodePresetsOf, protocolsOf as nodeProtocolsOf,
  type NodeSchemaDoc, type NodeSchemaField,
} from '../lib/nodeSchema'
import {
  buildProtocolChoices, groupProtocolChoices, pickDefaultProtocol, protocolDisplay,
  protocolOptionLabel, protocolsToProbe,
} from '../lib/protocolChoices'
import { useProtocolSupport } from '../lib/protocolAvailability'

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
  | 'config' | 'service' | 'logs' | 'native' | 'advanced'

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

/* ====================================================================== 三区块的语义
 * 用户原话："你那上面显示的安装更新，我无法分别是安装的是我的那个项目的东西，
 * 还是安装这个内核。" —— 混在一起的是**三件完全不同的事**：
 *
 *   ① 这个内核        内核本体：版本 / 是否安装 / 单元状态 / 安装·重装·更新·卸载
 *   ② 内核工具(kctl)  PCC 调内核用的适配层（vendor/kctl → <install_dir>/kctl.sh），
 *                     不是内核本体，重新分发只覆盖一个 .sh 文件
 *   ③ PCC 自身        PCC 控制台（server/web/manifests），更新**不影响内核**
 *
 * 三者各有自己的标题、自己的"这会动什么"，按钮互不串台。
 */

/** `GET /api/kernels/cli` 里本内核的那一条（只读；`?refresh=1` = 清缓存重探）。 */
interface KctlInfo {
  available: boolean
  /** kctl.sh 的实际落点路径（后端 find_kctl 找到的第一个） */
  kctl: string
  role?: string
  /** **实际安装根**与来源（hy2 / sing-box 由后端自动探测，见 kctlroot）。
   *
   *  2026-12-11 验收：Hysteria2 装在 /etc/hysteria 而 kctl 默认找
   *  /root/catmi/hy2 → 永远"安装目录不存在"；sing-box 的 /opt/sing-box 布局
   *  也不在 kctl 候选里。后端现在探到根后既注入给 kctl，也在这里回显 ——
   *  用户第一次能看见"它到底在看哪个目录"。 */
  root?: string
  root_source?: string
  root_valid?: boolean | null
  root_probed?: string[]
  vendor?: {
    distributable?: boolean
    installed?: boolean
    /** uptodate | stale | present | missing | not-installed */
    state?: string
    role?: string
    installed_path?: string
    vendor_sha256?: string
    vendor_commit?: string
  }
}

/** PCC 自身的版本（`GET /api/system` 的 server.version）。 */
interface PccVersion {
  version: string; codename: string; commit: string; protocol_version: number
  release?: string; pin?: string
}

/** 危险动作的二次确认：**同一份**弹窗实现，供停止 / 更新内核 / 卸载共用。
 *  以前卸载有一份自己的 Modal、停止直接就跑，用户看不到"会影响什么"。 */
interface DangerSpec {
  title: string
  danger: boolean
  /** 会做什么 */
  what: string[]
  /** 不会动什么 */
  keep: string[]
  action: ActionDef
  /** 交给内核自己的执行入口（PTY 会跳控制台）时的一句说明 */
  how?: string
}

/** 「这个动作要在机器上执行」的说明弹窗（重新分发 kctl / 更新 PCC）。
 *  网页没有对应的写入口时，不给假按钮，给一句准确的话 + 可复制的命令。 */
interface CommandSpec {
  title: string
  what: string[]
  keep: string[]
  commands: { cmd: string; why: string }[]
  warn?: string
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

/** 日常项（默认都在）。用户原话："简单的操作放上面，精细化的操作专门找一个高级设置界面。"
 *
 *  所以条上只留日常动作：概览 / 节点 /（HY2 的中继、分流）/ 协议 / 分享 / 日志。
 *  **配置（全文）/ 服务详情 / 原生功能全集** 这三块是精细操作，全部收进末尾的
 *  「高级」Tab（见 `AdvancedSection`）；「高级」永远最后、且默认不选中。 */
const TABS: { id: TabId; label: string; icon: LucideIcon }[] = [
  { id: 'overview', label: '概览', icon: Info },
  { id: 'nodes', label: '节点', icon: ListTree },
  { id: 'protocols', label: '协议', icon: Boxes },
  { id: 'share', label: '分享', icon: Share2 },
  { id: 'logs', label: '日志', icon: ScrollText },
]

/** 「高级」Tab：证书 / ECH / 拥塞 / 跳跃 / 分流原文、unit、路径、kctl 命令回显。
 *  单独一个常量是因为它必须固定在**最后**、并且测试要钉住"默认不选中"。 */
const ADVANCED_TAB: { id: TabId; label: string; icon: LucideIcon } =
  { id: 'advanced', label: '高级', icon: SlidersHorizontal }

/* ---------------------------------------------------------------- 去重清单的落点 */
/** 顶部「常用操作」条**独占**的服务动词（base id；client 角色自动加 `.client`）。
 *
 *  用户反馈"上面有很多按钮，有些重复"：同一件事以前在三个地方各有一个按钮
 *  （页头、概览的「常用操作」卡、服务 Tab）。现在只有一条：顶部操作条。
 *  其它地方一律**过滤掉**这几个动作（见 `excludeQuickVerbs`），
 *  `tests/test_console_nav.py::QuickBarDedupeTest` 会扫源码钉住这一点。 */
const QUICK_VERBS = ['service.start', 'service.stop', 'service.restart'] as const

/** 本角色的动作 id：服务端用 base，客户端用 `<base>.client`（清单里就是这么登记的）。 */
function roleActionId(base: string, role: 'server' | 'client'): string {
  return role === 'client' ? `${base}.client` : base
}

/** 这个动作是不是"已在顶部操作条里"的服务动词（服务 Tab / 概览要把它去掉）。 */
function isQuickVerb(id: string): boolean {
  return QUICK_VERBS.some((base) => id === base || id === `${base}.client`)
}

/** 过滤掉顶部操作条已经负责的动作 —— **唯一**的去重实现，各处共用。 */
function excludeQuickVerbs(list: ActionDef[]): ActionDef[] {
  return list.filter((a) => !isQuickVerb(a.id))
}

/* ---------------------------------------------------------------- 危险动作的文案 */
/** 具体内核名（Xray / Mihomo / Sing-box / Hysteria2）：界面上一律写名字，不写"这个内核"。 */
function kname(projectId: string, fallback = ''): string {
  return KERNEL_LABEL[projectId] ?? (fallback || projectId)
}

type DangerKind = 'stop' | 'update' | 'uninstall'

interface DangerCtx {
  name: string; roleLabel: string; unit: string; version: string; installDir: string
}

/** 把"停止 / 更新内核 / 卸载"各自会影响什么、不会影响什么，说清楚。
 *  纯函数（不碰 React），测试可以直接断言文案口径。 */
function buildDanger(kind: DangerKind, action: ActionDef, c: DangerCtx): DangerSpec {
  if (kind === 'stop') {
    return {
      title: `停止 ${c.name}（${c.roleLabel}）`,
      danger: false,
      action,
      what: [
        `停掉 systemd 单元 ${c.unit}`,
        '已经连着的客户端会立刻断开，需要重连（配置没变，再点「启动」就回来）',
      ],
      keep: [
        '配置文件：PCC 不写任何 yaml / json',
        `内核二进制与安装目录 ${c.installDir}`,
        'kctl.sh（那是 ② 内核工具，与停止无关）',
        '开机自启设置：只是停，不是禁用 —— 机器重启后它还会起来（想彻底别起请用内核自己的 disable）',
      ],
      how: '走内核自己的服务停止入口（非交互，结果进任务日志）',
    }
  }
  if (kind === 'update') {
    return {
      title: `更新 ${c.name}（${c.roleLabel}）内核`,
      danger: false,
      action,
      what: [
        `把 ${c.name} 换到内核脚本自己判定的最新版：当前 ${c.version || '未知'} → 最新版本由内核脚本决定（PCC 不指定版本号）`,
        '更新过程中服务单元会被重启一次，连接会断一下',
        '要不要迁移配置、要不要备份，由内核自己的脚本决定，PCC 不代劳',
      ],
      keep: [
        '节点与证书：PCC 不写配置目录，也不会删文件',
        'PCC 自身（③）和 kctl.sh（②）都不在这个动作里 —— 更新内核不等于更新 PCC',
      ],
      how: '会打开控制台执行内核自己的更新菜单（PCC 不代跑、不预填答案）',
    }
  }
  const builtin = (action as ActionDef & { exec_kind?: string }).exec_kind === 'builtin'
  return {
    title: `卸载 ${c.name}（${c.roleLabel}）`,
    danger: true,
    action,
    what: [
      builtin
        ? 'PCC 先自动打包备份，再调用内核自己的卸载入口，最后逐条清掉内核脚本留下的残留'
        : '由内核自己的卸载脚本删除它（下一步在控制台里还会再确认一次）',
      ...(action.impact?.deletes ?? []),
    ],
    keep: action.impact?.keeps?.length
      ? action.impact.keeps
      : ['PCC 自身与其它内核', '本机的 kctl.sh（② 内核工具）'],
    how: builtin
      ? '确认后立即创建任务：备份 → 内核自己的卸载入口 → 追加清理 → 验证单元与 failed 列表；'
        + '全程写进任务日志，不需要控制台'
      : '会打开控制台，脚本会再列一遍清单并要求输入确认字样；PCC 不做任何删除',
  }
}

/* ---------------------------------------------------------------- ② / ③ 的命令弹窗 */
/** ② 「重新分发」：网页没有分发写入口（server 侧只给只读状态），所以给准确命令。
 *  语义要钉住：**只覆盖 kctl.sh 一个文件**，不是更新内核。 */
function kctlRedistributeSpec(o: { name: string; role: 'server' | 'client'; installDir: string }): CommandSpec {
  const dest = o.installDir && !o.installDir.startsWith('（')
    ? `${o.installDir}/kctl.sh`
    : '<内核安装目录>/kctl.sh'
  return {
    title: `重新分发 kctl.sh（${o.name}）`,
    what: [
      `把发布版 vendor/kctl 里的 kctl.sh 覆盖到落点 ${dest}（四个内核各一份，原子写入）`,
      '只覆盖这一个 .sh 文件：不用重启内核的服务单元，下一次调用就生效',
    ],
    keep: [
      '内核二进制与 systemd 单元：这个动作不碰',
      '节点 / 证书 / 配置文件：不碰',
      'PCC 自身：不碰（更新 PCC 是 ③ 的事）',
    ],
    commands: [
      { cmd: 'proxyctl kctl status', why: '先看该在哪 / 在不在 / 与发布版是否一致（只读）' },
      {
        cmd: `python3 <PCC 安装根>/server/pcc/kctldist.py dist --role ${o.role}`,
        why: '重新分发（只覆盖 kctl.sh；失败只 warn，不会把安装带下来）',
      },
    ],
    warn: '注意语义：kctl.sh 是 PCC 调内核用的适配层，重新分发它 ≠ 更新内核。'
      + '安装/更新 PCC（`install.sh --mode update`）也会顺带做这一步。',
  }
}

/** ③ 「更新 PCC」：自我更新必须在那台机器上执行（进程换不掉自己的文件），
 *  所以这里只给命令 + 会动什么，并**明确写"不影响内核"**。 */
function pccUpdateSpec(o: { version: string; role: 'server' | 'client' }): CommandSpec {
  return {
    title: '更新 PCC 自身（不影响内核）',
    what: [
      '把 PCC 的 server / web / manifests 换成本仓库当前这版，然后重启 pcc 控制台服务',
      `当前版本 ${o.version ? `v${o.version}` : '未知'}；更新到哪个版本由你执行的这份仓库决定`,
    ],
    keep: [
      '所有内核：二进制、systemd 单元、监听端口、yaml 配置都不动 —— 这就是"不影响内核"',
      'kctl.sh：会被顺带更新到发布版（它落后了可以在 ②「内核工具」里单独看）',
      '数据：pcc.db、日志、备份都在数据目录里，更新覆盖不到',
    ],
    commands: [
      { cmd: `bash install.sh --mode update --role ${o.role}`, why: '在 PCC 安装根执行（解包当前仓库并重装 web 产物）' },
      { cmd: 'curl -fsS http://127.0.0.1:<PCC 端口>/api/health', why: '更新后自查：返回 200/json 就说明控制台起来了' },
    ],
    warn: '这是唯一一条网页里点不了的动作：PCC 不能替换自己正在运行的文件。'
      + '所以给命令，不装假按钮、也不假装已经在跑。',
  }
}

/* ---------------------------------------------------------------- 顶部常用操作条 */
/** 操作条里的一格。`reason` 非空 = 置灰并把它写进 tooltip（**必须**有原因，
 *  不许出现"点了没反应"的按钮）。 */
interface QuickAction {
  id: 'start' | 'stop' | 'restart' | 'update' | 'menu'
  label: string
  icon: LucideIcon
  action: ActionDef | null
  reason: string
  /** 非空 = 点之前先弹二次确认（危险动作） */
  danger: DangerKind | null
  primary?: boolean
}

/** 五个日常动词的可用性判定（纯函数，测试直接断言）。
 *
 *  用户原话："上面有很多按钮，有些重复，需要优化。比如更新内核这个按钮我好像没找到。"
 *  所以这一条**固定**是：启动 · 停止 · 重启 · 更新内核 · 原生菜单 ——
 *  「更新内核」在这里有名字、有位置，不再需要用户去别处翻。 */
function quickActionsFor(o: {
  role: 'server' | 'client'; installed: boolean; readonly: boolean
  actions: ActionDef[]; hasMenu: boolean
}): QuickAction[] {
  const find = (base: string) => o.actions.find((a) => a.id === roleActionId(base, o.role)) ?? null
  const start = find('service.start')
  const stop = find('service.stop')
  const restart = find('service.restart')
  const update = o.actions.find((a) => a.id === 'core.update_kernel') ?? null
  const why = (a: ActionDef | null, what: string): string => {
    if (o.readonly) return 'PCC 里为只读：请通过 SSH 用内核自己的菜单管理'
    if (!o.installed) return `还没安装：先在上面 ①「内核本体」里点「安装」，装好才有${what}`
    if (!a) return `内核清单没有登记「${what}」入口（清单未登记就不能假装能执行）`
    return ''
  }
  return [
    { id: 'start', label: '启动', icon: Power, action: start, reason: why(start, '启动服务'),
      danger: null, primary: true },
    { id: 'stop', label: '停止', icon: Square, action: stop, reason: why(stop, '停止服务'),
      danger: 'stop' },
    { id: 'restart', label: '重启', icon: RotateCw, action: restart, reason: why(restart, '重启服务'),
      danger: null },
    { id: 'update', label: '更新内核', icon: ArrowUpCircle, action: update,
      reason: o.readonly ? 'PCC 里为只读：请通过 SSH 用内核自己的菜单管理'
        : !update
          ? (o.role === 'client'
            ? '客户端角色没有独立的「更新内核」入口：客户端内核随服务端一起更新'
            : '内核清单没有登记「更新内核」入口（core.update_kernel 缺失）')
          : '',
      danger: 'update' },
    { id: 'menu', label: '原生菜单', icon: TerminalSquare, action: null,
      reason: o.hasMenu ? '' : '没有可用的原生菜单入口', danger: null },
  ]
}

/** 顶部**固定**（吸顶）的常用操作条：状态徽标 + 五个日常动词。
 *  「简单操作放上面」的落点：任何 Tab 下它都在，不必回概览找按钮。 */
function QuickActionBar({ role, installed, status, actions, readonly, menuHref,
                          busy, onRun, onAskDanger }:
  { role: 'server' | 'client'; installed: boolean; status: string
    actions: ActionDef[]; readonly: boolean; menuHref: string
    /** 正在直连执行的动词（null = 空闲）：按钮内联转圈，**不开控制台** */
    busy: ServiceOp | null
    onRun: (a: ActionDef) => void
    onAskDanger: (kind: DangerKind, a: ActionDef) => void }) {
  const items = quickActionsFor({ role, installed, readonly, actions, hasMenu: !!menuHref })
  const running = ['active', 'running', 'enabled'].includes((status || '').toLowerCase())
  return (
    <div className="sticky top-12 z-10 -mx-1 rounded-xl border border-line bg-surface/95 px-2.5 py-2
      shadow-sm backdrop-blur">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="flex items-center gap-1 pl-1 text-[10.5px] font-medium uppercase tracking-wide text-faint">
          常用操作
          <Help name="常用操作" what="启动 / 停止 / 重启在本页直接执行，做完回读真实状态并给提示。停止、更新内核会先弹影响预览，确认后才动。"
            when="置灰的按钮表示当前做不到，鼠标停上去能看到原因与修法。" />
        </span>
        <StatusPill state={installed ? status : 'n/a'} />
        <span className="text-[11px] text-muted">{installed ? (running ? '运行中' : '已停止') : '未安装'}</span>
        <span className="mx-1 h-4 w-px bg-line" />
        {items.map((it) => {
          // 简单操作（启动/停止/重启）走直连：按钮内联转圈 + toast，
          // 不再跳 `/console`（用户原话：这种操作"去控制台是多此一举"）。
          const op = serviceOpOf(it.action?.id ?? null)
          const busyHere = !!op && busy === op
          const otherBusy = !!op && busy !== null && !busyHere
          const disabled = !!it.reason || otherBusy
          const onClick = () => {
            if (it.id === 'menu') return
            if (!it.action) return
            if (it.danger) { onAskDanger(it.danger, it.action); return }
            onRun(it.action)
          }
          const cls = it.id === 'menu'
            ? 'btn-ghost btn-sm'
            : disabled ? 'btn-outline btn-sm opacity-50'
              : it.primary ? 'btn-primary btn-sm'
                : it.danger ? 'btn-danger-outline btn-sm'
                  : 'btn-outline btn-sm'
          const title = it.reason
            || (it.id === 'menu'
              ? `进入本机 ${role === 'client' ? '客户端' : '服务端'}的原生菜单（PCC 已按角色部署，不用在控制台里再选）`
              : it.id === 'update'
                ? '调用内核自己的更新入口；当前版本 → 最新版本由内核脚本决定（PCC 不指定版本号）'
                : it.danger ? `执行前会先展示影响预览并二次确认` : it.action?.title || '')
          const label = busyHere
            ? <span><Spinner className="mr-1 inline h-3 w-3 align-[-2px]" />{SERVICE_OP_BUSY[op as ServiceOp]}</span>
            : <span><it.icon size={14} className="inline" /> {it.label}</span>
          return it.id === 'menu' && !disabled ? (
            <Link key={it.id} to={menuHref} className={cls} title={title}>{label}</Link>
          ) : (
            <span key={it.id} title={title} className="inline-flex">
              <button className={cls} disabled={disabled} onClick={onClick}>{label}</button>
            </span>
          )
        })}

      </div>
    </div>
  )
}

/** 危险动作的二次确认：**一个**弹窗实现，停止 / 更新内核 / 卸载共用。
 *  「影响预览」既有清单（`ImpactPreview`）就摆在里面，不靠一句话吓人。 */
function DangerModal({ spec, onClose, onConfirm }:
  { spec: DangerSpec | null; onClose: () => void; onConfirm: (a: ActionDef) => void }) {
  if (!spec) return null
  return (
    <Modal open onClose={onClose} width="lg"
      title={<span className="flex items-center gap-2">
        {spec.danger
          ? <Trash2 size={14} className="text-danger" />
          : <AlertTriangle size={14} className="text-warn" />}
        {spec.title}
      </span>}
      footer={<>
        <button className="btn-outline" onClick={onClose}>取消</button>
        <button className={spec.danger ? 'btn-danger' : 'btn-primary'}
          onClick={() => { onConfirm(spec.action); onClose() }}>
          {spec.danger
            ? ((spec.action as ActionDef & { exec_kind?: string }).exec_kind === 'builtin'
                ? '确认卸载（先自动备份）' : '去原生菜单卸载')
            : '确认执行'}
        </button>
      </>}>
      <div className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="rounded-lg border border-warn/30 bg-warn-soft/60 p-3">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11.5px] font-medium text-warn">
              <AlertTriangle size={12} /> 会做什么
            </div>
            <ul className="space-y-1">
              {spec.what.filter(Boolean).map((t, i) => (
                <li key={i} className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-muted">
                  <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-current opacity-60" />
                  <span className="min-w-0 break-words">{t}</span>
                </li>
              ))}
            </ul>
          </div>
          <div className="rounded-lg border border-line bg-elevated/60 p-3">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11.5px] font-medium text-muted">
              <ShieldCheck size={12} /> 不会动什么
            </div>
            <ul className="space-y-1">
              {spec.keep.map((t, i) => (
                <li key={i} className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-muted">
                  <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-current opacity-40" />
                  <span className="min-w-0 break-words">{t}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
        <ImpactPreview action={spec.action} />
        {spec.action.description && (
          <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2.5 text-[11.5px] leading-relaxed text-muted">
            {spec.action.description}
          </div>
        )}
        {spec.how && (
          <div className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-faint">
            <TerminalSquare size={12} className="mt-0.5 shrink-0" />{spec.how}
          </div>
        )}
      </div>
    </Modal>
  )
}

/** 「这条命令要在机器上执行」：PCC 没有对应写入口时**不装假按钮**，
 *  给出会动什么 / 不会动什么 + 可直接复制的准确命令。
 *  ② 的「重新分发」与 ③ 的「更新 PCC」共用这一个弹窗。 */
function CommandModal({ spec, onClose }:
  { spec: CommandSpec | null; onClose: () => void }) {
  if (!spec) return null
  return (
    <Modal open onClose={onClose} width="lg"
      title={<span className="flex items-center gap-2">
        <TerminalSquare size={14} className="text-accent" />{spec.title}
      </span>}
      footer={<button className="btn-outline" onClick={onClose}>关闭</button>}>
      <div className="space-y-3">
        <div data-keep className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">网页里不执行写操作（PCC 不能在运行中替换自己的文件并重启）。请在那台机器上（SSH / 控制台）原样执行下面的命令。
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="rounded-lg border border-warn/30 bg-warn-soft/60 p-3">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11.5px] font-medium text-warn">
              <AlertTriangle size={12} /> 会做什么
            </div>
            <ul className="space-y-1">
              {spec.what.map((t, i) => (
                <li key={i} className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-muted">
                  <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-current opacity-60" />
                  <span className="min-w-0 break-words">{t}</span>
                </li>
              ))}
            </ul>
          </div>
          <div className="rounded-lg border border-line bg-elevated/60 p-3">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11.5px] font-medium text-muted">
              <ShieldCheck size={12} /> 不会动什么
            </div>
            <ul className="space-y-1">
              {spec.keep.map((t, i) => (
                <li key={i} className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-muted">
                  <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-current opacity-40" />
                  <span className="min-w-0 break-words">{t}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
        <div className="space-y-2">
          {spec.commands.map((c, i) => (
            <div key={i} className="rounded-lg border border-line">
              <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-1.5">
                <span className="text-[11px] text-muted">{c.why}</span>
                <CopyButton text={c.cmd} label="复制命令" />
              </div>
              <code className="block overflow-x-auto px-3 py-2 font-mono text-[11.5px] text-ink">{c.cmd}</code>
            </div>
          ))}
        </div>
        {spec.warn && (
          <div className="text-[11px] leading-relaxed text-faint">{spec.warn}</div>
        )}
      </div>
    </Modal>
  )
}

export default function KernelWorkspace() {
  const { projectId = '' } = useParams()
  const navigate = useNavigate()
  const { role, projects, hosts } = useStore()
  const { push } = useToast()

  const [tab, setTab] = useState<TabId>('overview')
  /** 失败 toast 的「查看日志」落在 `/cores/<id>?tab=logs`：深链直接切到日志 Tab。 */
  const [searchParams] = useSearchParams()
  /** 正在直连执行的启停动词（null = 空闲）。**不走任务抽屉、不开控制台**。 */
  const [svcBusy, setSvcBusy] = useState<ServiceOp | null>(null)
  const [project, setProject] = useState<ProjectDef | null>(null)
  const [core, setCore] = useState<CoreState | null>(null)
  const [nodes, setNodes] = useState<NodeRow[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [runner, setRunner] = useState<ActionDef | null>(null)
  const [panel, setPanel] = useState<PanelInfo | null>(null)
  const [taskId, setTaskId] = useState<string | null>(null)
  /** 交互式（PTY）动作的 id 集合：这些动作不能进任务队列，只能开控制台。
   *  清单的 to_public() 不暴露 exec，所以用既有的 /api/pty/actions 取这份名单。 */
  const [ptyIds, setPtyIds] = useState<Set<string>>(new Set())
  /** ② 内核工具(kctl) 的只读状态：`GET /api/kernels/cli` 里本内核那一条。
   *  缺接口 / 失败一律 null（界面写"读不到"，不编）。 */
  const [kctl, setKctl] = useState<KctlInfo | null>(null)
  const [kctlLoading, setKctlLoading] = useState(false)
  /** ③ PCC 自身的版本（`GET /api/system` → server.version） */
  const [pcc, setPcc] = useState<PccVersion | null>(null)
  /** 危险动作的一次性确认（停止 / 更新内核 / 卸载共用同一个弹窗） */
  const [danger, setDanger] = useState<DangerSpec | null>(null)
  /** 「更新内核」弹窗（备份 → 校验 → 预检 → 重启 → 验证 → 失败自动回退）。
   *  只有 HY2 走这条路：它的 kctl 声明了 server.upgrade；其它内核点了仍是原来的控制台/菜单。 */
  const [upgradeOpen, setUpgradeOpen] = useState(false)
  /** "这条命令要在机器上执行"的说明弹窗（重新分发 kctl / 更新 PCC） */
  const [cmdSpec, setCmdSpec] = useState<CommandSpec | null>(null)
  /** 单节点分享弹窗：节点表行 / 分享 Tab / 创建回执共用同一个组件 */
  const [shareTarget, setShareTarget] = useState<{ project: string; node?: string; label?: string } | null>(null)

  /* ---------------- 「添加节点」= 富表单（预设优先 + 内核默认值） ----------------
   *
   *  用户原话（R4）：「我们这个创建节点的方式…不能总是指向终端…我希望它可以像
   *  表单一样填写…我们这个也有表单，但那个表单太简单了…这个表单最好也有默认值，
   *  因为默认值是一个帮小白的操作。还有节点名字，这些可以自定义的。」
   *
   *  事实：内核自报的字段表很丰富（xray vless 23 项 / sing-box 19 项），富表单
   *  （`NodeSchemaForm`）也早就存在（「一键部署」页的自定义区在用）；**坏的是接线** ——
   *  「添加节点」接的是只有 `proto/port/domain` 三个参数的 `node.create.machine`
   *  参数弹窗，于是用户看到的是"什么都没有"的那一个。
   *
   *  所以默认入口换成这个弹窗里的富表单：
   *    * 协议清单与默认协议取自**内核清单**（`node.create.machine` 的 `proto` 参数由
   *      kctl capabilities 生成），PCC 不编协议；读过字段表后再并上内核自报的
   *      `protocols`；
   *    * 字段 / 枚举 / 默认值 / `show_if` / `advanced` 折叠全部由 `NodeSchemaForm`
   *      按 `GET /api/node-schema` 的原样画出；
   *    * 提交走 `/api/nodes/create`（同一份后端校验与 `used_defaults` 回执）；
   *    * 原来那条 `node.create.machine` 降级成弹窗顶部**一行**「只填端口」；
   *    * 终端（pty 的 `node.create`）只作为「高级 / 逃生门」，不再默认跳过去。
   */
  const [nodeFormOpen, setNodeFormOpen] = useState(false)
  /** 富表单的协议 id（换它就整表重读内核字段表） */
  const [nodeProto, setNodeProto] = useState('')
  const [nodeSchema, setNodeSchema] = useState<NodeSchemaDoc | null>(null)
  const [nodeSchemaBusy, setNodeSchemaBusy] = useState(false)
  const [nodeSchemaError, setNodeSchemaError] = useState('')
  /** 「只填端口」那条**原来的**机器动作（`node.create.machine`）；null = 清单没登记。 */
  const [nodeQuick, setNodeQuick] = useState<ActionDef | null>(null)

  const currentRole: 'server' | 'client' = role === 'client' ? 'client' : 'server'
  /** 入口文案用角色名，而不是"服务端 / 客户端"二选一 —— 这台机器是什么角色，
   *  点进去就是那个菜单（用户反馈：不该再问选哪个）。 */
  const roleLabel = currentRole === 'server' ? '服务端' : '客户端'
  const readonly = READONLY.has(projectId)
  /** provider / 策略组结构只对 mihomo 客户端有意义（服务端是 listeners 那套） */
  const showStructure = projectId === 'mihomo' && currentRole === 'client'
  /** HY2 的节点 / 中继 / 分流只读聚合：两种角色都给（client 侧的中继就是本机那个） */
  const isHy2 = projectId === 'hysteria2'
  /** ★ 用户原话："客户端角色的 HY2 工作区和其他三个内核格格不入，多了一些东西"。
   *  对齐口径：**客户端**角色的 Tab 与 mihomo / sing-box / xray 完全同一套
   *  （概览 / 节点 / 协议 / 分享 / 日志 / 高级）。HY2 的那两个专属 Tab
   *  （中继与分流、出站与分流）是**服务端**的日常，客户端把它们连同说明块/体检
   *  一起收进「高级」—— 能力一个不少，只是不再挤在日常 Tab 条上。 */
  const showHy2ExtraTabs = isHy2 && currentRole === 'server'
  const tabs = useMemo(() => {
    const extra: { id: TabId; label: string; icon: LucideIcon }[] = []
    if (showHy2ExtraTabs) extra.push(HY2_TAB, HY2_SHUNT_TAB)
    if (showStructure) extra.push(STRUCTURE_TAB)
    const base = extra.length
      ? [...TABS.slice(0, TABS.findIndex((t) => t.id === 'nodes') + 1), ...extra,
        ...TABS.slice(TABS.findIndex((t) => t.id === 'nodes') + 1)]
      : TABS
    // 「高级」永远最后一个：日常项在前，精细化操作要主动点进去
    return [...base, ADVANCED_TAB]
  }, [showStructure, showHy2ExtraTabs])
  /** 切到别的心核时，只属于上一个内核的 Tab 不存在，回落到概览而不是空白 */
  const activeTab: TabId =
    ((tab === 'structure' && !showStructure)
      || ((tab === 'hy2nodes' || tab === 'hy2shunt') && !showHy2ExtraTabs)) ? 'overview' : tab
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

  /** 只重读节点表（不动 loading 状态）。
   *
   *  任务落地后调用：整页 `load()` 会把界面闪成"加载中"，还会把正在看的任务抽屉
   *  卸掉；而用户此刻只关心「节点 N」有没有变（用户视角走查 P1-3）。 */
  const reloadNodes = useCallback(async () => {
    try {
      const ns = await api.get<{ nodes: NodeRow[] }>(
        `/api/nodes?host_id=${hostId}&project_id=${projectId}&role=${currentRole}`)
      setNodes(ns.nodes ?? [])
    } catch { /* 读不到就保持旧列表，下一次整页刷新会补上 */ }
  }, [hostId, projectId, currentRole])

  /** 深链 `?tab=logs`（失败 toast / 外部链接）——只认真的存在的 Tab，不认就留在概览。 */
  useEffect(() => {
    const wanted = (searchParams.get('tab') || '').trim()
    if (!wanted || wanted === 'overview') return
    if (tabs.some((t) => t.id === wanted) || wanted === ADVANCED_TAB.id) {
      setTab(wanted as TabId)
    }
  }, [searchParams, tabs])

  /** ② kctl 的只读状态。`refresh=true` 走 `GET /api/kernels/cli?refresh=1`
   *  （后端清能力缓存重探 —— 就是"检查"按钮，不新增任何写接口）。 */
  const loadKctl = useCallback(async (refresh = false) => {
    setKctlLoading(true)
    try {
      const r = await api.get<{ kernels: Record<string, KctlInfo> }>(
        `/api/kernels/cli${refresh ? '?refresh=1' : ''}`)
      setKctl((r.kernels ?? {})[projectId] ?? null)
    } catch {
      setKctl(null)          // 老后端没有这个接口：写"读不到"，不猜
    } finally {
      setKctlLoading(false)
    }
  }, [projectId])

  useEffect(() => { void loadKctl() }, [loadKctl])

  /** 内核装/卸、节点增删后（后端 `post_action` 已自动清点）→ 重拉本页快照。
   *  审计 ❌-6 (b) / P1：以前只有"发起动作的那一方"会 onChanged，而任务几秒后
   *  才真正落地，页面读到的还是旧快照（卸载成功仍显示 installed=true）。 */
  useEffect(() => onCoresChanged(() => {
    void load()
    void loadKctl()
  }), [load, loadKctl])

  /** ③ PCC 自身的版本。失败就显示"未知"，绝不影响内核那两块。 */
  useEffect(() => {
    api.get<{ server: { version: PccVersion } }>('/api/system')
      .then((r) => setPcc(r.server?.version ?? null))
      .catch(() => setPcc(null))
  }, [])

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

  /** 本内核的交互式动作 id（去掉 `projectId/` 前缀）——动作行据此判断
   *  "点这一下是在网页里做完，还是要进内核自己的菜单"。 */
  const ptySet = useMemo(
    () => new Set([...ptyIds].filter((k) => k.startsWith(`${projectId}/`))
      .map((k) => k.slice(projectId.length + 1))),
    [ptyIds, projectId])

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

  /** 单内核生命周期：安装 / 重装 / **更新内核** / 卸载（只取本角色的那一条）。
   *
   *  `update` 是 `core.update_kernel`（服务端角色才有）；它是①「这个内核」与顶部
   *  操作条共用的**唯一**更新入口 —— 两处都调 `askDanger` + `runAction`，
   *  不再各写一份按钮逻辑。 */
  const lifecycle = useMemo<LifecycleActions>(() => {
    const find = (id: string) => actions.find((a) => a.id === id) ?? null
    return {
      install: find(`core.install.${currentRole}`),
      installBatch: find(`core.install.${currentRole}.batch`),
      update: find('core.update_kernel'),
      uninstall: find(`core.uninstall.${currentRole}`),
      // 同义动作：id 仍是 core.update_project（清单里标题已改为「同步内核源码」）
      sync: find('core.update_project'),
    }
  }, [actions, currentRole])

  /** 优先选「带参数的结构化动作」做 Web 表单；纯 PTY 只作兜底 */
  const structuredOf = useCallback((list: ActionDef[]) => {
    const withParams = list.filter((a) => a.params && Object.keys(a.params).length > 0)
    return withParams.length ? withParams : list
  }, [])

  /** 交互式动作 → 控制台（那里有真 TTY，服务端还会强制 confirm=<action_id>）；
   *  非交互动作 → 既有的任务弹窗。两条路各自保留确认机制，互不绕过。
   *
   *  两个"不能再错"的地方（都是用户实际踩过的）：
   *   1. **跳控制台必须带 `intent=menu`**：不带的话 NodeConsole 会退回"先选主机 / 项目 /
   *      角色 / 菜单"的普通模式，用户点一下就以为又回到了原点。URL 一律由
   *      `consoleUrl()` 拼（`lib/consoleNav.ts`），不在页面里手写字符串。
   *   2. **HY2 的建节点不在这里**：走 Web 表单（切 `hy2nodes` Tab）。放在 `runAction`
   *      入口处判断，是为了让**任何**渲染 pty 动作的地方（协议 Tab / 原生功能 Tab /
   *      概览 Tab）都自动受这条规则约束，不必逐个改。
   */
  /** 简单操作（启动 / 停止 / 重启）的**唯一**执行入口：直连 + 内联 spinner + toast。
   *
   *  用户原话："我点击启动，感觉它直接调用了控制台，这种简单操作就尽量给个提示就好，
   *  不要去控制台。可以有个启动动画，但去控制台是多此一举。"
   *
   *  所以这里**不**派发任务（任务抽屉就是用户眼里的控制台）、**不**跳 `/console`：
   *    * 点下去按钮自己转圈（`svcBusy`），全部服务动词在此期间置灰防连点；
   *    * 成功 → toast 说清单元与真实状态（`unit active`）；
   *    * 失败 → toast 带内核/systemd 原文首行 + 「查看日志」→ 工作区日志 Tab；
   *    * 无论成败都 `load()` 重读一次 cores（后端也已把快照刷成动作后的真状态）。
   *  路由判定在后端 `serviceops.decide_route()`（HY2 走 `kctl server node`，其余走
   *  `kctl service`，kctl 不可用时由 PCC 执行器直调 systemctl）。
   */
  const runService = useCallback(async (action: ActionDef) => {
    const op = serviceOpOf(action.id)
    if (!op) return
    const kernelLabel = project?.name ?? KERNEL_LABEL[projectId] ?? projectId
    setSvcBusy(op)
    try {
      const res = await api.post<ServiceOpResult>(
        `/api/kernels/${encodeURIComponent(projectId)}/service`, { op, role: currentRole })
      const t = serviceToast(op, kernelLabel, res, undefined, projectId)
      push(t.kind, t.msg)
    } catch (e) {
      const detail = (e as { detail?: unknown }).detail
      const res = (detail && typeof detail === 'object' ? detail : null) as ServiceOpResult | null
      const t = serviceToast(op, kernelLabel, res, e, projectId)
      // 失败**不**把用户丢进控制台：给一句原文 + 一个「查看日志」的落点
      // （`?tab=logs` 深链 → 工作区日志 Tab，见上面的 searchParams effect）
      push(t.kind, t.msg, t.logLabel ? { label: t.logLabel, to: t.logUrl } : undefined)
    } finally {
      setSvcBusy(null)
      void load()
    }
  }, [project, projectId, currentRole, push, load])

  /** 所有动作的**分派点**：服务动词直连，交互式动作进控制台，其余进任务抽屉。
   *
   *  服务动词放在 pty 判定**之前**（顺序很重要）：即使某天清单把
   *  `service.start` 标成 pty，也不会因此把"启动一下"退回控制台。
   */
  const runAction = (a: ActionDef) => {
    if (readonly) { push('err', 'PCC 里为只读：请通过 SSH 用内核自己的菜单管理'); return }
    // HY2 更新内核：从「原生功能」Tab 的动作列表直接点也是同一件事（同 askDanger 的分流）
    if (projectId === 'hysteria2' && a.id === 'core.update_kernel') { setUpgradeOpen(true); return }
    if (nodeCreateGoesToForm(projectId, a.id)) { setTab(HY2_NODE_FORM_TAB as TabId); return }
    if (isServiceOp(a.id)) { void runService(a); return }
    if (ptyIds.has(`${projectId}/${a.id}`)) {
      navigate(consoleUrl(actionTarget(hostId, projectId, currentRole, a.id)))
      return
    }
    setRunner(a)
  }

  /** 读内核自报的字段表（`GET /api/node-schema`：只读、不写任何状态）。
   *
   *  `refresh=1` 只在用户点「重读字段表」时带 —— 内核升级/新装 kctl 后能立刻看到
   *  新字段，平时走后端 60s 缓存，不为每次开弹窗都跑一遍 kctl。 */
  const loadNodeSchema = useCallback(async (proto: string, refresh = false) => {
    const p = (proto || '').trim()
    setNodeSchema(null)
    setNodeSchemaError('')
    if (!p) {
      setNodeSchemaError(
        '还没选协议：字段表是按协议问内核要的（例如 vless）。协议清单来自内核清单，'
        + 'PCC 不替它编；清单里一个都没有时，只能用下面那一行「只填端口」。')
      return
    }
    setNodeSchemaBusy(true)
    try {
      const doc = await api.get<NodeSchemaDoc>(
        `/api/node-schema?project=${encodeURIComponent(projectId)}`
        + `&proto=${encodeURIComponent(p)}${refresh ? '&refresh=1' : ''}`)
      setNodeSchema(doc)
    } catch (e) {
      setNodeSchema(null)
      setNodeSchemaError(e instanceof Error ? e.message : String(e))
    } finally {
      setNodeSchemaBusy(false)
    }
  }, [projectId])

  /** 弹窗开着 / 换协议 → 重读字段表（`NodeSchemaForm` 拿到 schema 就会整表重铺）。 */
  useEffect(() => {
    if (!nodeFormOpen || !nodeProto) return
    void loadNodeSchema(nodeProto)
  }, [nodeFormOpen, nodeProto, loadNodeSchema])

  /** 协议下拉的选项：**项目清单 + 当前 schema + 动作枚举**合并（去重、分组）。
   *
   *  项目清单是「这个内核支持哪些协议」的真源；动作枚举和 schema 只补缺/补别名。
   *  以前只取动作枚举+schema，结果 Xray 少 reality/socks5、Sing-box 少 5 个协议 ——
   *  用户以为内核不能建。默认协议仍取清单里的 default（保持首档不变）。 */
  const nodeActionProtoValues = useMemo(
    () => (nodeQuick?.params?.proto?.values ?? []).map((v) => String(v)),
    [nodeQuick])
  /** 只探测项目清单里有、动作枚举/字段表还没证明可用的协议：
   *  内核 schema 没提供时仍列出来，并在下拉里标成不可选（disabled），
   *  而不是消失，也不是假装能建。同义写法先归一（socks5→socks），
   *  所以不会再把内核已经支持的 socks 误标成另一个不可用协议。 */
  const nodeProbeProtos = useMemo(
    () => protocolsToProbe(
      project?.roles?.[currentRole]?.protocols ?? [],
      [...nodeActionProtoValues, ...nodeProtocolsOf(nodeSchema)]),
    [project, currentRole, nodeActionProtoValues, nodeSchema])
  const nodeProtoSupport = useProtocolSupport(projectId, nodeProbeProtos, nodeFormOpen)
  const nodeProtoChoices = useMemo(() => buildProtocolChoices({
    projectProtocols: project?.roles?.[currentRole]?.protocols ?? [],
    actionValues: nodeActionProtoValues,
    schemaProtocols: nodeProtocolsOf(nodeSchema),
    explicit: nodeProto,
    support: nodeProtoSupport,
  }), [project, currentRole, nodeActionProtoValues, nodeSchema, nodeProto, nodeProtoSupport])
  const nodeProtoGroups = useMemo(
    () => groupProtocolChoices(nodeProtoChoices), [nodeProtoChoices])

  /** 内核 schema 明确不可用的协议不能停在当前值上：改选第一个可用协议并说明。
   *  （例如从协议页点了 Xray 的 reality —— 项目清单列了它，但内核没有字段表。） */
  useEffect(() => {
    if (!nodeFormOpen || !nodeProto) return
    const current = nodeProtoChoices.find((c) => c.value === nodeProto)
    if (current && current.supported !== false) return
    const next = pickDefaultProtocol(nodeProtoChoices, nodeProto)
    if (!next || next === nodeProto) return
    if (current?.supported === false) {
      push('warn', `${protocolDisplay(nodeProto)} 内核 schema 未提供，已改选 ${protocolDisplay(next)}`)
    }
    setNodeProto(next)
  }, [nodeFormOpen, nodeProto, nodeProtoChoices, push])

  /** 这个协议的字段表里有没有"节点名"字段（xray/sing-box 是 `tag`）。
   *  没有时名字由内核自动生成 —— 表单不替用户编一个（那会变成 PCC 的默认值）。 */
  const nodeNameField = useMemo<NodeSchemaField | null>(() => {
    const list = nodeFieldsOf(nodeSchema)
    return list.find((f) => f.name === 'tag')
      ?? list.find((f) => f.name === 'name')
      ?? null
  }, [nodeSchema])

  /** 清单里 pty 的创建入口（`node.create` 交互菜单）：只作为「高级 / 逃生门」。 */
  const nodePtyCreate = useMemo(
    () => nodeActions.find((a) => /create|add/.test(a.id) && ptySet.has(a.id)) ?? null,
    [nodeActions, ptySet])

  /** 「只填端口」快捷入口：走**原来那条** `node.create.machine`（proto/port/domain）。
   *
   *  不关富表单 —— 参数框会盖在它上面，取消后填过的内容还在。 */
  const quickNodeCreate = useCallback(() => {
    if (!nodeQuick) {
      push('err', `${project?.name ?? KERNEL_LABEL[projectId] ?? projectId} 的清单里没有非交互创建入口，只能用下面的富表单`)
      return
    }
    runAction(nodeQuick)
  }, [nodeQuick, runAction, push])

  /** 逃生门：确实要用内核自己的交互菜单时，才进控制台（不再是默认路径）。 */
  const goNodeConsole = useCallback(() => {
    if (!nodePtyCreate) {
      push('err', `${project?.name ?? KERNEL_LABEL[projectId] ?? projectId} 的清单里没有交互式建节点菜单`)
      return
    }
    setNodeFormOpen(false)
    navigate(consoleUrl(actionTarget(hostId, projectId, currentRole, nodePtyCreate.id)))
  }, [nodePtyCreate, hostId, projectId, currentRole, navigate, push])

  /** 「添加 / 创建节点」的**唯一**入口：`NodesTab` 与 `ProtocolsTab` 共用这一份。
   *
   *  为什么抽出来：HY2 的建节点有 Web 表单（走 kctl，带默认值与校验），点「添加节点」
   *  或协议行的「创建」都该切到 `hy2nodes` Tab；两处各写一份必然漂移 —— 上一轮只修了
   *  `NodesTab`，用户在「协议」Tab 点「创建」还是掉进控制台，就是这个原因。
   *
   *  **默认进富表单**（R4-A）：不再把 `node.create.machine` 那个 3 参数框当默认入口。
   *  协议清单与默认协议都来自内核清单；`node.create.machine` 降级成弹窗里的一行
   *  「只填端口」，pty 的 `node.create` 降级成「进终端（高级）」。
   */
  const openNodeCreate = useCallback((a?: ActionDef | null, explicitProto?: string | null) => {
    if (readonly) { push('err', 'PCC 里为只读：请通过 SSH 用内核自己的菜单管理'); return }
    if (nodeCreateGoesToForm(projectId, a?.id ?? null)) {
      setTab(HY2_NODE_FORM_TAB as TabId)
      return
    }
    // 「添加节点」= 建**一个**节点。以前优先挑 `*batch*`，于是 xray 用户点到的
    // 是「批量创建 Xray 节点」参数弹窗（协议枚举还是显示名，连 reality 都没有），
    // 单节点入口 `node.create.machine` 反而永远看不到（用户视角走查 P1-4）。
    // 挑选规则抽成纯函数 `pickNodeCreate`：非交互 > 单节点 > 批量 > PTY。
    const all = structuredOf(nodeActions.filter((x) => /create|add/.test(x.id)))
    const machine = pickNodeCreate(all, (z) => ptySet.has(z.id))
    // 从「协议」Tab 的某一行点「创建」时带进来的动作可能没有 `proto` 参数
    // （xray 的批量动作用的是 `protocol`）→ 回落到机器动作那份协议清单。
    const pick = a ?? machine
    const protoParam = pick?.params?.proto ?? machine?.params?.proto
    const actionValues = (protoParam?.values ?? []).map((v) => String(v))
    // 动作清单没给协议枚举时，项目清单仍是「这个内核支持什么」的真源。
    const projectValues = project?.roles?.[currentRole]?.protocols ?? []
    const requested = String(explicitProto ?? '').trim()
    const pickChoices = buildProtocolChoices({
      projectProtocols: projectValues,
      actionValues,
      explicit: requested || undefined,
      support: nodeProtoSupport,
    })
    const actionDefault = String(protoParam?.default ?? '').trim()
    const keepCurrent = pickChoices.some((c) => c.value === nodeProto && c.supported !== false)
    const first = pickDefaultProtocol(
      pickChoices,
      requested || (keepCurrent ? nodeProto : actionDefault))
    if (!pick && !pickChoices.length) {
      // 清单里既没有创建动作也没有协议：如实说，不打开一张既没协议也没动作的空表单
      push('err', '该项目没有可用的结构化节点创建动作（清单未登记）')
      return
    }
    setNodeQuick(machine ?? null)
    setNodeProto(first)
    setNodeSchema(null)
    setNodeSchemaError('')
    setNodeFormOpen(true)
  }, [readonly, projectId, project, currentRole, structuredOf, nodeActions, push, ptySet,
    nodeProto, nodeProtoSupport])

  /** ① / 顶部操作条共用的上下文（内核名、单元名、版本、安装目录）。 */
  const dangerCtx = useMemo<DangerCtx>(() => ({
    name: project?.name ?? KERNEL_LABEL[projectId] ?? projectId,
    roleLabel,
    unit: core?.service_name || '（清单未登记单元名）',
    version: core?.project_version || core?.engine_version || '',
    installDir: core?.install_dir || '（未检出安装目录）',
  }), [project, projectId, core, roleLabel])

  /** 危险动作的二次确认：**一个**入口，顶部操作条与 ① 都调它。
   *
   *  ⚠ HY2 的「更新内核」是例外：它不再是"跳控制台点菜单"，而是 PCC 的一键升级
   *  （备份→校验→预检→重启→验证→失败自动回退，走 `/api/kernels/<p>/upgrade`）。
   *  在这里分流（而不是改每个按钮），保证顶部操作条与 ① 两个入口行为一致、
   *  且**不会**先弹一个通用确认再弹一个升级预览（两次确认=用户骂的那种）。 */
  const askDanger = useCallback((kind: DangerKind, action: ActionDef) => {
    if (kind === 'update' && projectId === 'hysteria2' && action.id === 'core.update_kernel') {
      setUpgradeOpen(true)
      return
    }
    setDanger(buildDanger(kind, action, dangerCtx))
  }, [dangerCtx, projectId])

  if (loading) {
    // 首屏骨架：形状按"页头 + Tab 条 + 节点表"排，替代一行"加载中…"
    return <NodeTableSkeleton />
  }
  if (err) {
    return (
      <Card className="p-6">
        <div className="text-[13px] font-medium text-danger">无法打开内核</div>
        <div className="mt-1 text-[12px] text-muted">{err}</div>
        <Link to="/cores" className="btn-outline btn-sm mt-3"><ChevronLeft size={13} /> 返回内核列表</Link>
      </Card>
    )
  }

  const installed = Boolean(core?.installed)
  const version = core?.project_version || ''

  return (
    <PtyIdsCtx.Provider value={ptySet}>
    <div className="space-y-4 fade-in-150">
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
            {!readonly && currentRole === 'server' && nodeActions.length > 0 && (
              <button className="btn-primary btn-sm" data-create-node
                onClick={() => openNodeCreate()}>
                <Plus size={13} /> 创建节点
              </button>
            )}
            <button className="btn-outline btn-sm" onClick={() => void load()}>
              <RefreshCw size={13} /> 刷新
            </button>
            {panel?.url ? (
              <a className="btn-outline btn-sm" href={panel.url} target="_blank" rel="noreferrer"
                title="内核自带的 Web 管理界面（浏览器里打开，与 PCC 的角色无关）">
                <ExternalLink size={13} /> Web 面板
              </a>
            ) : panel ? (
              <button className="btn-outline btn-sm opacity-60" disabled
                title={panel.reason || '内核未启用原生 Web 面板'}>
                <ExternalLink size={13} /> 无 Web 面板
              </button>
            ) : null}
          </>
        }
      />

      {/* 常用操作条：吸顶在页头下面。用户反馈"上面有很多按钮，有些重复"——
          服务类动词（启动/停止/重启）与「更新内核」「原生菜单」全部收在这一条，
          页头不再重复一个"进入原生菜单"主按钮，概览里也不再有一张「常用操作」卡。 */}
      <QuickActionBar
        role={currentRole}
        installed={installed}
        status={core?.service_status ?? ''}
        actions={actions}
        readonly={readonly}
        menuHref={readonly ? '' : consoleUrl(menuTarget(hostId, projectId, currentRole))}
        busy={svcBusy}
        onRun={runAction}
        onAskDanger={askDanger}
      />

      {/* HY2 的两块专属内容（"这个内核是干什么的" 说明块 + 一键体检）：
          **服务端**留在顶部（它是日常入口）；**客户端**收进「高级」——
          用户原话是客户端的 HY2 工作区"和其他三个内核格格不入，多了一些东西"，
          对齐之后客户端顶部只留与其它内核相同的三块（安装语义 / 常用操作 / 局域网接入）。 */}
      {isHy2 && currentRole === 'server' && <Hy2IntroBar role={currentRole} />}
      {isHy2 && currentRole === 'server' && <Hy2Doctor />}

      {readonly && (
        <div data-keep className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">PCC 里为只读展示。节点、配置与协议请通过 SSH 使用内核自己的菜单管理。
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

      {/* Tab 正文：换 Tab 时重挂载一次，播 150ms 的 fade + 3px 上滑（.motion-tab）。
          只动透明度与 3px 位移，不做整页滑动。 */}
      <div key={activeTab} className="motion-tab pt-1">
        {activeTab === 'overview' && (
          <div className="space-y-3">
            {/* 三个区块：这个内核 / 内核工具(kctl) / PCC 自身。
                用户原话："我无法分别是安装的是我的那个项目的东西，还是安装这个内核。"
                所以三件事各占一格，标题与"这会动什么"都写死在卡上。 */}
            <InstallSemantics
              name={dangerCtx.name}
              projectId={projectId}
              role={currentRole}
              roleLabel={roleLabel}
              core={core}
              installed={installed}
              lifecycle={lifecycle}
              readonly={readonly}
              kctl={kctl}
              kctlLoading={kctlLoading}
              pcc={pcc}
              installedDir={dangerCtx.installDir}
              onRun={runAction}
              onAskDanger={askDanger}
              onCheckKctl={() => {
                void loadKctl(true)
                push('info', '正在重探 kctl 能力（后端清缓存后重读 kctl.sh）')
              }}
              onRedistribute={() => setCmdSpec(kctlRedistributeSpec({
                name: dangerCtx.name, role: currentRole, installDir: dangerCtx.installDir }))}
              onUpdatePcc={() => setCmdSpec(pccUpdateSpec({
                version: pcc?.version ?? '', role: currentRole }))}
            />
            {/* 卡片顺序与另外三个内核**同一套**：① 安装语义 → ② 通用概览（常用操作/服务状态）
                → ③ 本内核特有的一张卡。HY2 客户端特有卡 = 局域网接入（socks5/http 端口 +
                真的能开）。9 项功能说明是"精细说明"，按用户要求收进「高级」。 */}
            <OverviewTab project={project} core={core} nodes={nodes} readonly={readonly}
              onRun={runAction} currentRole={currentRole}
              panel={panel} />
            {isHy2 && currentRole === 'client' && (
              <Hy2ClientAccessCard
                core={core}
                onGotoLogs={() => setTab('logs')}
                onGotoSetup={() => navigate('/setup')}
              />
            )}
            {isHy2 && currentRole === 'server' && <Hy2FeaturesCard />}
          </div>
        )}
        {activeTab === 'nodes' && (
          isHy2 ? <Hy2NodesTab /> : (
            <NodesTab nodes={nodes} readonly={readonly} kernelLabel={dangerCtx.name}
              canManage={!readonly && currentRole === 'server' && nodeActions.length > 0}
              onChanged={load}
              onAdd={() => openNodeCreate()}
              onShare={(n) => setShareTarget({ project: projectId, node: n.id,
                label: n.name || n.node_key })}
              onTask={setTaskId}
              onNativeDelete={(n) => {
                // 内核没有非交互删除入口（如 sing-box 的 kctl 根本没有
                // `server node remove`）：不再假装能删，直接开原生菜单（需终端）。
                const aid = n.native_delete?.action_id || 'node.delete'
                navigate(consoleUrl({ hostId, projectId, role: currentRole, actionId: aid }))
              }} />
          )
        )}
        {activeTab === 'hy2nodes' && showHy2ExtraTabs && <Hy2NodesRelayTab />}
        {activeTab === 'hy2shunt' && showHy2ExtraTabs && <Hy2ShuntTab />}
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
        {activeTab === 'logs' && (
          <WorkspaceLogsTab projectId={projectId} role={currentRole}
            actions={logActions} readonly={readonly} onRun={runAction} />
        )}
        {activeTab === 'advanced' && (
          <div className="space-y-3">
            <AdvancedTab
              name={dangerCtx.name}
              projectId={projectId}
              role={currentRole}
              core={core}
              hostId={hostId}
              kctl={kctl}
              pcc={pcc}
              readonly={readonly}
              actions={byGroup('config')}
              onRun={runAction}
              onCheckKctl={() => { void loadKctl(true) }}
            />
            {/* 原本三个独立 Tab 的精细内容：留在同一个「高级」页里折叠，
                路由不变、能力不减，只是不再占着日常 Tab 条。 */}
            <AdvancedSection title="配置全文（选文件 / 显示敏感值 / 备份与恢复）"
              help={{ what: "内核真实落盘的原文与备份归档。PCC 只读，不改写内核配置。" }}>
              {/* 只给 config 组的动作：安装 / 更新 / 卸载 归 ① 那个区块，
                  不在「配置」里再摆一遍（同一动作同一页面只出现一次）。 */}
              <ConfigTab project={project}
                actions={byGroup('config')} readonly={readonly}
                onRun={runAction} core={core} hostId={hostId} currentRole={currentRole}
                projectId={projectId} />
            </AdvancedSection>
            <AdvancedSection title="服务详情（单元状态 / 其余服务动作 / 日志动作）"
              help={{ what: "systemd 单元状态与其余服务动作；启动 / 停止 / 重启在顶部常用操作条。" }}>
              <ServiceTab project={project} core={core} actions={serviceActions}
                logs={logActions} readonly={readonly} onRun={runAction} />
            </AdvancedSection>
            <AdvancedSection title="全部动作（日常 / 高级 / 应急：清单里登记了什么就能执行什么）"
              help={{ what: "清单里登记的全部动作，按「日常 → 高级 → 应急」分三组。日常点一下就在网页里做完；高级会改配置、要确认；应急是内核自己的交互式菜单，默认收起。界面上找不到的入口都能在这里执行。" }}>
              <NativeTab actions={actions} readonly={readonly} onRun={runAction} />
            </AdvancedSection>
            {/* ---- HY2 客户端：原本"格格不入"的那几块，全部收进这里 ----
                前置三块（高级 / 配置全文 / 服务详情 / 原生功能全集）与另外三个内核
                完全一致；HY2 独有的四块固定排在**最后**，日常 Tab 条不再被它们挤占。 */}
            {isHy2 && currentRole === 'client' && (
              <>
                <AdvancedSection title={`${kname(projectId)} 是干什么的`}
                  help={{ what: "单协议内核：只有一种协议，没有多协议可切，也没有四合一订阅。" }}>
                  <Hy2IntroBar role={currentRole} />
                </AdvancedSection>
                <AdvancedSection title="一键体检（14 项）"
                  help={{ what: "检查服务、端口、防火墙、证书、ECH、跳跃、中继、认证、磁盘与 kctl。" }}>
                  <Hy2Doctor />
                </AdvancedSection>
                <AdvancedSection title="中继与分流"
                  help={{ what: "客户端侧的 tcpForwarding / udpForwarding 产物。" }}>
                  <Hy2NodesRelayTab />
                </AdvancedSection>
                <AdvancedSection title="出站与分流"
                  help={{ what: "ACL 与 outbounds：让指定域名从指定出口出去。" }}>
                  <Hy2ShuntTab />
                </AdvancedSection>
                <AdvancedSection title="功能说明（9 项，写给非专家）"
                  help={{ what: "端口跳跃、obfs、ECH、带宽、拥塞、中转、中继、分流、伪装，每项标注内核说明书的章节号。" }}>
                  <Hy2FeaturesCard />
                </AdvancedSection>
              </>
            )}
          </div>
        )}
      </div>

      {/* 「添加节点」= 富表单（R4-A）。整个创建流程留在 Web：
          * 顶部**一行**「只填端口」→ 原来那条 `node.create.machine`（次要入口）；
          * 协议（来自内核清单）→ `GET /api/node-schema` → `NodeSchemaForm`：
            预设档按钮 + 内核默认值预填 + basic 可见 / advanced 折叠 + `show_if` 联动；
          * 提交走 `POST /api/nodes/create`（后端同一份校验、回执照实展示 `used_defaults`）；
          * 终端只在最下面当「高级 / 逃生门」。
          放在 `ActionRunner` **之前**：快捷入口复用同一个 Runner，DOM 顺序保证它盖在上面。 */}
      <Modal open={nodeFormOpen} width="xl"
        onClose={() => setNodeFormOpen(false)}
        title={<span className="flex items-center gap-2"><Plus size={14} />添加节点 · {dangerCtx.name}</span>}
        footer={<>
          <button className="btn-outline btn-sm"
            onClick={() => void loadNodeSchema(nodeProto, true)}
            disabled={nodeSchemaBusy || !nodeProto}>
            {nodeSchemaBusy ? <Spinner /> : <RefreshCw size={12} />} 重读字段表
          </button>
          <button className="btn-outline btn-sm" onClick={() => setNodeFormOpen(false)}>关闭</button>
        </>}>
        {/* ① 原来的快速建：只问 协议 / 端口 / 地址 —— 一行，不是默认路径 */}
        <div className="mb-3 flex flex-wrap items-center gap-2 rounded-lg border border-line bg-elevated/30 px-3 py-2"
          data-quick-create>
          <span className="text-[12px] font-medium text-ink">只想改端口？</span>
          <span className="text-[10.5px] leading-relaxed text-faint">
            走内核原来的非交互入口（协议 / 端口 / 对外地址三项）。
            要选传输、加密、回退、证书就用下面的表单。
          </span>
          <button className="btn-outline btn-sm ml-auto" data-quick-create-button
            onClick={quickNodeCreate} disabled={!nodeQuick}>
            只填端口
          </button>
          {!nodeQuick && (
            <div className="w-full text-[10.5px] leading-relaxed text-faint">
              清单里没登记非交互创建入口，快捷建用不了；下面的富表单照常能用。
            </div>
          )}
        </div>

        {/* ② 项目 + 协议：项目就是当前工作区（PCC 不会跨内核建节点），协议来自内核清单 */}
        <div className="mb-3 grid gap-3 sm:grid-cols-2">
          <Field label="内核（项目）" hint="就是当前工作区对应的内核；换内核请回内核列表进它自己的工作区">
            <input className="input" value={dangerCtx.name} readOnly disabled />
          </Field>
          <Field label="协议"
            hint="来自项目清单与内核上报的协议全集；换协议会重新读取字段表。">
            {nodeProtoChoices.length > 0 ? (
              <select className="input" value={nodeProto} data-node-proto
                onChange={(e) => setNodeProto(e.target.value)}>
                {nodeProtoGroups.map((g) => (
                  <optgroup key={g.group} label={g.label}>
                    {g.items.map((c) => {
                      const missing = c.supported === false
                      return (
                        <option key={c.value} value={c.value} disabled={missing}>
                          {protocolOptionLabel(c, missing ? '内核 schema 未提供，暂不可建' : undefined)}
                        </option>
                      )
                    })}
                  </optgroup>
                ))}
              </select>
            ) : (
              <input className="input" value={nodeProto} placeholder="输入协议 id（例如 vless）"
                onChange={(e) => setNodeProto(e.target.value.trim())} />
            )}
          </Field>
        </div>

        {/* ③ 内核字段表 → 富表单 */}
        {nodeSchemaBusy && (
          <div className="flex items-center gap-2 text-[11.5px] text-muted">
            <Spinner /> 正在读内核的字段表（{nodeProto}）…
          </div>
        )}

        {!nodeSchemaBusy && nodeSchemaError && (
          <div className="flex items-start gap-1.5 rounded-lg border border-line tone-danger px-3 py-2 text-[11.5px] leading-relaxed">
            <XCircle size={12} className="mt-0.5 shrink-0" />
            <span>读字段表失败：{nodeSchemaError}</span>
          </div>
        )}

        {!nodeSchemaBusy && nodeSchema && !nodeSchema.supported && (
          <div className="flex items-start gap-1.5 rounded-lg border border-line px-3 py-2 text-[11.5px] leading-relaxed text-muted">
            <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
            <span>
              {nodeSchema.kernel || projectId} 的 {protocolDisplay(nodeProto)}：
              内核 schema 未提供，暂不可建。{nodeSchema.reason || nodeSchema.code || '内核没有说明原因'}。
              可以先用上面那一行「只填端口」，或在该内核的原生菜单里创建。
            </span>
          </div>
        )}

        {!nodeSchemaBusy && nodeSchema && nodeSchema.supported && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2 text-[10.5px] leading-relaxed text-faint">
              <span>{nodeSchema.kernel || projectId} · {protocolDisplay(nodeProto)} · 字段与默认值由内核提供</span>
              <details className="text-[10.5px] text-faint">
                <summary className="cursor-pointer select-none">高级 / 详情</summary>
                <div className="mt-1 leading-relaxed">
                  内核自报 {(nodeSchema.fields ?? []).length} 个字段、{nodePresetsOf(nodeSchema).length} 个预置档；
                  字段、枚举、默认值与联动条件来自内核的 server node schema；没填的由内核补，
                  回执里会写明内核替你决定的项（used_defaults）。
                </div>
              </details>
            </div>
            {/* `autoFirstPreset`：打开就把**内核给的第 ① 档**应用上并点亮那个按钮
                （底座仍是 `initialValues` = 内核默认值，PCC 不硬编码任何默认值）。
                只有「添加节点」传它；「一键部署 → 自定义」保持原样。 */}
            <NodeSchemaForm project={projectId} proto={nodeProto} schema={nodeSchema}
              autoFirstPreset
              onCreated={() => { void reloadNodes() }} />
            {/* 内核没给节点名字段 → 名字由内核自动生成。PCC 不编一个假默认名。 */}
            {!nodeNameField && (
              <div className="flex items-start gap-1.5 rounded-lg border border-line px-3 py-2 text-[11px] leading-relaxed text-muted"
                data-node-name-auto>
                <Info size={12} className="mt-0.5 shrink-0" />
                <span>
                  {dangerCtx.name} 的字段表里没有节点名字段：名字由内核自动生成，
                  建完在回执的「节点」里显示（想先定名字，就让内核报出 `tag` 字段）。
                </span>
              </div>
            )}
          </div>
        )}

        {/* ④ 逃生门：确实要用内核自己的交互菜单时才进终端（不再是默认路径） */}
        {nodePtyCreate && (
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-line pt-2 text-[10.5px] text-faint">
            <span>高级 / 逃生门：</span>
            <button className="btn-ghost btn-sm" onClick={goNodeConsole}>
              <TerminalSquare size={12} /> 打开原生菜单（控制台）
            </button>
            <span>只有表单里填不了的东西（或内核报错要现场看）才需要它。</span>
          </div>
        )}
      </Modal>

      <NodeShareDialog
        open={!!shareTarget}
        onClose={() => setShareTarget(null)}
        project={shareTarget?.project || projectId}
        node={shareTarget?.node}
        label={shareTarget?.label}
        role={currentRole} />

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
      {/* 危险动作的二次确认（停止 / 更新内核 / 卸载）与"要在机器上执行"的命令说明
          （重新分发 kctl / 更新 PCC）：各一份实现，四个入口共用。 */}
      <DangerModal spec={danger} onClose={() => setDanger(null)} onConfirm={runAction} />

      {/* 更新内核：预览（当前/目标/会重启哪些单元/断流预估）→ 二次确认 → 进度 → 三态结果。
          只透传 kctl server upgrade；PCC 不下载二进制、不碰 systemd。 */}
      {isHy2 && (
        <KernelUpgradeModal
          open={upgradeOpen}
          projectId={projectId}
          currentVersion={core?.engine_version || core?.project_version || ''}
          onClose={() => setUpgradeOpen(false)}
          onGotoTerminal={() => {
            setUpgradeOpen(false)
            navigate(consoleUrl(actionTarget(hostId, projectId, currentRole, 'core.update_kernel')))
          }}
          onDone={() => { void load(); void loadKctl(true) }}
        />
      )}
      <CommandModal spec={cmdSpec} onClose={() => setCmdSpec(null)} />
      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)}
        onSettled={(t) => {
          // 节点改动落地：TaskDrawer 已经清点过（scan），这里把列表读新的
          if (/^node\./.test(String(t.action || ''))) void reloadNodes()
        }} />
    </div>
    </PtyIdsCtx.Provider>
  )
}

/* ------------------------------------------------------------------ 概览 */
interface LifecycleActions {
  install: ActionDef | null
  installBatch: ActionDef | null
  /** 更新内核：`core.update_kernel`（服务端角色才有）。缺失时 ① 的按钮**置灰写原因**。 */
  update: ActionDef | null
  uninstall: ActionDef | null
  /** 同步内核源码：`core.update_project`（动作 id 保持不变，是审计/权限的稳定键）。
   *
   *  2026-12-11 全新安装验收：源码缓存为空时一键安装会把四个内核全标成
   *  "需手动"，报错却让用户去点「同步原项目源码」—— 界面上根本没有这个按钮
   *  （只有「更新项目脚本」，同名不同词）。现在动作标题与这一页的按钮**统一**
   *  叫「同步内核源码」，报错也指到这里。 */
  sync: ActionDef | null
}

function OverviewTab({ project, core, nodes, readonly, onRun, currentRole, panel }:
  { project: ProjectDef | null; core: CoreState | null; nodes: NodeRow[]
    readonly: boolean; onRun: (a: ActionDef) => void
    currentRole: 'server' | 'client'; panel?: PanelInfo | null }) {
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
            subtitle="内核自带的管理 UI（PCC 不接管）" />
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
              <div data-keep className="text-[11.5px] leading-relaxed text-muted">{panel?.reason || '未检测到内核的原生 Web 面板。'}</div>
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
          <Card>
            <CardHeader title="服务与安装" icon={<Play size={13} />} dense
              subtitle="安装 / 更新 / 卸载在下面 ① 区块，日常启停请用页面顶部的「常用操作」条" />
          </Card>
        )}
      </div>
    </div>
  )
}

/* ------------------------------------------------------- 三区块：安装/更新的语义 */
/** 「这会动什么 / 不会动什么」两行。三块都挂一块，用户不用记。 */
function TouchNote({ what, keep }: { what: string; keep: string }) {
  return (
    <div className="rounded-lg border border-line bg-elevated/60 px-2.5 py-2 text-[11px] leading-relaxed">
      <div><span className="font-medium text-warn">会动：</span>
        <span className="text-muted">{what}</span></div>
      <div className="mt-1"><span className="font-medium text-ok">不会动：</span>
        <span className="text-faint">{keep}</span></div>
    </div>
  )
}

/** `vendor.state` → 中文口径。**不编**：不认识的取值原样显示。 */
function kctlStateView(state: string): { label: string; tone: 'ok' | 'warn' | 'info' | 'neutral' } {
  switch (state) {
    case 'uptodate': return { label: '与发布版一致', tone: 'ok' }
    case 'stale': return { label: '落后于发布版（需要重新分发）', tone: 'warn' }
    case 'missing': return { label: '该装但没装 kctl.sh', tone: 'warn' }
    case 'present': return { label: '有 kctl.sh，但发布版比对不可用', tone: 'info' }
    case 'not-installed': return { label: '没装（无落点）', tone: 'neutral' }
    default: return { label: state || '读不到', tone: 'neutral' }
  }
}

/** **安装/更新的三区块**（用户反馈的核心）。
 *
 *  三件完全不同的事必须分开，各有标题与"这会动什么"：
 *    ① 这个内核        内核本体（版本 / 安装 / 单元 / 安装·重装·更新·卸载）
 *    ② 内核工具(kctl)  PCC 的适配层（修订 / 与发布版是否一致 / 检查·重新分发）
 *    ③ PCC 自身        控制台（版本 / 更新 PCC），**不影响内核**
 *
 *  以前这些混在「内核与服务安装」这一类卡片里，用户原话：
 *  "我无法分别是安装的是我的那个项目的东西，还是安装这个内核。"
 */
function InstallSemantics({ name, projectId, role, roleLabel, core, installed, lifecycle,
                            readonly, kctl, kctlLoading, pcc, installedDir, onRun,
                            onAskDanger, onCheckKctl, onRedistribute, onUpdatePcc }:
  { name: string; projectId: string; role: 'server' | 'client'; roleLabel: string
    core: CoreState | null; installed: boolean; lifecycle: LifecycleActions
    readonly: boolean; kctl: KctlInfo | null; kctlLoading: boolean; pcc: PccVersion | null
    installedDir: string
    onRun: (a: ActionDef) => void
    onAskDanger: (kind: DangerKind, a: ActionDef) => void
    onCheckKctl: () => void; onRedistribute: () => void; onUpdatePcc: () => void }) {
  const { install, installBatch, update, uninstall, sync } = lifecycle
  const version = core?.project_version || core?.engine_version || ''
  const engine = core?.engine_version || ''
  const unit = core?.service_name || ''
  const ks = kctlStateView(kctl?.vendor?.state ?? '')
  /** 更新内核不可用的原因：必须写清"为什么灰"，不是禁用就算。 */
  const updateReason = lifecycle.update ? ''
    : role === 'client'
      ? '客户端角色没有独立的「更新内核」入口：客户端内核随服务端一起更新'
      : '清单没有登记 core.update_kernel，网页里无法调用（请用内核原生菜单）'
  return (
    <div className="grid gap-3 lg:grid-cols-3">
      {/* ---------------------------------------------------------- ① 这个内核 */}
      <Card>
        <CardHeader title={`① ${kname(projectId, name)}`} icon={<Boxes size={13} />} dense
          subtitle={`内核本体（${roleLabel}）`} />
        <div className="space-y-2 p-3">
          <KV k="内核版本" v={version || '未检出'} mono />
          {engine && engine !== version && <KV k="引擎版本" v={engine} mono />}
          <KV k="是否安装" v={installed
            ? <Badge tone="ok">已安装</Badge>
            : <Badge tone="warn">未检出</Badge>} />
          <KV k="单元状态" v={<span className="flex items-center justify-end gap-1.5">
            <StatusPill state={installed ? (core?.service_status ?? '') : 'n/a'} />
          </span>} />
          {unit && <KV k="服务单元" v={unit} mono />}
          <TouchNote
            what={`${installedDir} 下的内核文件与 systemd 单元 ${unit || '（未登记）'}`}
            keep="PCC 自身（③）与 kctl.sh（②）；PCC 不写 yaml" />
          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
            {install && (
              <button className={installed ? 'btn-outline btn-sm' : 'btn-primary btn-sm'}
                disabled={readonly} onClick={() => onRun(install)}
                title={install.title}>
                <Download size={12} /> {installed ? '重装' : '安装'}
              </button>
            )}
            {installBatch && installBatch.id !== install?.id && (
              <button className="btn-ghost btn-sm" disabled={readonly}
                onClick={() => onRun(installBatch)} title={installBatch.title}>
                <Play size={12} /> 非交互安装
              </button>
            )}
            {/* 「更新内核」：必须存在、文案必须明确（用户："这个按钮我好像没找到"） */}
            <span className="inline-flex" title={updateReason || update?.title || ''}>
              <button className="btn-outline btn-sm" disabled={readonly || !update}
                onClick={() => { if (update) onAskDanger('update', update) }}>
                <ArrowUpCircle size={12} /> 更新内核（当前 {version || '未知'} → 最新版本由内核脚本决定）
              </button>
            </span>
            {/* 显式入口「同步内核源码」：报错文案会让用户来这里。
                一键安装发现源码缓存缺失时后端也会**自动**做同一件事。 */}
            {sync && (
              <button className="btn-ghost btn-sm" disabled={readonly}
                onClick={() => onRun(sync)}
                title={sync.title
                  ? `${sync.title}：git 同步原项目源码到源码缓存（安装脚本从缓存取；不改已装内核）`
                  : '同步内核源码'}>
                <FolderSync size={12} /> 同步内核源码
              </button>
            )}
            {uninstall && (
              <button className="btn-danger btn-sm" disabled={readonly}
                onClick={() => onAskDanger('uninstall', uninstall)} title={uninstall.title}>
                <Trash2 size={12} /> 卸载…
              </button>
            )}
          </div>
          {sync && (
            <div className="text-[10.5px] leading-relaxed text-faint">
              一键安装发现源码缓存缺失时会自动先做「同步内核源码」；手动点它只重新
              git 同步原项目源码（安装脚本从缓存取），不动已装内核、不重启服务。
            </div>
          )}
          {updateReason && (
            <div className="text-[10.5px] leading-relaxed text-faint">
              「更新内核」置灰的原因：{updateReason}
            </div>
          )}
        </div>
      </Card>

      {/* ---------------------------------------------------- ② 内核工具(kctl) */}
      <Card>
        <CardHeader title="② 内核工具（kctl）" icon={<PackageCheck size={13} />} dense
          subtitle="PCC 调用内核的适配层，不是内核本体" />
        <div className="space-y-2 p-3">
          <KV k="发布版修订" v={kctl?.vendor?.vendor_commit || '未知'} mono />
          <KV k="落点" v={kctl?.vendor?.installed_path || kctl?.kctl || '未找到 kctl.sh'} mono />
          {kctl?.root
            ? <KV k="实际安装根" v={`${kctl.root}${kctl.root_source ? ` · 来源 ${kctl.root_source}` : ''}`} mono />
            : (kctl?.root_probed?.length
              ? <KV k="实际安装根" v={`未找到（探测过 ${kctl.root_probed.length} 个路径）`} mono />
              : null)}
          <KV k="与发布版" v={<Badge tone={ks.tone}>{ks.label}</Badge>} />
          <KV k="是否可用" v={kctl?.available
            ? <Badge tone="ok">可用</Badge>
            : <Badge tone="warn">不可用</Badge>} />
          <TouchNote
            what={`${installedDir}/kctl.sh 这一个文件（重新分发只覆盖它）`}
            keep="内核二进制、systemd 单元、节点/证书/配置，以及 PCC 自身" />
          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
            <button className="btn-outline btn-sm" onClick={onCheckKctl} disabled={kctlLoading}
              title="重新读取 kctl 状态并让后端清能力缓存重探（只读，不写文件）">
              {kctlLoading ? <Spinner /> : <RefreshCw size={12} />} 检查
            </button>
            <button className="btn-outline btn-sm" onClick={onRedistribute}
              title="重新分发要在这台机器上执行（网页不开写入口）；点开看会动什么 + 可复制的命令">
              <Download size={12} /> 重新分发…
            </button>
            <Badge tone="neutral" title="这条动作需要在机器上执行命令，网页只给命令与影响说明">
              需在机器上执行
            </Badge>
          </div>
        </div>
      </Card>

      {/* -------------------------------------------------------- ③ PCC 自身 */}
      <Card>
        <CardHeader title="③ PCC 自身" icon={<ServerCog size={13} />} dense
          subtitle="PCC 控制台（server / web / manifests）· 与上面两者完全分开" />
        <div className="space-y-2 p-3">
          <KV k="当前版本" v={pcc ? `v${pcc.version}（${pcc.codename}）` : '未知'} />
          <KV k="发布" v={pcc?.pin || pcc?.release || '—'} mono />
          <KV k="提交" v={pcc?.commit || '未知'} mono />
          <KV k="对内核的影响" v={<Badge tone="ok">无：更新 PCC 不影响内核</Badge>} />
          <TouchNote
            what="PCC 自己的 server / web / manifests，然后重启控制台服务"
            keep="所有内核的二进制、单元、端口、配置；数据目录（pcc.db / 日志 / 备份）" />
          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
            <button className="btn-outline btn-sm" onClick={onUpdatePcc}
              title="自我更新必须在那台机器上执行（PCC 不能替换自己正在运行的文件）；点开看影响与命令">
              <ArrowUpCircle size={12} /> 更新 PCC…
            </button>
            <Badge tone="neutral">需在机器上执行</Badge>
          </div>
        </div>
      </Card>
    </div>
  )
}

/* ------------------------------------------------------------------ 节点 */
function NodesTab({ nodes, readonly, kernelLabel, canManage, onChanged, onAdd, onShare, onTask,
                    onNativeDelete }:
  { nodes: NodeRow[]; readonly: boolean; kernelLabel: string; canManage: boolean
    onChanged: () => void
    onNativeDelete?: (n: NodeRow) => void
    onShare?: (n: NodeRow) => void
    onAdd: () => void; onTask: (id: string) => void }) {
  const { push } = useToast()
  const [q, setQ] = useState('')
  const [sel, setSel] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  /* 「客户端配置」弹窗：加载 / 错误 / 内容三态都来自真实接口，
     绝不在请求失败时把上一行或假数据留在弹窗里。 */
  const [clientOpen, setClientOpen] = useState(false)
  const [clientLoading, setClientLoading] = useState(false)
  const [clientError, setClientError] = useState('')
  const [clientConfig, setClientConfig] = useState<NodeClientConfigData | null>(null)
  const [clientLabel, setClientLabel] = useState('')
  const clientReq = useRef(0)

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

  /** 行内「客户端配置」：只读这一个节点的内核产物。
   *
   *  用户的原话是「在哪里建的，就在哪里直接拿到配置」，所以入口放在每一行上，
   *  不再要求用户先跳去统一订阅页。请求带序号：快速连点不同行时，只认最后一次，
   *  避免把上一行的配置显示在新标题下。
   */
  const openClientConfig = async (n: NodeRow) => {
    const seq = clientReq.current + 1
    clientReq.current = seq
    setClientOpen(true)
    setClientLoading(true)
    setClientError('')
    setClientConfig(null)
    setClientLabel(n.name || n.node_key)
    try {
      const cfg = await api.get<NodeClientConfigData>(
        `/api/nodes/${encodeURIComponent(n.id)}/client-config`)
      if (seq !== clientReq.current) return
      setClientConfig(cfg)
    } catch (e) {
      if (seq !== clientReq.current) return
      setClientError(e instanceof Error ? e.message : String(e))
    } finally {
      if (seq === clientReq.current) setClientLoading(false)
    }
  }

  const closeClientConfig = () => {
    clientReq.current += 1
    setClientOpen(false)
    setClientLoading(false)
    setClientError('')
    setClientConfig(null)
  }

  /** 删除失败统一翻成人话：「删除选中」与逐行删除**共用这一份**，别各写一份。
   *
   *  直接调用者（API/自动化）仍然拿到结构化错误；页面上只给用户一句人话，
   *  不再把后端那串英文 confirm 提示原样怼到弹窗里。 */
  const deleteFailed = (e: unknown) => {
    if (e instanceof ApiError) {
      const detail = (e.detail ?? {}) as {
        skipped?: { reason?: string }[]
      }
      const first = detail.skipped?.[0]?.reason
      if (e.status === 428) {
        push('err', '删除是不可逆操作，请再确认一次（已自动带上确认令牌，重试即可）')
      } else if (first) {
        push('err', first)
      } else if (e.status === 409) {
        push('err', e.code === 'not_supported'
          ? `${kernelLabel} 在这里删不了：请改用「删除节点（原生菜单·应急）」在控制台里执行`
          : e.message)
      } else {
        push('err', e.message)
      }
    } else {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }

  const bulkDelete = async (): Promise<boolean> => {
    if (!sel.size) return false
    if (!confirm(`确认删除选中的 ${sel.size} 个节点？此操作会调用原项目的删除入口，不可撤销。`)) return false
    setBusy(true)
    try {
      const r = await api.post<{
        task_ids?: string[]; count?: number
        skipped?: { project_id?: string; role?: string; reason?: string }[]
      }>('/api/nodes/bulk-delete', { ids: [...sel], confirm: NODE_DELETE_CONFIRM })
      const tids = r?.task_ids ?? []
      if (tids.length) {
        push('ok', `已提交删除（${tids.length} 个任务）`)
        onTask(tids[0])
      } else {
        const msg = `${kernelLabel} 在这里没有可执行的删除入口：请改用原生菜单`
        push('err', msg)
        throw new Error(msg)
      }
      // 部分内核删不了时如实说原因（后端已经翻成人话），不吞掉
      for (const s of r?.skipped ?? []) {
        push('err', s.reason || `${s.project_id ?? ''} 的节点没能派发删除`)
      }
      setSel(new Set())
      onChanged()
      return true
    } catch (e) {
      deleteFailed(e)
      throw e
    } finally {
      setBusy(false)
    }
  }

  /** 逐行删除（每行那个垃圾桶图标）：走**同一条**后端链路
   *  `POST /api/nodes/{id}/delete` → `_dispatch_node_delete`，因此能力门控、
   *  确认令牌、名字归一化、错误人话都与「删除选中」完全一致，不另开一条路。 */
  const deleteOne = async (n: NodeRow): Promise<boolean> => {
    const label = n.name || n.node_key
    if (!confirm(`确认删除节点「${label}」？此操作会调用原项目的删除入口，不可撤销。`)) return false
    setBusy(true)
    try {
      const r = await api.post<{
        task_ids?: string[]; count?: number
        skipped?: { project_id?: string; role?: string; reason?: string }[]
      }>(`/api/nodes/${encodeURIComponent(n.id)}/delete`, { confirm: NODE_DELETE_CONFIRM })
      const tids = r?.task_ids ?? []
      if (tids.length) {
        push('ok', `已提交删除「${label}」`)
        onTask(tids[0])
      } else {
        const msg = `${kernelLabel} 在这里没有可执行的删除入口：请改用原生菜单`
        push('err', msg)
        throw new Error(msg)
      }
      for (const s of r?.skipped ?? []) {
        push('err', s.reason || `${s.project_id ?? ''} 的节点没能派发删除`)
      }
      setSel((v) => {
        const next = new Set(v)
        next.delete(n.id)
        return next
      })
      onChanged()
      return true
    } catch (e) {
      deleteFailed(e)
      throw e
    } finally {
      setBusy(false)
    }
  }

  if (readonly) {
    return (
      <Card>
        <EmptyState compact icon={<ListTree size={18} />} title="只读内核"
          hint="PCC 里为只读；请通过 SSH 用内核自己的菜单增删节点。" />
      </Card>
    )
  }

  return (
    <>
    <Card>
      <Toolbar
        right={
          canManage ? (
            <>
              {sel.size > 0 && (
                <AsyncButton variant="danger" size="sm" icon={<Trash2 size={14} />}
                  title="删除选中的节点（不可撤销）"
                  successLabel={`已提交 ${sel.size} 个`}
                  onAction={bulkDelete}>
                  删除选中（{sel.size}）
                </AsyncButton>
              )}
              <button className="btn-primary btn-sm" onClick={onAdd}>
                <Plus size={14} /> 添加节点
              </button>
            </>
          ) : (
            <Badge tone="neutral">客户端角色 · 只读</Badge>
          )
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
          hint={nodes.length ? '换个关键词试试'
            : (canManage ? '点右上角「添加节点」开始' : '客户端节点由订阅同步维护，请在服务端创建或到订阅管理同步')} />
      ) : (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                {canManage && (
                  <th className="w-8">
                    <input type="checkbox" checked={allChecked}
                      onChange={() => setSel(allChecked ? new Set() : new Set(filtered.map((n) => n.id)))} />
                  </th>
                )}
                <th>名称</th><th>协议</th><th>传输</th><th>地址</th>
                <th className="text-right">端口</th><th>状态</th><th>来源</th>
                {canManage && <th className="text-right">分享</th>}
                <th className="w-10 text-right">
                  <span className="sr-only">{canManage ? '删除' : '操作'}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((n) => (
                <tr key={n.id} className={sel.has(n.id) ? 'is-selected' : undefined}>
                  {canManage && (
                    <td>
                      <input type="checkbox" checked={sel.has(n.id)} onChange={() => toggle(n.id)} />
                    </td>
                  )}
                  <td className="font-medium">{n.name || n.node_key}</td>
                  <td><span className="tag">{n.protocol || '—'}</span></td>
                  <td className="text-muted">{n.transport || '—'}</td>
                  <td className="font-mono text-[11px] text-muted">{n.address || '—'}</td>
                  <td className="text-right tabular-nums">{n.port ?? '—'}</td>
                  <td>{n.config_state ? <Badge tone={n.config_state === 'ok' ? 'ok' : 'warn'}>{n.config_state}</Badge> : <span className="text-faint">—</span>}</td>
                  <td className="max-w-[180px] truncate font-mono text-[10.5px] text-faint" title={n.source_config_ref ?? ''}>
                    {n.source_config_ref || '—'}
                  </td>
                  {canManage && (
                    <td className="text-right">
                      <button type="button" className="btn-outline btn-sm" data-node-share={n.id}
                        title="用这个节点生成带有效期和次数的分享链接"
                        onClick={() => onShare?.(n)}>
                        <Share2 size={12} /> 分享
                      </button>
                    </td>
                  )}
                  {/* 逐行删除：以前只有"勾选 → 删除选中"，容易误删隔壁行；
                      现在每行有独立的垃圾桶，走同一条后端链路、同样二次确认。
                      操作默认藏在 hover 之后（.row-actions），红色图标按钮统一语义色。 */}
                  <td className="w-10 text-right">
                    <RowActions>
                      <button type="button" className="icon-action"
                        title="查看客户端配置" aria-label="查看客户端配置"
                        disabled={clientLoading}
                        onClick={() => void openClientConfig(n)}>
                        <FileCode2 size={14} />
                      </button>
                      {canManage && (n.delete_available === false && n.native_delete ? (
                        // 审计 P0-3：这个内核没有非交互删除入口 → 按钮改成
                        // 「打开原生菜单删除（需终端）」，不再让用户点了才发现删不掉。
                        <button type="button" className="icon-action"
                          title={`${n.native_delete.label}：将在控制台里打开原生菜单`}
                          aria-label={n.native_delete.label}
                          disabled={busy}
                          onClick={() => onNativeDelete?.(n)}>
                          <TerminalSquare size={14} />
                        </button>
                      ) : (
                        <span title={n.delete_available === false
                          ? (n.delete_reason || '这个节点在这里删不了')
                          : '删除这个节点'}>
                          <AsyncButton variant="ghost" size="sm" className="icon-action is-danger"
                            title="删除这个节点" aria-label="删除这个节点"
                            icon={<Trash2 size={14} />}
                            disabled={busy || n.delete_available === false}
                            onAction={() => deleteOne(n)} />
                        </span>
                      ))}
                    </RowActions>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
    <Modal open={clientOpen} onClose={closeClientConfig}
      title={`客户端配置 · ${clientLabel || '这个节点'}`} width="lg">
      {clientLoading ? (
        <LoadingState label="正在从内核产物里读取这个节点的客户端配置…" compact />
      ) : clientError ? (
        <div className="tone-danger tone-panel rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
          <div className="font-medium">读取失败</div>
          <div className="mt-1 whitespace-pre-wrap break-words">{clientError}</div>
          <div className="mt-1 text-faint">
            没有展示任何占位数据；稍后重试，或到统一订阅页查看对应通道的订阅。
          </div>
        </div>
      ) : (
        <NodeClientConfig config={clientConfig} />
      )}
    </Modal>
    </>
  )
}

/* ------------------------------------------------------------------ 协议 */
/** 「协议」Tab。
 *
 *  用户的操作路径就是这里：内核 → 工作区 → 「协议」→ 点里面的项 → 结果跳进了控制台。
 *  根因是这里拿到的 `nodeActions` 全是 **pty** 动作（manifest 的 `node.create` 等），
 *  点「创建」等于开控制台，既没有直达也没用上 Web 表单。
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
    onRun: (a: ActionDef) => void; onCreate: (a?: ActionDef | null, proto?: string) => void
    nodeForm: boolean
    currentRole: 'server' | 'client'
    structuredOf: (l: ActionDef[]) => ActionDef[] }) {
  const protocols = project?.roles?.[currentRole]?.protocols ?? []
  const creators = structuredOf(actions.filter((a) => /create|add|batch/.test(a.id)))
  /** 只把真正"建节点"的动作当创建入口（`node.batch_create` 在 HY2 里是导出全部） */
  const primaryCreate = creators.find((a) => isNodeCreateAction(a.id)) ?? creators[0] ?? null
  const canCreate = !readonly && currentRole === 'server' && primaryCreate !== null
  return (
    <div className="grid gap-3 lg:grid-cols-3">
      <Card className="lg:col-span-2">
        <CardHeader title="该项目支持的协议" icon={<Boxes size={13} />} dense
          subtitle="来自项目清单（manifests），不是硬编码的统一列表" />
        <div className="grid gap-2 p-3 sm:grid-cols-2">
          {protocols.length ? protocols.map((p) => (
            <div key={p} className="flex items-center justify-between rounded-lg border border-line px-2.5 py-1.5">
              <span className="text-[12px]">{protocolDisplay(p)}</span>
              {!canCreate ? <Badge tone="neutral">{readonly ? '只读' : '客户端角色'}</Badge>
                : <button className="btn-ghost btn-sm" onClick={() => {
                  // 协议标识**原样**传下去：清单可能列出 reality / socks5，
                  // 而创建动作的 proto 枚举用 socks；找不到时绝不能回退成 vless。
                  onCreate(primaryCreate, p)
                }}>{nodeForm ? '新建' : '创建'}</button>}
            </div>
          )) : <div className="text-[11.5px] text-faint">清单未登记协议列表</div>}
        </div>
      </Card>

      <Card>
        <CardHeader title="创建入口" icon={<Plus size={13} />} dense
          subtitle={nodeForm ? 'Web 表单' : `${creators.length} 个`} />
        <div className="p-3">
          {!canCreate ? (
            <div data-keep className="text-[11.5px] leading-relaxed text-muted">
              {readonly
                ? '只读内核，无创建入口'
                : '客户端角色不创建服务端节点；请在服务端创建后，到「订阅管理」同步。'}
            </div>
          ) : (
            /* 统一走 Web 表单（所有内核）：PTY 的 node.create 只是逃生门，
               不再把终端菜单当协议页的唯一创建入口。 */
            <>
              <button className="btn-primary btn-sm w-full" onClick={() => onCreate(primaryCreate)}>
                <Plus size={14} /> 在 Web 里新建节点
              </button>
              <div className="mt-1.5 text-[10.5px] leading-relaxed text-faint">
                选协议后可以填字段、选预置档与回源；只想改端口时表单顶部还有「只填端口」。
              </div>
            </>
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
          <div className="p-3">
            {readonly ? <div data-keep className="text-[11.5px] text-muted">只读内核，无配置操作</div>
              : actions.length ? <ActionList list={actions} onRun={onRun} />
                : <div className="text-[11.5px] text-faint">该项目没有登记配置类动作</div>}
          </div>
        </Card>
        <Card>
          <CardHeader title="配置位置" icon={<FileCode2 size={13} />} dense />
          <div className="p-4">
            <KV k="配置路径" v={core?.config_path || '—'} mono />
            <KV k="安装目录" v={core?.install_dir || '—'} mono />
            <KV k="协议数量" v={String((project?.roles?.server?.protocols ?? []).length)} />
            <div data-keep className="mt-3 rounded-lg border border-line bg-elevated px-2.5 py-2 text-[11px] leading-relaxed text-muted">下方「配置文件」是内核真实落盘的原文，<b>只读</b>。修改请走原生菜单或上方动作，PCC 不写回任何配置。</div>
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
                  <div data-keep className="mt-2 text-[11px] text-warn">当前显示的是原始值（包含口令/密钥）。切换回来请取消勾选。</div>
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
            <div data-keep className="p-3 text-[11.5px] text-faint">{backupReason || '还没有归档。用上方「配置操作 → 备份」创建一个。'}</div>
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
  /** 启动 / 停止 / 重启 已在顶部「常用操作」条里，这里**不再重复一遍**
   *  （同一动作在同一页面只出现一次 —— 用户抱怨的"按钮重复"）。 */
  const svc = excludeQuickVerbs(actions)
  const moved = actions.length - svc.length
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <Card>
        <CardHeader title="服务详情" icon={<ServerCog size={13} />} dense
          subtitle={core?.service_name || '原项目自己的 systemd 单元'} />
        <div className="p-4">
          <div className="mb-3 flex items-center gap-2">
            <StatusPill state={core?.installed ? (core?.service_status ?? '') : 'n/a'} />
            <span className="text-[11.5px] text-faint">{STATE_LABEL[(core?.service_status ?? '').toLowerCase()] ?? ''}</span>
          </div>
          <div className="grid gap-2">
            {readonly ? <div data-keep className="text-[11.5px] text-muted">只读内核，无服务控制</div>
              : svc.length ? svc.map((a) => <ActionRow key={a.id} action={a} onRun={onRun} />)
                : <div className="text-[11.5px] text-faint">没有登记其它服务动作</div>}
          </div>
        </div>
      </Card>
      <Card>
        <CardHeader title="日志" icon={<ScrollText size={13} />} dense />
        <div className="grid gap-2 p-4">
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
          hint="PCC 里为只读；请通过 SSH 用内核自己的菜单处理。" />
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

  const [shareOpen, setShareOpen] = useState(false)
  const generate = () => setShareOpen(true)

  return (
    <div className="space-y-3">
      <Card>
        <CardHeader title="分享管理" icon={<Share2 size={13} />} dense
          subtitle={`来源内核：${KERNEL_LABEL[kernel] ?? kernel} · 数据来自分享服务（实时）`}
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
            hint="点右上「生成分享」选节点、有效期和次数；也可以在节点表或 Argo 挂载行直接分享" />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>分享标识（脱敏）</th><th>类型</th><th>已用 / 上限</th><th>到期</th>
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

      <NodeShareDialog open={shareOpen} onClose={() => setShareOpen(false)}
        project={kernel} />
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
      <Card>
        <CardHeader title="局域网分发" icon={<Share2 size={13} />} dense
          subtitle={lanIp ? `本机局域网地址 ${lanIp}` : '未识别到局域网地址'}
          right={<button className="btn-outline btn-sm" onClick={() => void refresh()} disabled={busy}>
            {busy ? <Spinner /> : <RefreshCw size={12} />} 刷新
          </button>} />
        {loading ? (
          <div className="flex h-24 items-center justify-center"><Spinner /></div>
        ) : mine.length === 0 ? (
          <EmptyState compact icon={<Share2 size={18} />} title="没有局域网分发入口"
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
/** 「日志」Tab = 与「运维中心 → 内核日志」**同一套操作**（刷新 / 下载 / 清空）。
 *
 *  用户原话："日志有两个入口 —— 运维中心有完整操作，而每个内核工作区里的日志只能看、
 *  无法任何操作。" 以前这里只是一列"查看"按钮（点开还是控制台），信息密度和操作能力
 *  都跟运维中心差一截。现在两处走**同一批后端接口**、同一套危险动作语义：
 *
 *    GET  /api/kernels/logs                          （来源盘点：类型/大小/轮转/能否清空）
 *    GET  /api/kernels/logs/<kernel>?lines=          （读尾部）
 *    GET  /api/kernels/logs/<kernel>/download?lines= （下载，1 MiB 上限并标注截断）
 *    POST /api/kernels/logs/<kernel>/clear           （清空：admin + 二次确认 + 审计；
 *                                                     文件日志先备份再 truncate，
 *                                                     journal 只做视图级并如实标 physical:false）
 *
 *  这里不复制后端逻辑、也不另存日志：只是把同一份能力绑到本内核（kernel 锁死 = projectId）。
 */
interface KlogRotation { configured: boolean; files: string[]; suggested: boolean; note?: string }
interface KlogSource {
  id: string
  kind: 'journal' | 'file'
  unit: string
  path: string
  label: string
  size: number | null
  mtime: number | null
  exists: boolean
  status: string
  clear: string
  note: string
  rotation: KlogRotation
  cleared_at?: number | null
}
interface KlogInventory {
  kernels: Record<string, { kernel: string; label: string; sources: KlogSource[]
    installed: boolean; bytes: number; note: string }>
  capabilities?: Record<string, boolean>
  role?: string
}
interface KlogTail {
  kernel: string
  source: KlogSource | null
  lines: { ts: string; host: string; ident: string; pid: number; message: string }[]
  ok: boolean
  note?: string
  command?: string
  error?: string
  cleared_at?: number | null
  truncated?: boolean
  size?: number
}

const KLOG_LINES = [100, 200, 500, 1000, 2000]

function WorkspaceLogsTab({ projectId, role, actions, readonly, onRun }:
  { projectId: string; role: 'server' | 'client'
    actions: ActionDef[]; readonly: boolean
    onRun: (a: ActionDef) => void }) {
  const { push } = useToast()
  const [inv, setInv] = useState<KlogInventory | null>(null)
  const [sourceId, setSourceId] = useState('')
  const [lines, setLines] = useState(200)
  const [tail, setTail] = useState<KlogTail | null>(null)
  const [loading, setLoading] = useState(false)
  const [clearing, setClearing] = useState<KlogSource | null>(null)
  // 危险操作确认：勾选框 + 主按钮即可（后端仍要求 confirm=来源 id，前端自动填，
  // 用户只点一次；不再让人手打 CLEAR / 来源 id）
  const [ackClear, setAckClear] = useState(false)
  const [busy, setBusy] = useState(false)

  const sources = inv?.kernels?.[projectId]?.sources ?? []
  const kernelInfo = inv?.kernels?.[projectId] ?? null

  const loadInv = useCallback(async () => {
    try {
      setInv(await api.get<KlogInventory>('/api/kernels/logs'))
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }, [push])

  const loadTail = useCallback(async () => {
    setLoading(true)
    try {
      const p = new URLSearchParams({ lines: String(lines) })
      if (sourceId) p.set('source', sourceId)
      setTail(await api.get<KlogTail>(`/api/kernels/logs/${encodeURIComponent(projectId)}?${p}`))
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [projectId, sourceId, lines, push])

  useEffect(() => { void loadInv() }, [loadInv])
  useEffect(() => { void loadTail() }, [loadTail])

  /** 下载地址：真正抓取 / 落盘统一由 `<DownloadButton>`（useDownload）做，
   *  这里只拼 query，不再自己 createObjectURL。 */
  const downloadUrl = () => {
    const p = new URLSearchParams({ lines: '2000' })
    if (sourceId) p.set('source', sourceId)
    return `/api/kernels/logs/${encodeURIComponent(projectId)}/download?${p}`
  }

  const doClear = async (dryRun: boolean) => {
    if (!clearing) return
    setBusy(true)
    try {
      const r = await api.post<{ ok: boolean; note?: string; physical?: boolean }>(
        `/api/kernels/logs/${encodeURIComponent(projectId)}/clear`,
        { source: clearing.id, confirm: clearing.id, dry_run: dryRun, backup: true })
      push('ok', r.note || (dryRun ? '预览完成' : '已处理'))
      if (!dryRun) {
        setClearing(null)
        setAckClear(false)
        await loadInv()
        await loadTail()
      }
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const confirmOk = !!clearing && ackClear

  return (
    <div className="space-y-3">
      <Card>
        <CardHeader title="日志" icon={<ScrollText size={13} />} dense
          subtitle={`${KERNEL_LABEL[projectId] ?? projectId} · ${role === 'client' ? '客户端' : '服务端'} · 与「运维中心 → 内核日志」同一套操作`}
          right={<Badge tone={sources.length ? 'ok' : 'neutral'}>{sources.length} 个来源</Badge>} />
        <div className="flex flex-wrap items-center gap-2 p-3">
          <select className="input w-auto min-w-[15rem]" value={sourceId}
            onChange={(e) => setSourceId(e.target.value)}>
            <option value="">默认来源</option>
            {sources.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}（{s.kind === 'journal' ? 'journald' : '文件'}）
              </option>
            ))}
          </select>
          <select className="input w-auto" value={lines}
            onChange={(e) => setLines(Number(e.target.value))}>
            {KLOG_LINES.map((n) => <option key={n} value={n}>最近 {n} 行</option>)}
          </select>
          <button className="btn-outline btn-sm" disabled={loading}
            onClick={() => { void loadInv(); void loadTail() }}>
            {loading ? <Spinner /> : <RefreshCw size={13} />} 刷新
          </button>
          <DownloadButton url={downloadUrl()} disabled={!sources.length}
            filename={`${projectId}-logs.txt`} label="下载"
            title="下载完整日志（单次上限 1 MiB，超出会标注截断）" />
          <button className="btn-danger-ghost btn-sm" disabled={!sources.length || readonly}
            title={readonly ? '只读内核不能清空日志' : 'admin + 二次确认 + 审计'}
            onClick={() => {
              const src = sources.find((s) => s.id === sourceId) || sources[0]
              if (!src) { push('err', '没有可清空的日志来源'); return }
              setClearing(src)
              setAckClear(false)
            }}>
            <Trash2 size={13} /> 清空
          </button>
        </div>
        {kernelInfo?.note && (
          <div className="border-t border-line px-3 py-1.5 text-[10.5px] leading-relaxed text-muted">
            {kernelInfo.note}
          </div>
        )}
        <div className="table-wrap border-t border-line">
          <table className="w-full min-w-[720px]">
            <thead className="bg-elevated/40">
              <tr>
                <th className="th">日志来源</th>
                <th className="th">类型</th>
                <th className="th">大小</th>
                <th className="th">最后写入</th>
                <th className="th">轮转</th>
                <th className="th">能清空吗</th>
              </tr>
            </thead>
            <tbody>
              {sources.length === 0 && (
                <tr><td className="td text-[11px] text-muted" colSpan={6} data-keep>
                  本机没有找到它的日志来源（可能没安装，或它不写日志）
                </td></tr>
              )}
              {sources.map((s) => (
                <tr key={s.id} className={clsx('row cursor-pointer', sourceId === s.id && 'bg-accent/5')}
                  onClick={() => setSourceId(s.id)}>
                  <td className="td max-w-[22rem]">
                    <div className="truncate font-mono text-[10.5px]">{s.label}</div>
                    {s.note && <div className="truncate text-[10px] tone-warn">{s.note}</div>}
                  </td>
                  <td className="td text-[10.5px]">
                    <Badge tone={s.kind === 'journal' ? 'info' : 'neutral'}>
                      {s.kind === 'journal' ? 'journald' : '文件'}
                    </Badge>
                  </td>
                  <td className="td font-mono text-[10.5px]">{s.size != null ? fmtBytes(s.size) : '—'}</td>
                  <td className="td text-[10.5px] text-muted">{s.mtime ? timeAgo(s.mtime) : '—'}</td>
                  <td className="td text-[10.5px]">
                    {s.kind === 'journal'
                      ? <Badge tone="neutral">journald 管理</Badge>
                      : s.rotation?.configured
                        ? <Badge tone="ok">有</Badge>
                        : <Badge tone="warn">无（只涨不缩）</Badge>}
                  </td>
                  <td className="td text-[12px]">
                    {s.clear === 'truncate'
                      ? <span>可以（先备份再清空文件）</span>
                      : <span>只能视图级清空（physical:false）</span>}
                    {s.cleared_at ? (
                      <div className="text-[10px] text-muted">上次清空：{fmtTime(s.cleared_at)}</div>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card>
        <CardHeader title="最近日志" icon={<TerminalSquare size={13} />} dense
          subtitle={tail?.command || '读取来源的尾部'} />
        {tail?.note && (
          <div className="border-b border-line px-3 py-1.5 text-[10.5px] leading-relaxed tone-warn">{tail.note}</div>
        )}
        {tail?.error && (
          <div className="border-b border-line px-3 py-1.5 text-[10.5px] tone-danger">{tail.error}</div>
        )}
        <pre className="max-h-[26rem] overflow-auto p-3 font-mono text-[10.5px] leading-relaxed">
{(tail?.lines ?? []).map((row) => row.ts
  ? `${row.ts} ${row.ident}${row.pid ? `[${row.pid}]` : ''}: ${row.message}`
  : row.message).join('\n') || '（没有日志行）'}
        </pre>
      </Card>

      {/* 原生日志动作（清单里登记的 logs.*）：保留为"用内核自己的入口看"的兜底。
          以前这里手搓了一遍动作行（标题 + 一个 btn-outline），和别处的动作卡长得不一样；
          现在统一走 ActionRow，三档样式与副标题口径一致。 */}
      {actions.length > 0 && (
        <Card>
          <CardHeader title="内核自己的日志入口" icon={<TerminalSquare size={13} />} dense
            subtitle="清单里登记的 logs.* 动作（走原项目入口 / 控制台），与上面的读法不冲突" />
          <div className="p-3">
            <ActionList list={actions} onRun={onRun} />
          </div>
        </Card>
      )}

      <Modal open={!!clearing} onClose={() => { setClearing(null); setAckClear(false) }}
        title={<span className="inline-flex items-center gap-1.5 text-danger">
          <AlertTriangle size={14} /> 清空日志（危险操作）</span>}
        footer={<>
          <button className="btn-outline btn-sm" onClick={() => setClearing(null)}>取消</button>
          <button className="btn-outline btn-sm" disabled={busy || !clearing}
            onClick={() => void doClear(true)}>先预览</button>
          <button className="btn-primary btn-sm" disabled={busy || !confirmOk}
            onClick={() => void doClear(false)}>
            {busy ? <Spinner /> : null} 确认清空
          </button>
        </>}>
        {clearing && (
          <div className="space-y-3 text-[11.5px] leading-relaxed">
            <KV k="来源" v={clearing.label} mono />
            <KV k="类型" v={clearing.kind === 'journal' ? 'journald（系统日志）' : '文件日志'} />
            <KV k="当前大小" v={clearing.size != null ? fmtBytes(clearing.size) : '—'} />
            <div className="rounded-lg border border-danger/30 bg-danger-soft/40 p-2.5 tone-danger">
              <div className="font-medium">会丢失历史排障信息</div>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {clearing.kind === 'journal' ? (
                  <>
                    <li>journald 不能"只清某个单元"：这里只做视图级清空（记 cleared_at，之后只显示新的行）</li>
                    <li>磁盘上的旧日志仍在；要回收空间请配 SystemMaxUse 或手动全局 vacuum</li>
                  </>
                ) : (
                  <>
                    <li>文件会被清空（PCC 会先在同目录备份成 <span className="mono">*.pcc-bak-时间戳</span>）</li>
                    <li>内核进程会继续往这个文件追加新日志</li>
                  </>
                )}
                <li>这个动作要 admin 权限，且会写审计日志</li>
              </ul>
            </div>
            <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-line px-2.5 py-2">
              <input type="checkbox" className="mt-0.5" checked={ackClear}
                onChange={(e) => setAckClear(e.target.checked)} />
              <span>
                我已了解：清空后上面的历史日志不可恢复
                {clearing.kind === 'journal'
                  ? '（journald 只做视图级清空，旧日志仍在磁盘上）'
                  : '（PCC 会先在同目录备份成 *.pcc-bak-时间戳）'}
              </span>
            </label>
            <DownloadButton url={downloadUrl()} filename={`${projectId}-logs.txt`}
              label="先下载再清空" title="先留一份完整日志，再清空" />
          </div>
        )}
      </Modal>
    </div>
  )
}


/* ------------------------------------------------------------------ 原生功能 */
/** 把 manifest 里登记的全部原项目动作列出来。
 *  目的：原面板有什么，Web 里就能找到什么，不因为导航设计而藏功能。
 *
 *  分区口径（2026-12 用户反馈"区域与区域之间要直观"）：
 *    ① 日常 → ② 高级 → ③ 应急（原生菜单，默认折叠）。
 *  分档由 `actionTier()` 按 manifest 的 risk + 是否交互式算出来，**无交互式的排前面**；
 *  交互式动作统一收进最后一档的折叠区（它们只能进内核自己的菜单，点一下就打开它），
 *  列表里不再和"在网页里点一下就做完"的动作混在一起。 */
function NativeTab({ actions, readonly, onRun }:
  { actions: ActionDef[]; readonly: boolean; onRun: (a: ActionDef) => void }) {
  const pty = usePtyIds()
  const [q, setQ] = useState('')

  const tiered = useMemo(() => {
    const kw = q.trim().toLowerCase()
    const list = kw
      ? actions.filter((a) => (a.id + ' ' + a.title + ' ' + (a.description || ''))
        .toLowerCase().includes(kw))
      : actions
    const out: Record<ActionTier, ActionDef[]> = { daily: [], advanced: [], emergency: [] }
    for (const a of list) out[actionTier(a, pty.has(a.id))].push(a)
    return out
  }, [actions, q, pty])

  /** 档内再按 manifest 的 group 分组（服务 / 节点 / 配置 / 分享…）：
   *  找东西时用户想的是"这是干什么的"，不是"清单里第几条"。
   *  分组口径只有一份，在 `groupActions()`；这里不再自己写一套。 */
  const TierBlock = ({ tier, list }: { tier: ActionTier; list: ActionDef[] }) => (
    <div className="p-3">
      <div className="mb-3 flex flex-wrap items-baseline gap-1.5">
        <span className="text-[12.5px] font-semibold">{TIER_META[tier].title}</span>
        <span className="rounded bg-elevated px-1 text-[10.5px] text-muted">{list.length}</span>
        <span className="text-[11.5px] text-muted">{TIER_META[tier].note}</span>
      </div>
      <ActionGroups list={list} onRun={onRun} />
    </div>
  )

  if (readonly) {
    return (
      <Card>
        <EmptyState compact icon={<Wrench size={18} />} title="只读内核"
          hint="该项目在 PCC 里为只读，请在那台机器上用内核自己的菜单管理。" />
      </Card>
    )
  }

  const total = tiered.daily.length + tiered.advanced.length + tiered.emergency.length
  return (
    <div className="space-y-3">
      <Card>
        <Toolbar>
          <div className="relative">
            <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-faint" />
            <input className="input h-8 w-64 pl-8 text-[12.5px]" placeholder="搜索原项目功能（如：证书 / DNS / 测速）"
              value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
          <span className="text-[11px] text-muted">
            共 {actions.length} 项 · 日常 {tiered.daily.length} / 高级 {tiered.advanced.length}
            {' '}/ 应急 {tiered.emergency.length}
          </span>
        </Toolbar>
        <div className="divide-y divide-line">
          {total === 0 && (
            <BlankState compact icon={<Search size={18} />} title="没有匹配的功能"
              reason="清单里的动作标题与说明都没命中这个关键词。"
              next="换个词（如证书 / DNS / 测速），或清空搜索框看全部。" />
          )}
          {tiered.daily.length > 0 && <TierBlock tier="daily" list={tiered.daily} />}
          {tiered.advanced.length > 0 && <TierBlock tier="advanced" list={tiered.advanced} />}
          {/* 应急：交互式动作默认收起。它们必须在内核自己的菜单里逐项选择，
              摆进日常列表只会让"点一下是什么"变模糊。
              展开用 grid-template-rows 0fr → 1fr 推 180ms（见 .motion-fold）。 */}
          {tiered.emergency.length > 0 && (
            <details className="group motion-fold">
              <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2.5
                text-[12.5px] font-semibold transition-colors hover:bg-elevated [&::-webkit-details-marker]:hidden">
                <ChevronRight size={13} className="motion-chevron shrink-0 text-muted" />
                <span>{TIER_META.emergency.title}</span>
                <span className="rounded bg-elevated px-1 text-[10.5px] font-normal text-muted">
                  {tiered.emergency.length}
                </span>
                <span className="ml-auto text-[11px] font-normal text-muted">展开 / 收起</span>
              </summary>
              <div className="motion-rows">
                <div className="min-h-0 overflow-hidden">
                  {/* 顶分隔线由外层 `.divide-y` 画，这里不再自己加 border-t（否则是两道 1px） */}
                  <div className="bg-elevated/20 px-3 py-2">
                    <div className="text-[12px] leading-relaxed text-muted" data-keep>
                      这些是内核自己的交互式菜单项：点「打开原生菜单」会带上这条动作进入
                      控制台，由你在菜单里逐步选择；PCC 不代答、也不猜参数。
                    </div>
                  </div>
                  <div className="border-t border-line">
                    <TierBlock tier="emergency" list={tiered.emergency} />
                  </div>
                </div>
              </div>
            </details>
          )}
        </div>
      </Card>
    </div>
  )
}

/* ------------------------------------------------------------------ 高级（精细操作） */
/** 「高级」Tab 里的**原文摘录**清单。
 *
 *  为什么是"摘录"而不是又一个文件浏览器：配置 Tab 已经能看全文；这一页要回答的是
 *  "ECH / 带宽 / 拥塞 / 跳跃区间 / 分流规则到底写成了什么"，所以按关键词把相关行
 *  摘出来，并给一键复制 —— 用户改之前能先对一眼原文。
 */
const ADV_EXCERPTS: { id: string; title: string; note: string; match: RegExp }[] = [
  { id: 'cert', title: '证书与私钥', note: 'cert / key 指向哪个文件 —— 直引还是副本看上面「证书」区',
    match: /^\s*(cert|key):/i },
  { id: 'ech', title: 'ECH 参数', note: 'ech: 块（开关、密钥、公钥名）',
    match: /^\s*ech(-key|-public-name)?:/i },
  { id: 'bandwidth', title: '带宽（bandwidth）', note: '填了带宽就是 Brutal 硬发，congestion 管不到它',
    match: /^\s*bandwidth:/i },
  { id: 'congestion', title: '拥塞控制（congestion）', note: 'congestion: bbr / reno（profile 只跟 bbr 配）',
    match: /^\s*(congestion|bbr-profile):/i },
  { id: 'hop', title: '端口跳跃原始区间', note: 'listen 上的端口 / 区间原始写法',
    match: /^\s*listen:/i },
  { id: 'acl', title: '分流原始配置（ACL / 出站）', note: 'acl: / outbounds: / inbounds: 的原始行',
    match: /^\s*(acl|outbounds|inbounds):/i },
  { id: 'masquerade', title: '伪装（masquerade）', note: 'masquerade: 的类型与参数',
    match: /^\s*masquerade:/i },
  { id: 'obfs', title: 'obfs 混淆', note: 'obfs: 的类型（salamander）与口令是否存在',
    match: /^\s*obfs:/i },
]

/** 从配置文件原文里按正则摘行（去注释、去空行、限量）。 */
function pickLines(text: string, re: RegExp, max = 12): string[] {
  if (!text) return []
  return text.split('\n')
    .map((l) => l.trimEnd())
    .filter((l) => l.trim() && !l.trim().startsWith('#') && re.test(l))
    .slice(0, max)
}

/** 各内核 kctl.sh 真实存在的命令（W 里"原始命令回显"只列真的能跑的那几条）。 */
const KCTL_COMMANDS: Record<string, string[]> = {
  xray: ['version --json', 'capabilities --json', 'status --json', 'server nodes --json', 'service status --json'],
  mihomo: ['version --json', 'capabilities --json', 'status --json', 'server nodes --json', 'service status --json'],
  'sing-box': ['version --json', 'capabilities --json', 'status --json', 'server nodes --json', 'service status --json'],
  hysteria2: ['version --json', 'capabilities --json', 'server nodes --json', 'server certs --json',
    'server firewall --json', 'server relay list --json', 'server doctor --json'],
}

/** HY2 节点的证书 / ECH / 跳跃摘要（来自 `GET /api/client/hysteria2/overview`，只读）。 */
interface AdvHy2Node {
  name: string
  listen?: string
  unit?: string
  cert?: string
  cert_mode?: string
  cert_source?: string
  cert_stale?: boolean | null
  ech?: { enabled?: boolean; public_name?: string; parse_ok?: boolean | null }
  hop?: { enabled?: boolean; range?: string; first_port?: number; range_length?: number }
}

/** 「高级」页里的折叠段落：原本占着日常 Tab 条的精细内容（配置全文 / 服务详情 /
 *  原生功能全集）挪到这里，**能力不减、路由不变**，只是不再挤日常 Tab。
 *
 *  用原生 `<details>`：无 JS 状态、键盘可操作、默认收起。 */
function AdvancedSection({ title, hint, help, children }:
  { title: string; hint?: React.ReactNode; help?: HelpSpec
    children: React.ReactNode }) {
  return (
    <details className="group motion-fold card overflow-hidden">
      <summary className="flex cursor-pointer list-none items-center gap-2 border-b border-line
        px-4 py-2.5 text-[13px] font-semibold transition-colors hover:bg-elevated
        [&::-webkit-details-marker]:hidden">
        <ChevronRight size={13} className="motion-chevron shrink-0 text-muted" />
        <span className="min-w-0 flex-1 truncate">{title}</span>
        {help && <Help {...help} />}
        <span className="shrink-0 text-[10.5px] font-normal text-faint">展开 / 收起</span>
      </summary>
      <div className="motion-rows">
        <div className="min-h-0 overflow-hidden">
          {hint && (
            <div className="border-b border-line px-4 py-1.5 text-[10.5px] leading-relaxed text-faint">
              {hint}
            </div>
          )}
          <div className="p-3">{children}</div>
        </div>
      </div>
    </details>
  )
}

/** 「高级」Tab：把**精细化操作**从日常界面里拿出来的地方。
 *
 *  用户原话："简单的操作放上面，精细化的操作专门找一个高级设置界面。"
 *  * 默认 Tab 只有概览 / 节点 / 分流 / 中继 / 日志这些日常项；
 *  * 这里放证书、ECH、拥塞、跳跃原始区间、分流原文、unit、路径、kctl 命令回显；
 *  * 一律**只读摘录 + 可复制命令**（PCC 不写内核配置），所以顶部那句
 *    "这里会直接改内核配置，改前请先备份" 配一个真实的备份按钮（清单里的 config.backup）。
 */
function AdvancedTab({ name, projectId, role, core, hostId, kctl, pcc, readonly, actions,
                       onRun, onCheckKctl }:
  { name: string; projectId: string; role: 'server' | 'client'
    core: CoreState | null; hostId: string; kctl: KctlInfo | null; pcc: PccVersion | null
    readonly: boolean; actions: ActionDef[]
    onRun: (a: ActionDef) => void; onCheckKctl: () => void }) {
  const [doc, setDoc] = useState<ConfigDoc | null>(null)
  const [docPath, setDocPath] = useState('')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [hy2, setHy2] = useState<{ nodes: AdvHy2Node[]; egress?: any } | null>(null)

  const backup = actions.find((a) => a.id === 'config.backup') ?? null
  const kctlPath = kctl?.kctl || kctl?.vendor?.installed_path || ''
  const cmds = (KCTL_COMMANDS[projectId] ?? KCTL_COMMANDS.xray).map((c) => `${kctlPath || '<kctl.sh>' } ${c}`)

  const load = useCallback(async () => {
    setBusy(true); setReason('')
    try {
      const res = await api.get<{ files: ConfigFileRow[]; reason?: string }>(
        `/api/hosts/${hostId}/configs?project_id=${encodeURIComponent(projectId)}&role=${encodeURIComponent(role)}`)
      const files = res.files ?? []
      const pick = files.find((f) => /\.(yaml|yml)$/i.test(f.name))
        ?? files.find((f) => /\.json$/i.test(f.name)) ?? files[0]
      if (!pick) { setDoc(null); setReason(res.reason || '没有找到配置文件'); return }
      setDocPath(pick.path)
      const d = await api.get<ConfigDoc>(
        `/api/hosts/${hostId}/config?project_id=${encodeURIComponent(projectId)}`
        + `&role=${encodeURIComponent(role)}&redact=1&path=${encodeURIComponent(pick.path)}`)
      setDoc(d)
    } catch (e) {
      setReason(e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }, [hostId, projectId, role])

  useEffect(() => { void load() }, [load])


  /** HY2 的证书 / ECH / 跳跃摘要与分流原文（只读。其它内核算这一类没有这个接口）。 */
  useEffect(() => {
    if (projectId !== 'hysteria2') { setHy2(null); return }
    api.get<{ nodes: AdvHy2Node[]; egress?: any }>('/api/client/hysteria2/overview')
      .then((v) => setHy2({ nodes: v.nodes ?? [], egress: v.egress }))
      .catch(() => setHy2(null))
  }, [projectId])

  const certCommand = `${kctlPath || '<kctl.sh>'} server node create --name <节点名> --port <端口> `
    + `--cert <证书路径> --key <私钥路径> --cert-mode link|copy|auto`

  return (
    <div className="space-y-3">
      {/* 顶部一句话说明 + 可执行的备份（不是免责声明式的空话） */}
      <div className="rounded-lg border border-warn/30 bg-warn-soft/60 px-3 py-2.5">
        <div className="flex items-start gap-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-warn" />
          <div className="min-w-0 flex-1 text-[11.5px] leading-relaxed text-warn">
            <b>这里会直接改内核配置，改前请先备份。</b>
            <span className="text-muted">
              这一页的每一项都对应内核自己的配置文件或 kctl.sh 的真实参数；
              PCC 只做只读摘录与命令回显，写操作仍然交给内核自己的脚本。
            </span>
          </div>
          {backup && (
            <button className="btn-outline btn-sm shrink-0" disabled={readonly}
              onClick={() => onRun(backup)} title="调用内核自己的备份入口（PCC 不写文件）">
              <Archive size={12} /> 先备份
            </button>
          )}
        </div>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        {/* ------------------------------------------------ 路径 / 单元 / 版本 */}
        <Card>
          <CardHeader title="路径与单元" icon={<FileCode2 size={13} />} dense
            subtitle="这些值就是内核实际在用的，别按猜的路径改" />
          <div className="p-4">
            <KV k="内核" v={name} />
            <KV k="unit 名称" v={core?.service_name || '—'} mono />
            <KV k="安装路径" v={core?.install_dir || '—'} mono />
            <KV k="配置路径" v={core?.config_path || '—'} mono />
            <KV k="配置文件（本页摘录自）" v={docPath || '—'} mono />
            <KV k="内核版本 / 引擎" v={`${core?.project_version || '—'} / ${core?.engine_version || '—'}`} mono />
            <KV k="PCC 版本" v={pcc ? `v${pcc.version}（${pcc.codename}）` : '—'} />
            <div className="mt-2 flex flex-wrap items-center gap-1.5">
              <CopyButton text={core?.service_name || ''} label="复制 unit 名" />
              <CopyButton text={core?.install_dir || ''} label="复制安装路径" />
              <CopyButton text={core?.config_path || ''} label="复制配置路径" />
            </div>
          </div>
        </Card>

        {/* ------------------------------------------------ kctl 原始命令回显 */}
        <Card>
          <CardHeader title="kctl 原始命令回显" icon={<TerminalSquare size={13} />} dense
            subtitle="PCC 调用内核时实际会跑的命令（可直接复制去机器上跑）"
            right={<button className="btn-ghost btn-sm" onClick={onCheckKctl}>
              <RefreshCw size={12} /> 检查
            </button>} />
          <div className="space-y-1.5 p-3">
            {cmds.map((c) => (
              <div key={c} className="flex items-center justify-between gap-2 rounded-lg border border-line px-2.5 py-1.5">
                <code className="min-w-0 truncate font-mono text-[11px]">{c}</code>
                <CopyButton text={c} label="复制" />
              </div>
            ))}
            <div className="flex items-center justify-between gap-2 pt-1">
              <span className="text-[10.5px] leading-relaxed text-faint">
                kctl.sh 落点：{kctlPath || '未找到'} · 与发布版
                {kctlStateView(kctl?.vendor?.state ?? '').label}
              </span>
              <CopyButton text={cmds.join('\n')} label="一键复制全部命令" />
            </div>
          </div>
        </Card>
      </div>

      {/* ------------------------------------------------------ 原文摘录（参数） */}
      <Card>
        <CardHeader title="内核配置原文摘录" icon={<Settings2 size={13} />} dense
          subtitle={busy ? '读取中…' : doc ? `${doc.path} · 敏感值已脱敏 · 只读` : (reason || '没有读到配置文件')}
          right={<button className="btn-ghost btn-sm" onClick={() => void load()} disabled={busy}>
            {busy ? <Spinner /> : <RefreshCw size={12} />} 重读
          </button>} />
        <div className="grid gap-2 p-3 sm:grid-cols-2">
          {ADV_EXCERPTS.map((g) => {
            const lines = pickLines(doc?.text ?? '', g.match)
            return (
              <div key={g.id} className="rounded-lg border border-line">
                <div className="flex items-center justify-between gap-2 border-b border-line px-2.5 py-1.5">
                  <div className="min-w-0">
                    <div className="truncate text-[11.5px] font-medium">{g.title}</div>
                    <div className="truncate text-[10px] text-faint" title={g.note}>{g.note}</div>
                  </div>
                  {lines.length > 0 && <CopyButton text={lines.join('\n')} label="复制" />}
                </div>
                <div className="p-2">
                  {lines.length ? (
                    <pre className="max-h-24 overflow-auto whitespace-pre-wrap break-all font-mono text-[10.5px] leading-relaxed text-muted">
{lines.join('\n')}
                    </pre>
                  ) : (
                    <div className="text-[10.5px] text-faint" data-keep>配置文件里没有这一项（或没读到）</div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </Card>

      {/* ------------------------------------------------- HY2：证书 / ECH / 跳跃 / 分流 */}
      {projectId === 'hysteria2' && (
        <Card>
          <CardHeader title="证书 / ECH / 跳跃 / 分流（逐节点原文数）" icon={<ShieldCheck size={13} />} dense
            subtitle="数据来自 kctl server nodes / server certs（只读；PCC 不解析 /etc/hysteria）" />
          <div className="space-y-2 p-3">
            {!hy2 ? (
              <div className="text-[11.5px] text-faint" data-keep>没读到 Hysteria2 概览（kctl 不可用或还没装节点）。</div>
            ) : !hy2.nodes.length ? (
              <div className="text-[11.5px] text-faint">还没有节点。</div>
            ) : hy2.nodes.map((n) => {
              const mode = n.cert_mode || n.cert || ''
              const link = mode === 'link'
              return (
                <div key={n.name} className="rounded-lg border border-line px-2.5 py-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[12px] font-medium">{n.name}</span>
                    <Badge tone={link ? 'ok' : 'warn'} title={link
                      ? '直引（link）：证书续期后自动跟随，不用重建节点'
                      : '副本（copy）：续期后要重新复制，否则会继续用旧证书'}>
                      {link ? '直引 link' : mode === 'copy' ? '副本 copy' : (mode || '证书模式未知')}
                    </Badge>
                    {n.cert_stale === true && <Badge tone="bad">副本已落后于源证书</Badge>}
                    <span className="font-mono text-[10.5px] text-faint">{n.unit || ''}</span>
                  </div>
                  <div className="mt-1 grid gap-1 text-[10.5px] leading-relaxed text-muted sm:grid-cols-2">
                    <div>证书：<span className="font-mono break-all">{n.cert_source || '—'}</span></div>
                    <div>listen：<span className="font-mono">{n.listen || '—'}</span></div>
                    <div>ECH：{n.ech?.enabled
                      ? <span>已开（{n.ech?.public_name || '公钥名未读到'}）</span>
                      : <span>未开</span>}</div>
                    <div>端口跳跃原始区间：<span className="font-mono">{n.hop?.enabled ? (n.hop?.range || '已开（区间未读到）') : '未开'}</span></div>
                  </div>
                </div>
              )
            })}
            {hy2?.nodes?.length ? (
              <div className="rounded-lg border border-line bg-elevated/60 px-2.5 py-2">
                <div className="mb-1 flex items-center justify-between gap-2">
                  <span className="text-[11px] font-medium">直引 / 副本怎么切</span>
                  <CopyButton text={certCommand} label="复制命令" />
                </div>
                <code className="block break-all font-mono text-[10.5px] text-muted">{certCommand}</code>
              </div>
            ) : null}
            {hy2?.egress?.rules?.length ? (
              <div className="rounded-lg border border-line">
                <div className="flex items-center justify-between gap-2 border-b border-line px-2.5 py-1.5">
                  <span className="text-[11.5px] font-medium">分流原始配置（ACL 原文）</span>
                  <CopyButton text={(hy2.egress.rules as any[]).map((r) => r.raw).join('\n')} label="复制" />
                </div>
                <pre className="max-h-32 overflow-auto p-2 font-mono text-[10.5px] leading-relaxed text-muted">
{(hy2.egress.rules as any[]).map((r) => r.raw).join('\n')}
                </pre>
                <div data-keep className="border-t border-line px-2.5 py-1.5 text-[10.5px] text-faint">默认出口：<span className="font-mono">{hy2.egress.default_outbound || '—'}</span></div>
              </div>
            ) : null}
          </div>
        </Card>
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ 动作行 */
/** 交互式动作（清单里 `exec_kind=pty`）的 id 集合，由 `/api/pty/actions` 取。
 *
 *  用 context 而不是一路传参：动作行在协议 / 配置 / 服务 / 原生功能四个地方各渲染
 *  一次，逐层加参数只要漏一处，那一处的按钮就会假装"点一下在网页里做完"。
 *  值里只放**本内核**的动作 id（`projectId/actionId` 去掉前一半）。 */
const PtyIdsCtx = React.createContext<ReadonlySet<string>>(new Set())
const usePtyIds = () => React.useContext(PtyIdsCtx)

/* 动作的三档语义（日常 / 高级 / 应急）与"点下去会怎样"的一句话副标题，
   都是纯函数，放在 `lib/actionTiers.ts`：那里可以在 node 里直接跑真值测试
   （测试会拿真实的 manifest 描述过一遍，确认用户可见文案里不会漏出开发期词汇）。 */
/** 一条动作 = **一张卡**：标题 + 一句后果（12px 灰字）+ 一个主按钮。
 *
 *  三档只差三个东西（样式 / 图标 / 文案），颜色只有两个语义（中性 / 危险），
 *  不再"每个动作一套配色"：
 *    日常 —— 中性描边按钮 `btn-outline`，图标在左，文案「执行」；
 *    高级 —— 红边 `btn-danger-outline`，hover 才在标题旁浮出「不可逆 · 需确认」；
 *    应急 —— `btn-ghost`，文案「打开原生菜单」（它只能进内核自己的菜单逐项选）。
 *
 *  确认仍然只有一个弹窗（ActionRunner 的 requires_confirm / DangerModal），
 *  这里只负责"一眼看出这条点下去会发生什么"。 */
function ActionRow({ action, onRun }: { action: ActionDef; onRun: (a: ActionDef) => void }) {
  const pty = usePtyIds()
  const isPty = pty.has(action.id)
  const risky = action.risk === 'high' || action.risk === 'critical'
  const tier = actionTier(action, isPty)
  const effect = actionEffect(action, isPty)
  /** 本机能不能真的执行这一条：由后端按能力探测给出（`supported === false` 才是
   *  **明确不可用**；null / 老后端没有这个字段 = 不表态，仍按可点处理，不假装禁用）。
   *  只在列表层消费这三个字段，前端不认内核名、不认能力名。 */
  const cap = action as ActionDef & {
    requires_capability?: string | null; supported?: boolean | null
    unsupported_reason?: string | null
  }
  const off = cap.supported === false
  const reason = off ? (cap.unsupported_reason || '').trim() : ''
  /* 应急档一律 ghost：它只是"打开内核自己的菜单"，真正会发生什么由菜单里的人决定，
     所以不摆红色按钮。危险程度仍由卡片红边 + 风险徽标表达。 */
  const cls = tier === 'emergency' ? 'btn-ghost' : risky ? 'btn-danger-outline' : 'btn-outline'
  const Icon = tier === 'emergency' ? TerminalSquare : Play
  return (
    <div data-tier={tier}
      className={clsx('group chip-host motion-card flex items-center gap-2.5 rounded-lg border px-2.5 py-2',
        risky ? 'border-danger/35 bg-danger-soft/20' : 'border-line bg-surface',
        off && 'opacity-70')}>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <span className="min-w-0 truncate text-[12.5px] font-medium">{action.title}</span>
          {risky && <RiskBadge risk={action.risk} />}
          {isPty && <Badge tone="info">原生菜单</Badge>}
          {tier === 'advanced' && (
            <span className="motion-chip shrink-0 items-center gap-0.5 text-[10.5px] font-medium text-danger">
              <AlertTriangle size={10} /> 不可逆 · 需确认
            </span>
          )}
        </div>
        {off ? (
          <div className="mt-0.5 flex items-start gap-1 text-[12px] leading-relaxed text-muted" title={reason}>
            <Ban size={11} className="mt-1 shrink-0 text-faint" />
            <span className="line-clamp-2 min-w-0">{reason || '本机当前不支持这个入口'}</span>
          </div>
        ) : (
          <div className="mt-0.5 line-clamp-2 text-[12px] leading-relaxed text-muted" title={effect}>{effect}</div>
        )}
      </div>
      <button className={clsx('btn btn-action shrink-0', cls)} onClick={() => onRun(action)}
        disabled={off} title={off ? reason : effect}>
        <Icon size={14} /> {tier === 'emergency' ? '打开原生菜单' : '执行'}
      </button>
    </div>
  )
}

/* ------------------------------------------------------------------ 动作分组网格 */
/** 分组的**唯一**顺序与中文名：
 *  服务 → 节点 → 配置 → 分享 → 安装与内核 → 内核 → 诊断 → 订阅产物 → 隧道 → 其它。
 *  顺序写死是因为用户是按"这是干什么的"找东西的（服务 / 节点 / 配置 / 分享），
 *  不是按 manifest 里字段出现的先后。以后清单里新增的组不进这张表也照样渲染 ——
 *  没登记的组按字母序排在已知组之后，仍有个小标题，不丢动作。 */
const ACTION_GROUP_ORDER = ['service', 'nodes', 'config', 'sharing', 'lifecycle', 'core',
  'system', 'pull', 'tunnel'] as const
const ACTION_GROUP_LABEL: Record<string, string> = {
  service: '服务', nodes: '节点', config: '配置', sharing: '分享',
  lifecycle: '安装与内核', core: '内核', system: '诊断', pull: '订阅产物',
  tunnel: '隧道', other: '其它',
}

/** 按 manifest 的 group 归类，顺序按 `ACTION_GROUP_ORDER`。 */
function groupActions(list: ActionDef[]): [string, ActionDef[]][] {
  const map = new Map<string, ActionDef[]>()
  for (const a of list) {
    const g = a.group || 'other'
    if (!map.has(g)) map.set(g, [])
    map.get(g)!.push(a)
  }
  const rank = (g: string) => {
    const i = (ACTION_GROUP_ORDER as readonly string[]).indexOf(g)
    return i === -1 ? ACTION_GROUP_ORDER.length : i
  }
  return [...map.entries()].sort((a, b) => rank(a[0]) - rank(b[0]) || a[0].localeCompare(b[0]))
}

/** 一组动作：小标题 + 两列等高卡片（组内 8px / gap-2，组间 16px / space-y-4）。 */
function ActionGroup({ group, list, onRun }:
  { group: string; list: ActionDef[]; onRun: (a: ActionDef) => void }) {
  return (
    <section>
      <div className="mb-2 flex items-center gap-1.5">
        <span className="label">{ACTION_GROUP_LABEL[group] ?? group}</span>
        <span className="text-[10.5px] text-faint">{list.length}</span>
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        {list.map((a) => <ActionRow key={a.id} action={a} onRun={onRun} />)}
      </div>
    </section>
  )
}

/** 一屏铺开的多组动作（"这个内核能做什么"）：组间 16px、组内 8px。 */
function ActionGroups({ list, onRun }:
  { list: ActionDef[]; onRun: (a: ActionDef) => void }) {
  return (
    <div className="space-y-4">
      {groupActions(list).map(([g, rows]) => (
        <ActionGroup key={g} group={g} list={rows} onRun={onRun} />
      ))}
    </div>
  )
}

/** 单个区块里的动作（配置操作 / 其余服务动作 / 日志入口）：不重复小标题，
 *  只保证"两列等高卡片 + 8px 间距"。`single` 给三分栏那种窄卡用。 */
function ActionList({ list, onRun, single }:
  { list: ActionDef[]; onRun: (a: ActionDef) => void; single?: boolean }) {
  return (
    <div className={clsx('grid gap-2', !single && 'sm:grid-cols-2')}>
      {list.map((a) => <ActionRow key={a.id} action={a} onRun={onRun} />)}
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
                          : <span className="text-faint">—</span>}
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
                            <span key={m.kind + m.x} data-keep className="rounded-md border border-danger/30 bg-danger-soft px-1.5 py-0.5 text-[10.5px] font-medium text-danger" title={m.kind === 'proxy' ? '组里引用了不存在的节点名' : m.kind === 'file' ? '声明了 provider 但文件不存在（内核会加载 0 个节点）' : '组里引用了不存在的 provider'}>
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

/* ================================================================== 内核升级
 * 用户原话："我更新内核之后，它会自己去重启，尝试能否重启成功。成功就成功；
 *           如果重启失败，应该有个回退，返回原本的内核版本。可以做到吗？"
 *
 * 能。但**不是**在这里实现的：备份 → 下载 → 校验 sha256 → 配置预检 → 原子替换 →
 * 逐个重启 → 每个都验证 → 失败自动回退并复核，全部是内核侧 `kctl server upgrade`
 * 那一份状态机（hysteria2-core rev 13）。网页这一层只做三件事：
 *   ① 预览（`GET /api/kernels/<project>/upgrade`，透传 `--dry-run`）：当前版本 /
 *      目标版本 / **会重启哪些单元** / 断流预估；
 *   ② 二次确认后 `POST`（admin + 审计）开一个 job，按 700ms 轮询进度；
 *   ③ 完成后按内核给的**五态**画三种颜色：成功 / 已回退 / 回滚失败（原文 + 备份路径）。
 * PCC 不下载二进制、不碰 systemd、不重算状态 —— 内核说 rolled_back 就是 rolled_back。
 */
interface UpgradeUnitRow {
  name: string; unit: string; node: string; kind: string
  state_before: string; state_after: string
  left_untouched: boolean; restarted: boolean
  restart_ms: number | null; verify_ok: boolean | null
  port: number | null; port_listening: boolean | null
  rollback_restarted: boolean
}
interface UpgradeEstimate {
  active_units?: number; units?: number; per_unit_ms?: number
  sequential_ms?: number; mode?: string; note?: string; restart_units?: string[]
}
interface UpgradePlanRow {
  project: string; available: boolean; supported: boolean
  reason: string; needs: string[]; hint?: string
  from_version: string; to_version: string; upgradable: boolean | null
  units: UpgradeUnitRow[]; restart_units: string[]
  estimate: UpgradeEstimate
  verify: { mode?: string; expected_sha256?: string; asset_url?: string; size?: number }
  kernel_code: string; kernel_message: string
}
interface UpgradeHistoryRow {
  ts?: number; from?: string; to?: string; state?: string
  cause?: string; verify?: Record<string, boolean>; backup?: string
  actor?: string
}
interface UpgradeHistoryResp {
  project: string; supported: boolean; reason?: string
  current?: string | null; last?: UpgradeHistoryRow | null
  journal?: string; history: UpgradeHistoryRow[]
}
interface UpgradeJobRow {
  id: string; project: string; state: string; kernel_state: string
  label: string; tone: string; stage: string; pct: number
  stages: { stage: string; pct: number; detail: string }[]
  started_at: number; ended_at: number | null
  message: string; error: string
  from_version: string; to_version: string
  rolled_back: boolean; rollback_verified: boolean
  binary_backup: string; kernel_error: string
  manual_commands: string[]
  units: UpgradeUnitRow[]
  per_node: { name: string; preflight: string; config_ok: boolean | null; reason: string }[]
  result?: { data?: { errors?: string[]; log_tail?: string[]; notes?: string[]; verify?: { mode?: string }; estimate?: UpgradeEstimate } } | null
}

/** 内核 stage（`--progress-file` 里的 stage 字段）→ 中文 */
const UPGRADE_STAGE_LABEL: Record<string, string> = {
  queued: '排队',
  resolve: '解析目标版本',
  download: '下载产物',
  verify: '校验 sha256',
  preflight: '配置预检（新二进制解析每个节点 yaml）',
  backup: '备份旧二进制与单元状态',
  replace: '原子替换二进制',
  reload: 'systemctl daemon-reload',
  restart: '逐个重启单元',
  rollback: '自动回退',
  'dry-run': '只读预演',
  noop: '无需动作',
  ok: '完成',
}

/** 五态 → 语义色。**不重算**：只映射内核 data.code。 */
function upgradeTone(kernelState: string, jobState: string): 'ok' | 'warn' | 'bad' | 'info' | 'neutral' {
  const k = (kernelState || '').toUpperCase()
  if (k === 'OK' || k === 'NOOP') return 'ok'
  if (k === 'ROLLED_BACK') return 'warn'
  if (k === 'ROLLBACK_FAILED' || k === 'PREFLIGHT_FAILED') return 'bad'
  if (jobState === 'running' || jobState === 'queued') return 'info'
  return 'bad'
}

function upgradeStateText(job: UpgradeJobRow): string {
  const k = (job.kernel_state || '').toUpperCase()
  if (k === 'OK') return '升级成功'
  if (k === 'NOOP') return '已是目标版本（什么都没做）'
  if (k === 'PREFLIGHT_FAILED') return '已中止：生产未改动'
  if (k === 'ROLLED_BACK') return '已自动回退到升级前版本'
  if (k === 'ROLLBACK_FAILED') return '回滚失败：需要人工'
  if (job.state === 'error') return '失败'
  return job.label || job.state
}

/** 「更新内核」弹窗：预览 → 确认 → 进度 → 三态结果。全过程一个组件，避免"点了之后没下文"。 */
function KernelUpgradeModal({ open, projectId, currentVersion, onClose, onGotoTerminal, onDone }:
  { open: boolean; projectId: string; currentVersion: string
    onClose: () => void; onGotoTerminal: () => void; onDone: () => void }) {
  const { push } = useToast()
  const [plan, setPlan] = useState<UpgradePlanRow | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const [reinstall, setReinstall] = useState(false)
  const [job, setJob] = useState<UpgradeJobRow | null>(null)
  const [starting, setStarting] = useState(false)
  /** 升级记录：**真源在内核的 upgrade-history.jsonl**，这里只负责画。
   *  用户要的就是这一句："上次更新内核到底怎么了吗？" */
  const [hist, setHist] = useState<UpgradeHistoryResp | null>(null)
  const jobId = job?.id ?? ''
  const running = !!job && ['queued', 'running'].includes(job.state)

  /** 打开就取预览：这一步只读，不会下载/替换/重启（内核侧 --dry-run） */
  useEffect(() => {
    if (!open) return
    let stop = false
    setPlan(null); setErr(''); setJob(null); setReinstall(false)
    setLoading(true)
    api.get<UpgradePlanRow>(`/api/kernels/${projectId}/upgrade`)
      .then((p) => { if (!stop) setPlan(p) })
      .catch((e) => { if (!stop) setErr(e instanceof Error ? e.message : String(e)) })
    setHist(null)
    api.get<UpgradeHistoryResp>(`/api/kernels/${projectId}/upgrade/history`)
      .then((h) => { if (!stop) setHist(h) })
      .catch(() => { /* 历史读不到不影响升级本身 */ })
      .finally(() => { if (!stop) setLoading(false) })
    return () => { stop = true }
  }, [open, projectId])

  /** 轮询任务：进度来自内核写的 --progress-file（stage/pct/detail） */
  useEffect(() => {
    if (!jobId) return
    let stop = false
    let timer: number | undefined
    const tick = async () => {
      if (stop) return
      try {
        const j = await api.get<UpgradeJobRow>(`/api/kernels/${projectId}/upgrade/jobs/${jobId}`)
        setJob(j)
        if (['queued', 'running'].includes(j.state)) {
          timer = window.setTimeout(tick, 700)
        } else {
          onDone()
        }
      } catch (e) {
        if (!stop) setErr(e instanceof Error ? e.message : String(e))
        timer = window.setTimeout(tick, 2500)
      }
    }
    void tick()
    return () => { stop = true; if (timer) window.clearTimeout(timer) }
  }, [jobId, projectId, onDone])

  const begin = async () => {
    setStarting(true)
    setErr('')
    try {
      const r = await api.post<{ job_id: string }>(`/api/kernels/${projectId}/upgrade`, {
        to: 'latest',
        reinstall,
        confirm: 'kernel.upgrade',
      })
      const j = await api.get<UpgradeJobRow>(`/api/kernels/${projectId}/upgrade/jobs/${r.job_id}`)
      setJob(j)
      push('info', '已开始：备份 → 校验 → 预检 → 重启 → 验证（失败会自动回退）')
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      setErr(msg)
      push('err', msg)
    } finally {
      setStarting(false)
    }
  }

  if (!open) return null
  const tone = job ? upgradeTone(job.kernel_state, job.state) : 'info'
  const restartUnits = plan?.restart_units?.length
    ? plan.restart_units
    : (plan?.units ?? []).filter((u) => u.state_before === 'active').map((u) => u.unit || u.name)
  const errors = job?.result?.data?.errors ?? []
  const kernelLog = (job?.result?.data?.log_tail ?? []).slice(-8)

  return (
    <Modal open onClose={running ? () => {} : onClose} width="lg"
      title={<span className="flex items-center gap-2">
        <ArrowUpCircle size={14} className="text-accent" /> 更新内核
        <span data-keep className="text-[11px] font-normal text-faint">备份 → 校验 → 预检 → 重启 → 验证 → 失败自动回退</span>
      </span>}
      footer={running ? (
        <span data-keep className="text-[11px] text-faint">执行中（不可关闭）：内核正在逐个重启单元并验证</span>
      ) : (
        <>
          <button className="btn-outline" onClick={onClose}>关闭</button>
          {plan?.supported && !job && (
            <button className="btn-primary" disabled={starting || loading} onClick={() => { void begin() }}>
              {starting ? <Spinner className="h-3 w-3" /> : <ArrowUpCircle size={13} />}
              {reinstall ? '开始更新（强制重装同版本）' : '开始更新'}
            </button>
          )}
        </>
      )}>
      {err && (
        <div className="tone-bad tone-panel mb-2 rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
          {err}
        </div>
      )}

      {loading && !plan && (
        <div className="flex h-24 items-center justify-center gap-2 text-[12px] text-muted">
          <Spinner /> 正在问内核：当前版本 / 目标版本 / 会重启哪些单元…
        </div>
      )}

      {/* ---- 不支持：如实说清楚"缺什么"，并给回老路的入口 ---- */}
      {plan && !plan.supported && (
        <div className="space-y-3">
          <div className="tone-warn tone-panel rounded-lg border px-3 py-2.5 text-[11.5px] leading-relaxed">
            <div className="mb-1 flex items-center gap-1.5 font-medium">
              <AlertTriangle size={13} /> 在 PCC 里还做不到「一键升级」
            </div>
            <div className="text-muted">{plan.reason || '内核没有声明 server.upgrade 能力'}</div>
          </div>
          {plan.needs?.length > 0 && (
            <div className="rounded-lg border border-line bg-elevated/60 p-3">
              <div className="mb-1.5 text-[11.5px] font-medium text-ink">要补什么才能支持</div>
              <ul className="space-y-1">
                {plan.needs.map((t, i) => (
                  <li key={i} className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-muted">
                    <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-current opacity-60" />
                    <span className="min-w-0 break-words">{t}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <Help what="PCC 不会假装能升：这条弹窗就是内核能力的原样回答。要继续用内核自己的交互菜单，点下面。" />
        </div>
      )}

      {/* ---- 上次升级怎么了（用户最关心的一句话）---- */}
      {hist?.supported && hist.last?.state === 'rolled_back' && (
        <div className="tone-warn tone-panel mb-3 rounded-lg border px-3 py-2.5 text-[11.5px] leading-relaxed">
          <div className="mb-1 flex items-center gap-1.5 font-medium">
            <AlertTriangle size={13} /> 上次升级已自动回退（本次故障由升级导致）
          </div>
          <div className="text-muted">
            {hist.last.from || '?'} → {hist.last.to || '?'}
            {hist.last.cause ? ` · 原因：${hist.last.cause}` : ''}
            {hist.last.backup ? ` · 备份：${hist.last.backup}` : ''}
          </div>
        </div>
      )}

      {/* ---- 升级记录（内核的 JSONL 流水，只读）---- */}
      {hist?.supported && (hist.history?.length ?? 0) > 0 && (
        <div className="mb-3 rounded-lg border border-line bg-elevated/50">
          <div className="flex items-center justify-between border-b border-line px-3 py-1.5">
            <span className="text-[11.5px] font-medium text-ink">升级记录</span>
            <span className="text-[10.5px] text-faint">
              {hist.journal ? hist.journal.split('/').pop() : 'upgrade-history.jsonl'}
            </span>
          </div>
          <div className="max-h-40 divide-y divide-line overflow-auto">
            {hist.history.slice(0, 10).map((h, i) => {
              const st = (h.state || '').toLowerCase()
              const tone = st === 'ok' ? 'text-ok' : st === 'rolled_back' ? 'text-warn' : 'text-danger'
              const label = st === 'ok' ? '成功' : st === 'rolled_back' ? '已回退'
                : st === 'failed' ? '失败' : (h.state || '未知')
              return (
                <div key={i} className="flex items-start gap-2 px-3 py-1.5 text-[11px]">
                  <span className={clsx('shrink-0 font-medium', tone)}>{label}</span>
                  <span className="font-mono text-[10.5px] text-faint">
                    {h.from || '?'}→{h.to || '?'}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-muted" title={h.cause || ''}>
                    {h.cause || '—'}
                  </span>
                  <span className="shrink-0 text-[10px] text-faint">
                    {h.ts ? new Date(h.ts * 1000).toLocaleString() : ''}
                  </span>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {/* ---- 预览（还没开始） ---- */}
      {/* ---- 预览（还没开始） ---- */}
      {plan?.supported && !job && (
        <div className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2">
              <div className="text-[10.5px] text-faint">当前版本</div>
              <div className="font-mono text-[12.5px]">{plan.from_version || currentVersion || '未知'}</div>
            </div>
            <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2">
              <div className="text-[10.5px] text-faint">目标版本</div>
              <div className="font-mono text-[12.5px]">{plan.to_version || '（上游最新）'}</div>
            </div>
            <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2">
              <div className="text-[10.5px] text-faint">能否升级</div>
              <div className="text-[12px]">
                {plan.upgradable === false
                  ? <Badge tone="neutral">已是最新（产物一致）</Badge>
                  : <Badge tone="ok">可升级</Badge>}
              </div>
            </div>
          </div>

          <div className="rounded-lg border border-warn/30 bg-warn-soft/50 p-3">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11.5px] font-medium text-warn">
              <AlertTriangle size={12} /> 会重启这些单元（执行期间它们各有约 1~3 秒断流）
            </div>
            {restartUnits.length === 0 ? (
              <div className="text-[11.5px] text-muted" data-keep>
                没有需要重启的单元（这台机器上没有 active 的 hysteria-server 实例）
              </div>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {restartUnits.map((u) => (
                  <span key={u} className="rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[11px]">{u}</span>
                ))}
              </div>
            )}
            {plan.estimate?.note && (
              <div className="mt-1.5 text-[11px] leading-relaxed text-muted">{plan.estimate.note}</div>
            )}
          </div>

          <div className="rounded-lg border border-line bg-elevated/60 p-3 text-[11.5px] leading-relaxed text-muted">
            <div className="mb-1 font-medium text-ink">会做什么（全在内核侧完成，PCC 不下载不替换）</div>
            <ol className="ml-4 list-decimal space-y-0.5">
              <li>从上游下产物，并与 release 的 sha256 比对（对不上就**中止，生产不动**）</li>
              <li>用**新二进制**把每个节点的 yaml 真解析一遍（有节点解析失败 → 中止，不换）</li>
              <li>备份旧二进制 + 记录所有单元状态（备份路径执行后给你）</li>
              <li>原子替换 → daemon-reload → 逐个重启 active 单元</li>
              <li>每个单元都要 is-active 稳定 1.5s + 端口在听；**任一失败 → 自动换回旧版本并复核**</li>
            </ol>
            <Help what={`校验方式：${plan.verify?.mode === 'local-file' ? '本地产物（无上游 digest 可比对）' : '上游 release digest'} · 停着的实例不会被启动`} />
          </div>

          {plan.upgradable === false && (
            <label className="flex items-start gap-2 rounded-lg border border-line bg-elevated/60 px-3 py-2 text-[11.5px] leading-relaxed">
              <input type="checkbox" className="mt-0.5" checked={reinstall}
                onChange={(e) => setReinstall(e.target.checked)} />
              <span>
                <b>强制重装同版本</b>（<span className="font-mono text-[11px]">--reinstall</span>）：
                <Help what="产物与当前二进制 sha256 相同，默认**不重启**；勾上才会走完整条「替换 + 重启 + 验证」。" />
              </span>
            </label>
          )}
        </div>
      )}

      {/* ---- 执行中 / 结果 ---- */}
      {job && (
        <div className="space-y-3">
          <div className="flex items-center gap-2">
            <Badge tone={tone} dot>{upgradeStateText(job)}</Badge>
            <span className="text-[11px] text-faint">
              {job.state === 'running'
                ? `${UPGRADE_STAGE_LABEL[job.stage] ?? job.stage} · ${job.pct}%`
                : `${job.from_version || '?'} → ${job.to_version || '?'}`}
            </span>
            {running && <Spinner className="h-3 w-3" />}
          </div>
          <Progress value={job.state === 'running' ? job.pct : 100}
            tone={tone === 'ok' ? 'ok' : tone === 'warn' ? 'warn' : tone === 'bad' ? 'bad' : 'accent'} />

          {running && (
            <div className="max-h-40 space-y-0.5 overflow-auto rounded-lg border border-line bg-elevated/40 p-2 font-mono text-[10.5px] text-muted">
              {job.stages.slice(-14).map((s, i) => (
                <div key={i} className="truncate">
                  <span className="text-faint">[{String(s.pct).padStart(3, ' ')}%]</span>{' '}
                  <span className="text-ink">{UPGRADE_STAGE_LABEL[s.stage] ?? s.stage}</span>
                  {s.detail ? ` — ${s.detail}` : ''}
                </div>
              ))}
            </div>
          )}

          {job.message && (
            <div className={clsx('rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed',
              tone === 'ok' ? 'border-ok/30 bg-ok-soft/40 text-ink'
                : tone === 'warn' ? 'border-warn/30 bg-warn-soft/50 text-ink'
                  : 'border-danger/30 bg-danger-soft/40 text-ink')}>
              {job.message}
            </div>
          )}

          {/* 三态各自的"现场"：成功给版本+备份；已回退给内核原文+备份；回滚失败给命令 */}
          {!running && job.units?.length > 0 && (
            <div className="overflow-hidden rounded-lg border border-line">
              <table className="w-full text-[11px]">
                <thead className="bg-elevated/60 text-faint">
                  <tr>
                    <th className="px-2 py-1 text-left font-medium">单元</th>
                    <th className="px-2 py-1 text-left font-medium">升级前</th>
                    <th className="px-2 py-1 text-left font-medium">现在</th>
                    <th className="px-2 py-1 text-left font-medium">重启</th>
                    <th className="px-2 py-1 text-left font-medium">验证</th>
                  </tr>
                </thead>
                <tbody>
                  {job.units.map((u) => (
                    <tr key={u.unit || u.name} className="border-t border-line">
                      <td className="px-2 py-1 font-mono">{u.name}</td>
                      <td className="px-2 py-1">{u.state_before || '—'}</td>
                      <td className="px-2 py-1">{u.state_after || '—'}</td>
                      <td className="px-2 py-1">
                        {u.left_untouched ? <span className="text-faint">未动（本来停着）</span>
                          : u.restarted
                            ? <span>{u.restart_ms != null ? `${u.restart_ms}ms` : '已重启'}</span>
                            : <span className="text-faint">—</span>}
                      </td>
                      <td className="px-2 py-1">
                        {u.verify_ok === true ? <Badge tone="ok">通过</Badge>
                          : u.verify_ok === false ? <Badge tone="bad">失败</Badge>
                            : <span className="text-faint">—</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {job.binary_backup && (
            <div className="flex items-center gap-2 text-[11px] text-muted">
              <Archive size={12} className="shrink-0" />
              <span className="min-w-0 flex-1 truncate font-mono">{job.binary_backup}</span>
              <CopyButton text={job.binary_backup} label="复制备份路径" />
            </div>
          )}

          {job.rolled_back && (
            <div className="rounded-lg border border-warn/30 bg-warn-soft/40 p-3 text-[11.5px] leading-relaxed">
              <div className="mb-1 font-medium text-warn">
                已回退：{job.rollback_verified ? '单元复核回到升级前状态' : '但复核未通过'}
              </div>
              <div className="text-muted">
                旧版本已换回 <span className="font-mono">{job.from_version || '（升级前版本）'}</span>；
                备份在 <span className="font-mono text-[10.5px]" data-keep>{job.binary_backup || '（见内核输出）'}</span>，
                同目录还有 <span className="font-mono text-[10.5px]">restore.sh</span> 可手工再执行一次。
              </div>
            </div>
          )}

          {job.kernel_error && (
            <div className="rounded-lg border border-line bg-elevated/60 p-2">
              <div className="mb-1 flex items-center justify-between">
                <span className="text-[11px] font-medium text-ink">内核原文（journalctl）</span>
                <CopyButton text={job.kernel_error} label="复制" />
              </div>
              <pre className="max-h-32 overflow-auto whitespace-pre-wrap font-mono text-[10.5px] text-muted">{job.kernel_error}</pre>
            </div>
          )}

          {errors.length > 0 && (
            <ul className="space-y-0.5 rounded-lg border border-line bg-elevated/40 p-2 text-[11px] leading-relaxed text-muted">
              {errors.slice(0, 8).map((t, i) => <li key={i} className="break-words">· {t}</li>)}
            </ul>
          )}

          {job.manual_commands?.length > 0 && (
            <div className="rounded-lg border border-danger/30 bg-danger-soft/30 p-2">
              <div className="mb-1 flex items-center justify-between">
                <span className="text-[11px] font-medium text-danger">手工恢复命令（可直接粘贴）</span>
                <CopyButton text={job.manual_commands.join('\n')} label="全部复制" />
              </div>
              <pre className="max-h-40 overflow-auto whitespace-pre-wrap font-mono text-[10.5px] text-ink">{job.manual_commands.join('\n')}</pre>
            </div>
          )}

          {kernelLog.length > 0 && !job.kernel_error && (
            <pre className="max-h-28 overflow-auto rounded-lg border border-line bg-elevated/40 p-2 font-mono text-[10.5px] text-muted">{kernelLog.join('\n')}</pre>
          )}
        </div>
      )}
    </Modal>
  )
}
