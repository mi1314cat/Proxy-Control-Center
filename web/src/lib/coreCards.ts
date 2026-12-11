/** 「内核管理」页与「安装缺失」面板的**唯一**一份卡模型。
 *
 *  为什么抽成无依赖的纯 TS 模块（和 `consoleNav.ts` / `hy2Egress.ts` 同一个理由）：
 *  用户报告过两个都由"前端自己过滤"造成的 bug——
 *    1. 内核少 → 页面看着空：HY2 那张卡以前是 `installed ? 渲染 : null`，
 *       未安装时**整张卡消失**，四个内核只剩三个（甚至看起来一个都没有）。
 *    2. 「安装缺失」里看不到缺失项：面板的 `MANAGED` 只写死三个内核，
 *       HY2 从来不在里面；三个都装好时列表为空但只有一句"没有缺失的内核"，
 *       用户无法判断"是都装好了"还是"这里不显示"。
 *
 *  所以规则写在这个模块里，页面只负责画：**四个内核永远都在**，
 *  每张卡都给出「已安装 / 未安装」+ 入口（进入工作区 / 安装），
 *  全部已安装时给一句明确的话，而不是留白。
 *
 *  没有任何 React / DOM 依赖 → 测试可以直接用 node import 它跑真值断言
 *  （`tests/test_core_cards.py`）。
 */
import type { CoreCategory, CoreState, Role } from './api'

/** 四个内核的固定顺序（与 README / 导航一致，不随"装没装"变化）。 */
export const KERNEL_ORDER = ['xray', 'mihomo', 'sing-box', 'hysteria2'] as const
export type KernelId = (typeof KERNEL_ORDER)[number]

/** 组件分类的三个值 = 界面上分开的三块（稳定契约，与后端同值）。
 *
 *  用户原话（2026-12-11）：「这个内核指的是我们的主要的代理内核。那些服务应该叫
 *  共享服务。Argo 也是单独的功能，我想要用的时候我才会用。」
 *  所以："内核"只指四个代理内核；share-service 叫**共享服务**；Argo 叫**隧道**。
 *  `category` 由后端 `/api/cores` 每行显式给出，前端**不按 project_id 猜**。 */
export const CORE_CATEGORIES: readonly CoreCategory[] = ['kernel', 'service', 'tunnel']

/** category → 中文标签（内核 / 共享服务 / 隧道）。与后端 `category_label` 同口径。 */
export const CATEGORY_LABELS: Record<CoreCategory, string> = {
  kernel: '内核',
  service: '共享服务',
  tunnel: '隧道',
}

/** 一行（或一个项目）的 category。
 *
 *  首选后端给的 `category`；只有老接口没带这个字段时才按已知 id 兜底
 *  （四个内核 / argo / share-service），**不引入第二套事实**。 */
export function categoryOf(
  row: { category?: string | null; project_id?: string | null } | null | undefined,
): CoreCategory {
  const raw = String(row?.category ?? '').trim().toLowerCase()
  if ((CORE_CATEGORIES as readonly string[]).includes(raw)) return raw as CoreCategory
  const pid = String(row?.project_id ?? '').trim()
  if (pid === 'argo') return 'tunnel'
  if (pid === 'share-service') return 'service'
  return 'kernel'
}

/** 四内核的显示名 —— **唯一真源**（Xray / Mihomo / Sing-box / Hysteria2）。
 *
 *  为什么放在这里：这个模块没有任何 React / 运行时依赖，`tests/test_core_cards.py`
 *  可以用 node 直接 import 它做真值断言；`api.KERNEL_LABEL` 从这份 re-export，
 *  页面里不会再出现"Xray / Mihomo / 这个内核"三种叫法混用。
 *
 *  用户口径（2026-12-08 二次确认）：一律写**全名**，不再用 X / M / SB / HY2 缩写；
 *  也不写"这个内核"。**内部标识一律不变**（project_id `sing-box`、路由 `/cores/<id>`、
 *  安装目录、单元名）—— 改的只是"给人看的那一层"。
 *
 *  大小写：Xray / Mihomo / Hysteria2 按官方首字母大写；sing-box 官方是全小写，
 *  这里跟随本项目既有的用户可见文案写成 `Sing-box`（`pages/Cores.tsx` 的说明段
 *  一直这么写）。要改成全小写只需动下面一行 + 后端 `readers.KERNEL_LABEL` 一处。
 */
export const KERNEL_NAMES: Record<string, string> = {
  xray: 'Xray',
  mihomo: 'Mihomo',
  'sing-box': 'Sing-box',
  hysteria2: 'Hysteria2',
}

/** 内核产品名：显示名本身已经是全名，这里保留同一个对象（旧调用方仍可用）。 */
export const KERNEL_PRODUCT: Record<string, string> = KERNEL_NAMES

/** 全名 = 显示名（以前是 `短名（全名）` 两层，现在名就是全名，不再拼括号）。
 *  保留这个函数是因为调用点（如 `NodeRun` 的 tooltip）只关心"给一句完整名字"。 */
export function kernelFullName(kernel: string): string {
  return KERNEL_NAMES[kernel] ?? kernel
}

/** 卡片上「入口」只有两种：能进工作区，或只能去装。 */
export type CoreEntry = 'workspace' | 'install'

export interface CoreCard {
  /** 内核 id（= 项目 id，路由 `/cores/<id>` 用它） */
  id: string
  name: string
  /** 组件分类：内核卡恒为 `kernel`（页面按它过滤，"内核区"只有这四张）。
   *  共享服务 / 隧道**不是** CoreCard，各自有独立区块（见 SharedServiceBlock /
   *  TunnelBlock），所以它们不会出现在内核区里。 */
  category: CoreCategory
  installed: boolean
  /** 卡片上「内核版本」显示的那个值 = `shortVersion(engine_version) || project_version`。
   *
   *  **口径统一（用户/审阅提过两次）**：四个内核的「内核版本」一律取**内核二进制**的版本；
   *  项目自己的版本（xray-browser-dialer 的 `2.8.17`、mihomo 的提交哈希 `52f8a1b…`）
   *  单独用 `projectVersion` 显示，两条信息不混在一个格里。
   *  这样 HY2 客户端也能显示 `v2.12.3`（它只有 `engine_version`，没有项目版本）。 */
  version: string
  /** 内核二进制版本（原样，`/usr/local/bin/hysteria version` 这类来源） */
  engineVersion: string
  /** 内核项目自身版本（原样；HY2 客户端通常为空） */
  projectVersion: string
  /** systemd 服务状态原文（active / inactive / failed / n/a …） */
  serviceStatus: string
  /** 服务单元名（HY2 客户端是 hysteria-client.service） */
  unit: string
  /** 开机自启：true / false / null(=这台机器判不了，别猜) */
  enabled: boolean | null
  /** 是否正在跑（active/running/enabled 视为在跑） */
  running: boolean
  nodeCount: number
  /** 入口：装了 → 进工作区；没装 → 去安装（即便没有装的动作也仍然给"安装"入口） */
  entry: CoreEntry
  /** 一句话状态（给人看的，不是给程序看的） */
  stateLabel: string
  /** 局域网接入（后端 `/api/cores` 的 `listen` 字段；目前只有 HY2 客户端上报）：
   *  `socks5=127.0.0.1:26542;http=…` */
  listen: string
  /** 局域网接入的**解析结果**（四核同一套解析，不是 HY2 专用） */
  listenRows: ListenRow[]
  /** 这个内核对外的节点协议集合（`/api/cores` 的 `protocols`，可能是空 = 判不了） */
  protocols: string[]
  /** 这个内核只有一种协议（内核本性，与装没装无关） */
  singleProtocol: boolean
  /** 这个内核有客户端订阅/节点导入能力 */
  clientSubscription: boolean
  /** 语义徽标（**数据驱动**：谁能显示就显示，不按 kernel 名字特判样式） */
  badges: CoreBadge[]
  /** 后端 `readers.health_state()` 的四态：ok / failed / half_installed / unknown。
   *
   *  为什么卡片需要它：`installed` 只回答"进不进工作区"，回答不了"这套安装是不是
   *  完整"。RN 2026-12-07 的事故就是卸载把内核二进制删了、单元还挂着 failed，
   *  `installed` 仍为真，卡片继续显示"已安装 · 未运行"——用户看不出要清理残留。 */
  stateHealth: HealthState
  /** health 为什么是这个值（后端原样；空的 = 正常，无需解释） */
  healthReason: string
  /** 需要用户处理（failed / half_installed）→ 卡片飘红并给「清理残留 / 重新安装」 */
  needsAttention: boolean
}

export type HealthState = 'ok' | 'failed' | 'half_installed' | 'unknown'

/** 后端给的任何脏值都归到 unknown（**不猜**）。 */
export function parseHealth(raw: string | null | undefined): HealthState {
  const v = String(raw ?? '').trim().toLowerCase()
  return v === 'ok' || v === 'failed' || v === 'half_installed' ? v : 'unknown'
}

/** 卡片上的「状态」徽标文案：failed / half_installed 必须直说，不能写"运行中"。 */
export function healthLabel(h: HealthState, running: boolean): string {
  if (h === 'failed') return '启动失败'
  if (h === 'half_installed') return '半安装（需清理）'
  return running ? '运行中' : '已停止'
}

/** 徽标色调：ok→ok / failed→bad / half_installed→bad / unknown→muted。 */
export function healthTone(h: HealthState): 'ok' | 'bad' | 'neutral' {
  if (h === 'failed' || h === 'half_installed') return 'bad'
  if (h === 'ok') return 'ok'
  return 'neutral'
}

/** 「上次操作没做完」横幅的文案（纯函数，测试直接断言）。
 *
 *  用户要求原话：「页面显示"上次操作（卸载 xray）未完成，控制台已断开"」。
 *  会话还在跑（用户只是刷新了页面）时说"控制台已断开"是不准确的，所以分两句；
 *  但**都不再说"运行中"**——refresh 之后只认 DB 里的 in_progress/结局。 */
export function unfinishedBanner(run: {
  title?: string | null; actionId?: string | null; state: string
  running?: boolean; startedAt?: number | null
}): { title: string; detail: string; tone: 'bad' | 'warn' } {
  const name = String(run.title || run.actionId || '操作').trim() || '操作'
  const when = run.startedAt
    ? new Date(Number(run.startedAt) * 1000).toLocaleString()
    : ''
  if (run.state === 'interrupted') {
    return {
      tone: 'bad',
      title: `上次操作（${name}）未完成，控制台已断开`,
      detail: when ? `开始于 ${when}。控制台会话已经结束，但这套内核的状态需要你确认`
        : '控制台会话已经结束，但这套内核的状态需要你确认',
    }
  }
  if (run.state === 'failed') {
    return {
      tone: 'warn',
      title: `上次操作（${name}）执行失败`,
      detail: when ? `开始于 ${when}。可以重新执行，或先清理残留` : '可以重新执行，或先清理残留',
    }
  }
  return {
    tone: 'warn',
    title: `操作（${name}）仍在进行中`,
    detail: run.running
      ? '服务端控制台还在跑；刷新页面后它不会自动结束，可以回控制台继续看'
      : '会话状态未知，建议「查看当前状态」后再决定',
  }
}

/** 卡片上的**语义徽标**：不是样式分支，是「这个内核是什么」的事实。
 *
 *  用户要求："目标是一套卡片模板，HY2 只多『单协议 / 无客户端订阅』这类语义徽标
 *  （且其它内核若也有类似特性也应能显示）"。
 *
 *  所以徽标由 `coreBadges()` 从**内核天性**（`KERNEL_TRAITS`）+ 数据算出来，
 *  页面只负责 `c.badges.map(...)`。任何内核只要特性成立就显示同一枚徽标 ——
 *  `Cores.tsx` 里不再有 `c.id === 'hysteria2' && <Badge>…` 这种写法（有测试钉住）。
 */
export interface CoreBadge {
  /** 稳定的 id（测试与埋点用，不要用它判样式） */
  id: 'single-protocol' | 'no-client-subscription'
  label: string
  title: string
  tone: 'accent' | 'info' | 'neutral'
}

/** 内核天性（不是"这台机器现在怎么样"，而是"这个内核本身是什么"）。 */
export interface KernelTraits {
  /** 只有一种协议（Hysteria2 的协议就是它自己） */
  singleProtocol: boolean
  /** 有客户端订阅 / 节点导入能力 */
  clientSubscription: boolean
}

/** 四内核的天性表。任何一条为真，卡片上就出现对应徽标 —— 与内核名无关。 */
export const KERNEL_TRAITS: Record<string, KernelTraits> = {
  xray: { singleProtocol: false, clientSubscription: true },
  mihomo: { singleProtocol: false, clientSubscription: true },
  'sing-box': { singleProtocol: false, clientSubscription: true },
  hysteria2: { singleProtocol: true, clientSubscription: false },
}

/** 内核 → 语义徽标（纯函数：同一份模板，四核都能显示同一枚徽标）。 */
export function coreBadges(traits: KernelTraits | undefined | null): CoreBadge[] {
  const t = traits ?? { singleProtocol: false, clientSubscription: true }
  const out: CoreBadge[] = []
  if (t.singleProtocol) {
    out.push({
      id: 'single-protocol', label: '单协议', tone: 'accent',
      title: '单协议内核：一个协议走天下，不需要在多个协议之间选',
    })
  }
  if (!t.clientSubscription) {
    out.push({
      id: 'no-client-subscription', label: '无客户端订阅', tone: 'neutral',
      title: '没有客户端订阅/节点导入：节点在它自己的工作区里维护',
    })
  }
  return out
}

/** 卡片正文的**字段顺序**（四核完全一致；页面按它画，测试按它断言）。
 *
 *  用户反馈："Hysteria2 的样式和其它内核不一致" —— 根因是页面里按 kernel 名字
 *  换标签/换单位/加独占段落。字段集合写在这里之后，四张卡不可能再长得不一样。
 */
export const CORE_CARD_FIELDS = [
  'role', 'version', 'installed', 'service', 'enabled', 'nodes', 'lan',
] as const
export type CoreCardField = (typeof CORE_CARD_FIELDS)[number]

/** 字段 → 中文标签（页面与测试共用，避免两边各写一份）。 */
export const CORE_CARD_LABELS: Record<CoreCardField, string> = {
  role: '角色',
  version: '内核版本',
  installed: '安装状态',
  service: '服务状态',
  enabled: '开机自启',
  nodes: '节点',
  lan: '局域网接入',
}

/** 「这行有多可信」：同一内核出现多行时用来挑出一行。
 *
 *  为什么需要它：`GET /api/cores` 返回的是**库里所有 host** 的行
 *  （`ORDER BY host_id, project_id, role`，见 `server/pcc/api_system.py`），
 *  而本页只画本机。旧版二号机 / 历史 host（`selfhost.merge_legacy_hosts()` 只在
 *  扫描**之后**才合并）留下的行，其 `engine_version/project_version` 往往是空的 ——
 *  一旦它按 host_id 排序先到，卡片就会显示某个离线主机的空行：
 *  「内核版本」空、安装状态也不对。 */
function rowScore(c: CoreState): number {
  const apiVersion = String((c as { version?: string | null }).version ?? '').trim()
  let s = 0
  if (c.installed) s += 4
  if (shortVersion(c.engine_version)) s += 2
  else if (apiVersion) s += 1
  return s
}

/** 把后端 `/api/cores` 的行按**当前角色**索引成 `{内核id: 行}`。
 *  没有对应行的内核不在 map 里 —— 调用方必须用 `buildCoreCards` 拿到四个。
 *
 *  同一内核重复行（多主机 / 历史 host）时的挑法，**由好到差**：
 *    1. `hostId`（本机）的行优先 —— 与「内核管理只看本机」的口径一致；
 *    2. 都有数据时，`installed` + 有版本号的那行优先（`rowScore`）；
 *    3. 仍然打平就用先到的。
 */
export function indexCores(cores: CoreState[] | null | undefined, role: Role,
                           hostId?: string | null): Map<string, CoreState> {
  const m = new Map<string, CoreState>()
  const host = String(hostId ?? '').trim()
  for (const c of cores ?? []) {
    if (!c || c.role !== role) continue
    const prev = m.get(c.project_id)
    if (!prev) { m.set(c.project_id, c); continue }
    if (host) {
      const prevLocal = prev.host_id === host
      const curLocal = c.host_id === host
      if (prevLocal !== curLocal) {
        if (curLocal) m.set(c.project_id, c)
        continue
      }
    }
    if (rowScore(c) > rowScore(prev)) m.set(c.project_id, c)
  }
  return m
}

function runningOf(status: string): boolean {
  return ['active', 'running', 'enabled'].includes((status || '').toLowerCase())
}

/** 从 `hysteria version` / `xray version` 这类输出里取出版本号本身。
 *
 *  真实样本（CC 上取的）：
 *    * `"v2.12.3"`                                                → `v2.12.3`
 *    * `"1.19.34"`                                                → `1.19.34`
 *    * `"Xray 26.3.27 (Xray, Penetrates Everything.) d2758a0 …"`  → `26.3.27`
 *  取不到就原样返回（**不编造版本号**）。
 */
export function shortVersion(raw: string | null | undefined): string {
  const s = String(raw ?? '').trim()
  if (!s) return ''
  // 前缀 `v` 统一去掉：`hysteria version` 输出 `v2.12.3`，而 mihomo/sing-box/xray
  // 的输出是不带 v 的数字 —— 同一列里一半带 v 一半不带，就是"样式不一致"。
  const m = s.match(/v?(\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.\-]+)?)/)
  return m ? m[1] : s
}

/** 这台主机需不需要清点一次？
 *
 *  为什么必须有这个判断：`GET /api/cores` 读的是**数据库快照**，不是实时探测。
 *  只有 `POST /api/hosts/{id}/scan` 会刷新它。所以页面进来不扫一次的话，用户看到的
 *  永远是上次的旧状态 —— 这正是"HY2 明明装了却显示未安装"在真机上一直不变的原因
 *  （探测修好了，但没人触发清点）。`maxAgeSec` 内扫过就不再重复扫，避免反复进出页面打爆。
 */
export function needsScan(lastScanAt: number | null | undefined,
                          nowMs: number = Date.now(),
                          maxAgeSec = 120): boolean {
  if (!lastScanAt || !Number.isFinite(lastScanAt)) return true
  const ageSec = nowMs / 1000 - Number(lastScanAt)
  if (!Number.isFinite(ageSec)) return true
  return ageSec > maxAgeSec || ageSec < 0
}

/** 页面加载时要不要真的去清点一次？
 *
 *  `needsScan()` 只看快照年龄，会带来一个可观察性问题：如果快照恰好很新（比如
 *  别处刚扫过），用户"进入页面"时它就不扫了 —— 看起来就像"自动清点"没生效。
 *  所以再叠一层**会话节流**：本浏览器会话 N 秒内自己扫过一次就跳过，否则照扫。
 *  结果：同一会话里第一次进页面一定扫一次；来回切页面不会反复打探。
 *
 *  @param lastScanAt  主机快照时间（`hosts.last_scan_at`，秒）
 *  @param lastAutoMs  本次会话上次自动清点的时间（毫秒，来自 sessionStorage）
 */
export function shouldAutoScan(lastScanAt: number | null | undefined,
                               lastAutoMs: number | null | undefined,
                               nowMs: number = Date.now(),
                               maxAgeSec = 120): boolean {
  const marked = Number.isFinite(lastAutoMs) && Number(lastAutoMs) > 0
  // 本会话刚扫过 → 不打第二轮探测
  if (marked && nowMs - Number(lastAutoMs) < maxAgeSec * 1000) return false
  // 本会话还没扫过 → **一定扫一次**（"进页面自动清点"必须能被用户看见）
  if (!marked) return true
  // 本会话扫过但已经超过 maxAge → 按快照年龄决定
  return needsScan(lastScanAt, nowMs, maxAgeSec)
}

/** 按分类取出**本机、本角色**的行（每项目一行，口径与 `indexCores` 一致）。
 *
 *  内核页只画 category=kernel 的四张卡；共享服务 / 隧道各自一块，都用这个函数取行，
 *  于是"隧道未安装不占内核区空间"是数据层保证的，不靠页面里写 if。
 */
export function rowsOfCategory(
  cores: CoreState[] | null | undefined,
  category: CoreCategory,
  role: Role,
  hostId?: string | null,
): CoreState[] {
  const rows = Array.from(indexCores(cores, role, hostId).values())
    .filter((c) => categoryOf(c as { category?: string; project_id?: string }) === category)
  return rows.sort((a, b) => {
    const ai = (KERNEL_ORDER as readonly string[]).indexOf(a.project_id)
    const bi = (KERNEL_ORDER as readonly string[]).indexOf(b.project_id)
    if (ai !== bi) return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi)
    return a.project_id.localeCompare(b.project_id)
  })
}

/** 按分类数本机组件：`{category: {total, installed, running}}`。
 *
 *  仪表盘统计卡要「内核 4 / 共享服务 1 / 隧道 1」分开写。后端的 `core_counts`
 *  是**首选**（total 来自清单，没扫描也不会变 0）；这个纯函数只是老接口的兜底，
 *  以及给测试一个可直接跑的真值实现。 */
export function categoryCounts(
  cores: CoreState[] | null | undefined,
  role: Role,
  hostId?: string | null,
): Record<CoreCategory, { total: number; installed: number; running: number }> {
  const out = {
    kernel: { total: 0, installed: 0, running: 0 },
    service: { total: 0, installed: 0, running: 0 },
    tunnel: { total: 0, installed: 0, running: 0 },
  }
  for (const cat of CORE_CATEGORIES) {
    const rows = rowsOfCategory(cores, cat, role, hostId)
    out[cat].total = rows.length
    out[cat].installed = rows.filter((r) => Boolean(r.installed)).length
    out[cat].running = rows.filter(
      (r) => Boolean(r.installed) && ['active', 'running', 'enabled']
        .includes(String(r.service_status ?? '').toLowerCase())).length
  }
  // 内核总数是**固定的四**：即使一行都没扫到（新机器），统计卡也写"内核 4"。
  out.kernel.total = Math.max(out.kernel.total, KERNEL_ORDER.length)
  return out
}

/** **四个内核永远都在**：没有探测行的内核按"未安装"渲染，而不是被过滤掉。 */
export function buildCoreCards(
  cores: CoreState[] | null | undefined,
  role: Role,
  opts: { versionFallback?: boolean; traits?: Record<string, KernelTraits>
          /** 本机 host_id：同一内核有多行时优先用它（离开它就可能画到别的主机的行） */
          hostId?: string | null } = {},
): CoreCard[] {
  const byKernel = indexCores(cores, role, opts.hostId)
  const traitsOf = (id: string): KernelTraits =>
    (opts.traits ?? KERNEL_TRAITS)[id] ?? { singleProtocol: false, clientSubscription: true }
  return KERNEL_ORDER.map((id) => {
    const core = byKernel.get(id)
    const installed = Boolean(core?.installed)
    const traits = traitsOf(id)
    const listen = core?.listen || ''
    const serviceStatus = core?.service_status ?? ''
    const engineVersion = core?.engine_version || ''
    const projectVersion = core?.project_version || ''
    // 后端 `_core_public()` 已经替前端算好了一份 `version`
    // （`short_version(engine_version or project_version)`，
    //  见 `server/pcc/api_system.py` 的 `_core_public`）。它必须参与兜底：
    // 以前只读 `engine_version`，行里只有 project_version（或引擎版本探测失败、
    // 只回了预算好的 version）时卡片就整格空白 —— 接口明明有值，页面却看不见。
    const apiVersion = String((core as { version?: string | null } | undefined)?.version ?? '')
    // 口径：内核版本 = 二进制版本（短化后）；没有二进制版本才退回项目版本
    const version = opts.versionFallback === false
      ? (shortVersion(apiVersion) || shortVersion(projectVersion))
      : (shortVersion(engineVersion) || shortVersion(apiVersion) || shortVersion(projectVersion))
    const enabled = core?.enabled === undefined ? null : core.enabled
    const stateHealth = parseHealth((core as { state_health?: string | null } | undefined)?.state_health)
    const healthReason = String((core as { health_reason?: string | null } | undefined)?.health_reason ?? '')
    const needsAttention = stateHealth === 'failed' || stateHealth === 'half_installed'
    return {
      id,
      name: KERNEL_NAMES[id] ?? id,
      category: categoryOf({ category: core?.category, project_id: id }),
      installed,
      version,
      engineVersion,
      projectVersion,
      serviceStatus,
      unit: core?.unit || core?.service_name || '',
      enabled,
      running: installed && runningOf(serviceStatus),
      nodeCount: core?.node_count ?? 0,
      entry: installed ? 'workspace' : 'install',
      // 半安装/失败时**不许**再写"已安装 · 运行中"：这正是用户看不出"删到一半"的根因。
      stateLabel: needsAttention
        ? (stateHealth === 'failed' ? '异常（服务启动失败）' : '半安装（需要清理残留）')
        : (installed
          ? (runningOf(serviceStatus) ? '已安装 · 运行中' : '已安装 · 未运行')
          : '未安装'),
      listen,
      // 局域网接入的解析对**四个内核**都用同一份实现（HY2 是目前唯一上报的内核）
      listenRows: parseListen(listen),
      protocols: parseProtocols(core?.protocols),
      singleProtocol: traits.singleProtocol,
      clientSubscription: traits.clientSubscription,
      badges: coreBadges(traits),
      stateHealth,
      healthReason,
      needsAttention,
    }
  }) as CoreCard[]
}

/** 「安装缺失」= 未安装的那几个。**永远返回数组**，不返回 undefined。 */
export function missingCores(cards: CoreCard[]): CoreCard[] {
  return (cards ?? []).filter((c) => !c.installed)
}

/** 全部已安装？—— 用来决定显示"全部已安装"还是"缺少 N 个"。 */
export function allInstalled(cards: CoreCard[]): boolean {
  if (!Array.isArray(cards) || cards.length === 0) return false
  return cards.every((c) => c.installed)
}

/** 安装面板标题右侧那句**必须存在**的话（以前这里是空白/含糊的）。
 *  - 全装好 → "全部已安装"（并说清楚是这四个）
 *  - 有缺的 → "缺少 N 个：A、B"
 */
export function installSummary(cards: CoreCard[]): string {
  const list = cards ?? []
  if (allInstalled(list)) {
    const names = list.map((c) => c.name).join(' / ')
    return `全部已安装（${names}）`
  }
  if (list.length === 0) return '没有可安装的内核'
  const miss = missingCores(list)
  if (miss.length === 0) return '全部已安装'
  return `缺少 ${miss.length} 个内核：${miss.map((c) => c.name).join('、')}`
}

/** `/api/cores` 的 `protocols` 可能是数组、逗号串或 null：统一成数组（判不了就是空）。 */
export function parseProtocols(raw: string[] | string | null | undefined): string[] {
  if (Array.isArray(raw)) return raw.map((p) => String(p).trim()).filter(Boolean)
  const text = String(raw ?? '').trim()
  if (!text) return []
  return text.split(/[,;\s]+/).map((p) => p.trim()).filter(Boolean)
}

/** HY2 客户端的「局域网接入」：把 `socks5=127.0.0.1:26542;http=…` 解析成可渲染的行。
 *
 *  解析口径与后端 `readers._hy2_client_listen()` 同源：`;` 分隔条目、`=` 分左右。
 *  解析不了的条目直接丢掉（宁可少一行，也不显示一行假端口）。
 */
export interface ListenRow {
  /** socks5 | http（原样保留大小写，展示时再统一） */
  kind: string
  /** host:port 原样 */
  address: string
  host: string
  port: number | null
}

export function parseListen(listen: string | null | undefined): ListenRow[] {
  const out: ListenRow[] = []
  for (const part of String(listen ?? '').split(';')) {
    const s = part.trim()
    if (!s || !s.includes('=')) continue
    const i = s.indexOf('=')
    const kind = s.slice(0, i).trim()
    const address = s.slice(i + 1).trim()
    if (!kind || !address) continue
    const p = address.lastIndexOf(':')
    const host = p >= 0 ? address.slice(0, p) : ''
    const portText = p >= 0 ? address.slice(p + 1) : ''
    const port = /^\d+$/.test(portText) ? Number(portText) : null
    out.push({ kind, address, host, port })
  }
  return out
}

/** 旧名（兼容）：解析口径与内核无关，`parseListen` 才是本名。
 *  HY2 是**目前唯一**上报 `listen` 的内核，但实现对四个内核通用。 */
export const parseHy2ClientListen = parseListen

/** 「局域网接入」一行的可读文案：`SOCKS5 127.0.0.1:26542`。 */
export function listenRowLabel(row: ListenRow): string {
  return `${(row.kind || '').toUpperCase()} ${row.address}`
}

/** 把监听地址换成"局域网内其它设备该填的地址"：监听在 127.0.0.1 时提醒只本机可用。 */
export function lanShareHint(rows: ListenRow[]): string {
  if (!rows.length) return '配置里没有读到 socks5 / http 监听端口。'
  const localOnly = rows.every((r) => r.host === '127.0.0.1' || r.host === '::1' || r.host === '')
  return localOnly
    ? '只监听本机（127.0.0.1）：只有这台机器上的软件能用这些端口；局域网其它设备连不上。'
    : '监听在非回环地址上：同一局域网内的设备可以用这台机器的地址 + 上面端口。'
}
