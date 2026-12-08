/** 中继三步向导（「中继与分流」Tab 的主体）。
 *
 *  用户原话："中继这个功能我不知道怎么用，需要三台服务器吗？希望能在 Web 界面上直观使用。"
 *
 *  所以这里按**三步**组织，顺序就是内核做事的顺序，一步都不能跳：
 *    1. 中继服务端 —— 中继客户端连哪台 HY2、用什么认证/SNI（**可直接编辑**，写 relay-server.conf）
 *    2. 映射表     —— 列已有映射，加/删一行，旁边可「探测可达性」
 *    3. 应用       —— 一键下发（生成配置 → 写单元 → 重启 → 确认 active；失败自动回滚）
 *
 *  三条铁律（与后端/内核的分工一致）：
 *    * 所有写动作**只透传 kctl**（`server relay mapping add|remove` / `server relay apply`），
 *      页面自己不写文件、不碰 systemd；
 *    * 加/删映射**不重启**，只有「应用」会重启 —— 界面上必须一眼看出来；
 *    * 做不到的事就说做不到：能力缺失（老 kctl）就置灰按钮 + 显示后端给的原因，
 *      不让人点了才吃一个 409。
 *
 *  文案口径：每个字段都带 `<Help>`，内容转写自内核 `docs/FEATURES.zh.md` §3.14 / §3.15，
 *  并标出章节号 —— 页面里没有一句话是 PCC 自己编的。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle, ArrowRight, ArrowRightLeft, Check, Copy, Download, Info, Lightbulb,
  Plus, RefreshCw, Trash2, Wand2, Zap,
} from 'lucide-react'
import clsx from 'clsx'
import { api, ApiError } from '../lib/api'
import {
  RELAY_REACH_OPTIONS, parseRelayTarget, planRelayScenario, scenarioSummary,
  type RelayReach, type RelayScenarioPlan, type RelayTargetAuth,
} from '../lib/hy2RelayScenario'
import { copyHint, copyText as copyToClipboard } from '../lib/clipboard'
import {
  Badge, Card, CardHeader, EmptyState, Field, Help, Modal, Spinner, useToast,
} from './ui'

/* ------------------------------------------------------------------ 后端契约的类型 */
/** `/api/client/hysteria2/relay/mapping` 的一条映射（与 kctl `mapping list` 同字段）。 */
export interface RelayMapping {
  index: number; line: number
  local: string; remote: string; proto: string
  port: number; enabled: boolean; malformed: boolean
}
/** 三步向导的一步（后端 `relay_wizard` 算好的，前端只画）。 */
export interface RelayWizardStep {
  id: string; index: number; label: string
  status: 'done' | 'warn' | 'todo' | 'blocked'
  detail: string; blocked_reason: string
}
export interface RelayWizardState {
  steps: RelayWizardStep[]
  current_step: number
  completed: boolean
  can_apply: boolean
  apply_blocked_reason: string
  writable: boolean
  write_reason: string
  /** 第 1 步的真相来源：relay_server_show（新） / relay_list（老 kctl 退回） */
  server_source?: string
  server_present?: boolean | null
  /** relay list 与 relay server show 的差异（以 show 为准，这里如实列出） */
  server_conflict?: string[]
  /** 向导自己的说明（含"老 kctl 只能退回 relay list 口径"等） */
  notes?: string[]
  topology: { text: string; note: string }
}
export interface RelayStatefulLabel { label: string; tone: string; what: string }
export interface RelayOps {
  available: boolean; reason: string; requires_root: boolean; kctl: string
  capability: string
  ops: { mapping_list: boolean; mapping_add: boolean; mapping_remove: boolean; apply: boolean }
  protos: { id: string; note: string }[]
  apply_states: Record<string, RelayStatefulLabel>
  probe_states: Record<string, RelayStatefulLabel>
  notes: string[]
}
export interface RelayData {
  available?: boolean; reason?: string | null
  /** 下面四个在 overview 里可能是可选的（老后端），`fromOverview()` 会补齐 */
  conf_file?: string; present?: boolean
  count: number
  applied_count?: number; pending_count?: number; pending_apply?: boolean
  mappings: RelayMapping[]
  server: { addr: string; sni: string; auth_set: boolean; source: string; node?: string }
  /** overview 里没有 service 块（只有 files.unit），`fromOverview()` 会补齐 */
  service?: { unit: string; unit_file?: string; unit_file_present?: boolean
    active: string; enabled: string }
  ops?: RelayOps
  wizard?: RelayWizardState
  protos?: { id: string; note: string }[]
  apply_states?: Record<string, RelayStatefulLabel>
  probe_states?: Record<string, RelayStatefulLabel>
  files?: Record<string, { path: string; present: boolean; active?: string; enabled?: string }>
}
/** overview 里的节点（只列这里用到的字段；不 import Hy2Workspace 的类型避免循环依赖）。 */
export interface RelayNode {
  name: string; listen: string; sni: string; state: string; active: boolean
  unit?: string; ech?: { enabled?: boolean; public_name?: string; parse_ok?: boolean | null }
  obfs?: { type?: string; enabled?: boolean; password_set?: boolean }
  auth_summary?: { type?: string; password_set?: boolean }
  hop?: { enabled: boolean; range: string; first_port: number; range_length: number }
}
export interface RelayWizardView {
  role?: string
  nodes: RelayNode[]
  relay: RelayData
}

export interface RelayProbeResult {
  ok: boolean; state: 'ok' | 'sent_only' | 'unreachable' | 'error'
  state_label: string; state_tone: string; state_what: string
  reachable: boolean | null; sent: boolean; evidence: string
  elapsed_ms: number; host: string; port: number; proto: string
  note: string; error: string; message?: string
}
/** `POST /api/client/hysteria2/relay/client-config` 的返回：一份**转发客户端配置**。
 *
 *  它不是"新节点"，而是在你电脑上跑的一个独立进程的配置：
 *  本机开 `local_addr`，流量经隧道送到 `target`（服务端视角）。
 */
export interface RelayClientConfig {
  ok: boolean
  node: string
  target: string
  target_host: string
  target_port: number
  proto: 'tcp' | 'udp'
  local_port: number
  local_addr: string
  /** `input` = 用户填的；`kernel_ports_free` = 让内核只读探测挑的 */
  local_port_source: string
  config: string
  filename: string
  command: string
  bytes: number
  sha256: string
  contains_credentials: boolean
  masked: boolean
  credentials_scrubbed_in?: string[]
  tunnel: { server: string; sni: string; obfs: string; ech: boolean; hop: string }
  warnings: string[]
  notes: string[]
  kctl?: { args?: string[]; code?: string }
}

export interface RelayApplyResult {
  ok: boolean; code: string; state: string
  state_label: string; state_tone: string; state_what: string
  message: string; applied: boolean; restarted: boolean; stopped: boolean
  rolled_back: boolean; final_state: string
  generated: { written: boolean; path: string; tcp: number; udp: number
    server: string; hop: string; obfs: boolean; ech: boolean; socks5: boolean
    bytes: number; sha256: string }
  service: { unit: string; active: string; enabled: string }
  backup: string; conf_file: string; failed_config_backup: string
  kernel_error: string; log_tail: string[]; manual_command: string
}

/* ------------------------------------------------------------------ 字段说明（FEATURES.zh.md §3.14 / §3.15） */
const RELAY_HELP: Record<string, { name: string; section: string
  what: string; when: string; risk: string }> = {
  server: {
    name: '中继服务端（连接哪台 Hysteria2）',
    section: '§3.14',
    what: '中继客户端要连的那台 Hysteria 服务端：地址 + 认证 + SNI。它决定"隧道打到哪去"。'
      + '本页**可以直接编辑**，写的是 relay-server.conf（内核 `kctl server relay server set`：'
      + '先备份、再原子替换、内容没变就幂等跳过）；没有这个文件时展示的是本机 default 节点的回退值。',
    when: '中继客户端和 Hysteria2 服务端不是同一台机器时必须自己配；'
      + '同一台机器（服务端自己也当中继客户端）选「从我的节点导入」最省事（内核自动抄地址/认证/证书 SAN）。',
    risk: '填错地址/认证 → apply 后配置能写、进程能起，但连不上服务端（日志里没有 connected to server），'
      + '映射看起来"配好了却不通"。另外**改完不会立刻生效**，必须第 3 步「应用」。',
  },
  import: {
    name: '从我的节点导入',
    section: '§3.15',
    what: '把本机 Hysteria2 节点的关键信息带出来给你核对：地址（127.0.0.1:首端口）、认证是否已设置、'
      + 'SNI、obfs 类型、ECH、端口跳跃区间。**只做展示**，不改任何文件；'
      + '也不会显示认证密码明文（只显示"已设置"）。',
    when: '中继客户端就跑在这台服务端机器上、想确认"等一下生成的配置连的是不是我以为的那个节点"时用。',
    risk: '保存时会带上 --from-node：内核自己从节点 yaml 抄地址/认证/证书 SAN 写进 '
      + 'relay-server.conf（备份 + 原子写 + 幂等）。改完还要点第 3 步「应用」才生效；'
      + '也可以继续在控制台面板 2 → 9 → 5 里操作。',
  },
  localhost: {
    name: '本地端口（你自己电脑上监听的）',
    section: '§3.14',
    what: '中继客户端在**本机**监听的端口：你（或本机软件）连 127.0.0.1:<这个端口>，'
      + '流量就经隧道送到下面的远端地址。只填数字 = 绑 127.0.0.1；要整段内网可用就填 0.0.0.0:端口。',
    when: '端口必须本机没被占用（内核用 ss + 真 bind 探过，被占会直接拒绝）；'
      + '低位端口（<1024）要 root，一般选 10000 以上。',
    risk: '填 0.0.0.0 会让同局域网的其他设备也能用这个入口；端口冲突时内核直接 CONFLICT，不会写半截。',
  },
  remote: {
    name: '远端地址（以服务端视角填）',
    section: '§3.14',
    what: '**从服务端看**的可达目标：127.0.0.1:22 指服务端自己的 22 端口；'
      + '10.0.0.6:80 指服务端内网里的另一台机器。这是整个功能最容易填错的一格。',
    when: '要访问"服务端上只监听 127.0.0.1 的面板"就填 127.0.0.1:<那个端口>；'
      + '要进服务端内网就填内网 IP。填你本机的地址是没意义的（服务端看不到你的本机）。',
    risk: '填成自己电脑的地址 → 隧道另一头连的是服务端自己，等于连到别处；'
      + '目标服务只监听 127.0.0.1 而你在远端写公网 IP，也连不上。',
  },
  proto: {
    name: '协议（tcp / udp）',
    section: '§3.14',
    what: '目标服务走 TCP 就选 tcp（网页/面板/数据库/SSH 都是），走 UDP 就选 udp'
      + '（DNS/NTP/游戏/QUIC 是 UDP）。',
    when: '拿不准看目标服务的监听：`ss -lun` 是 UDP、`ss -ltn` 是 TCP。',
    risk: '协议选错的表现是"本地端口能连上但一直没数据/超时"；'
      + 'UDP 还要注意会话超时（内核给 20s），长 UDP 会话可能被回收。',
  },
  probe: {
    name: '探测可达性（从本机发一次）',
    section: '§3.14',
    what: '在**本机**测一次"到远端地址通不通"：TCP 会真建一次连接（握手成功才算通）；'
      + 'UDP 只能说"去程包已发出"，因为 UDP 无连接、对端不监听也不会回包。',
    when: '映射加好了但要先确认目标活着、端口开着；或者 apply 之后连不上，用来分清'
      + '"本机到目标不通"还是"隧道/认证的问题"。',
    risk: 'UDP 的"仅去程已发出"**不等于通**；TCP 超时也分不清是端口没开、防火墙 DROP 还是路由黑洞。',
  },
  enabled: {
    name: '已写入配置（enabled）',
    section: '§3.15',
    what: '这条映射是否已经写进了 client-relay.yaml（也就是"应用过"）。'
      + '真正生效还要看中继客户端单元是不是 active。',
    when: 'enabled=false 就是"加了但还没应用"；enabled=true 但单元不在跑，说明应用过又被停掉了。',
    risk: '只看 enabled 会误判：配置写进去了、进程却没起来（比如端口被占），要点「应用」看 final_state。',
  },
  apply: {
    name: '应用（唯一会重启中继客户端的一步）',
    section: '§3.15',
    what: '按当前 relay.conf + relay-server.conf 重新生成 client-relay.yaml、写/更新 '
      + 'hysteria-relayclient.service、重启，并**轮询确认真的 active**（沿用 node start 的'
      + '稳定性判据：active + running + MainPID≠0 稳定 1.5s）。',
    when: '加/删映射之后必须点它才生效。relay.conf 里 0 条映射时，应用 = '
      + '停止并 disable 中继客户端（这是"删完最后一条"的正确终态）。',
    risk: '会重启中继客户端（现有中继流量断几秒）。失败时内核带 FATAL 原文并**自动回滚**上一份配置，'
      + '回滚后仍起不来会给你手工恢复命令。',
  },
  index: {
    name: '编号（#）',
    section: '§3.15',
    what: 'relay.conf 里的映射编号（按非空行计数）；删除时按这个编号删，注释/空行不会影响。',
    when: '想删错行时先看编号：内核是按"编号 → 物理行号"换算后删的，不会像老版本那样删错行。',
    risk: '编号在每次增删后会重排；按编号删之前先刷新一下表格。',
  },
}

function relayHelp(key: keyof typeof RELAY_HELP) {
  const h = RELAY_HELP[key]
  return <Help name={h.name} what={h.what} when={h.when} risk={h.risk}
    source={`FEATURES.zh.md ${h.section}`} />
}

/* ------------------------------------------------------------------ 小工具 */
const STEP_LABEL: Record<string, string> = {
  done: '已完成', warn: '待确认', todo: '待完成', blocked: '被阻塞',
}
const STEP_TONE: Record<string, 'ok' | 'warn' | 'bad' | 'neutral'> = {
  done: 'ok', warn: 'warn', todo: 'neutral', blocked: 'bad',
}
/** 节点的首端口（跳跃节点是区间第一个）—— 下拉与摘要里显示的 `127.0.0.1:<端口>` 用它，
 *  否则 `:59860-59875` 会被尾部正则读成 59875，看着像"另一个端口"。 */
function splitListen(local: string): number {
  const m = /:(\d{1,5})(?:-\d{1,5})?$/.exec(local || '')
  return m ? Number(m[1]) : 0
}
function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}
function nodeAddr(n: RelayNode): string {
  const p = splitListen(n.listen)
  return p ? `127.0.0.1:${p}` : ''
}

/** overview 的 relay 块 → 向导用的 RelayData（首次渲染不等额外请求；之后以 GET 为准）。 */
function fromOverview(relay: RelayData): RelayData {
  const files = relay.files || {}
  const unit = files.unit || { path: '', present: false, active: '', enabled: '' }
  return {
    ...relay,
    conf_file: relay.conf_file || files.relay_conf?.path || '',
    present: !!relay.present || !!files.relay_conf?.present,
    service: relay.service || {
      unit: 'hysteria-relayclient.service',
      unit_file: unit.path, unit_file_present: unit.present,
      active: unit.active || 'unknown', enabled: unit.enabled || 'unknown',
    },
  }
}

/** `GET/POST /api/client/hysteria2/relay/server` 的返回（后端只透传 kctl）。 */
export interface RelayServerAvailability {
  available: boolean
  reason: string
  kctl: string
  capability: string
  ops: { show: boolean; set: boolean }
  notes: string[]
}
export interface RelayServerView {
  conf_file: string
  present: boolean
  addr: string
  sni: string
  auth_set: boolean
  node: string
  fallback: { used: boolean; source: string }
  association: {
    node: string
    file: string
    obfs?: { enabled?: boolean; type?: string }
    ech?: { enabled?: boolean; key_path?: string; config_list?: string | null }
    hop?: { enabled?: boolean; range?: string }
  }
  client_config: { file?: string; present?: boolean }
  service: { unit: string; active: string; enabled: string }
  ready: boolean
  pending_apply: boolean
  /** pending_apply 是怎么来的：kernel（内核透传）/ source_newer / target_missing … */
  pending_apply_source?: string
  note: string
  ops: RelayServerAvailability
  changed?: boolean
  backup?: string
  message?: string
  kctl?: { args?: string[]; code?: string; duration_ms?: number }
}

/** 取节点的首端口（跳跃时用区间起点）。wizard 不 import Hy2Workspace，避免循环依赖。 */
function firstPortOf(n: { hop?: { enabled?: boolean; first_port?: number }; listen?: string }): number {
  if (n.hop?.enabled && n.hop.first_port) return n.hop.first_port
  const m = /:(\d+)/.exec(n.listen || '')
  return m ? Number(m[1]) : 0
}

/* ------------------------------------------------------------------ 主组件 */
export function Hy2RelayWizard({ view, onChanged }: {
  view: RelayWizardView
  onChanged?: () => void
}) {
  const [data, setData] = useState<RelayData>(() => fromOverview(view.relay))
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const [step, setStep] = useState(1)

  // 第 1 步：中继服务端**可编辑表单**（原来只有只读展示，因为内核以前没有写命令）
  const [importNode, setImportNode] = useState('')
  const [manualAddr, setManualAddr] = useState('')
  const [serverProbe, setServerProbe] = useState<RelayProbeResult | null>(null)
  /** `GET /api/client/hysteria2/relay/server`：relay-server.conf 真相 + 写能力 */
  const [srv, setSrv] = useState<RelayServerView | null>(null)
  const [srvErr, setSrvErr] = useState('')
  const [srvBusy, setSrvBusy] = useState(false)
  /** 表单（保存才写；打开页面时用现有值预填 addr/sni） */
  const [fAddr, setFAddr] = useState('')
  const [fAuth, setFAuth] = useState('')
  const [fSni, setFSni] = useState('')
  const [fNode, setFNode] = useState('')
  const [srvResult, setSrvResult] = useState<RelayServerView | null>(null)
  const [fErr, setFErr] = useState('')

  // 第 2 步：加映射表单 + 每行探测结果
  const [local, setLocal] = useState('')
  const [remote, setRemote] = useState('')
  const [proto, setProto] = useState<'tcp' | 'udp'>('tcp')
  // 第 2 步：「用我的场景生成配置」——三个问题（够不到网段 / 什么协议 / 目标要不要认证）
  //   → 直接给"CC 上该填的本地端口 + 远端地址"。判定逻辑在 lib/hy2RelayScenario.ts（纯函数）。
  const [scReach, setScReach] = useState<RelayReach>('server-local')
  const [scProto, setScProto] = useState<'tcp' | 'udp'>('tcp')
  const [scAuth, setScAuth] = useState<RelayTargetAuth>('none')
  const [scPort, setScPort] = useState('')
  const [scHost, setScHost] = useState('')
  const [scOpen, setScOpen] = useState(true)
  const [formErr, setFormErr] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState('')
  const [probes, setProbes] = useState<Record<string, RelayProbeResult>>({})

  // 第 3 步：应用结果（三态）
  const [outcome, setOutcome] = useState<RelayApplyResult | null>(null)
  const [applyErr, setApplyErr] = useState('')
  const [delTarget, setDelTarget] = useState<RelayMapping | null>(null)

  /* ---------------- 首屏三件事（2026-12 简化：一句话能懂） ----------------
   * 用户原话："我在我的感觉中，就是选一个节点，然后再选择一个 IP 和端口；或者我直接丢给你
   * 一个节点（把另一个服务器的节点信息放进去），你也可以帮我。它是不是会生成一个新的客户端
   * 配置？我是不是还要有，就相当于多了一个新的节点？"
   *
   * 要纠正的认知（页面第一句就写）：**中继生成的不是"新节点"，而是一份"转发客户端配置"**。
   * 它在你电脑上开一个本地端口，把流量经隧道送到远端目标 —— 所以用户多的不是一个节点，
   * 而是一个本地端口。数据源：节点下拉 = `kctl server nodes`（只读）；
   * 生成的配置 = `kctl server node export --format hysteria` + PCC 只追加的一段 forwarding。
   */
  const [pickNode, setPickNode] = useState('')
  const [targetAddr, setTargetAddr] = useState('')
  const [uriText, setUriText] = useState('')
  const [uriMsg, setUriMsg] = useState('')
  const [uriErr, setUriErr] = useState('')
  const [localPort, setLocalPort] = useState('')
  const [portBusy, setPortBusy] = useState(false)
  const [portNote, setPortNote] = useState('')
  const [revealCreds, setRevealCreds] = useState(false)
  const [genBusy, setGenBusy] = useState(false)
  const [genErr, setGenErr] = useState('')
  const [client, setClient] = useState<RelayClientConfig | null>(null)
  const [clientProbe, setClientProbe] = useState<RelayProbeResult | null>(null)
  const portAuto = useRef(false)
  const { push } = useToast()

  const targetPlan = useMemo(() => parseRelayTarget(targetAddr), [targetAddr])
  const pickNodeInfo = useMemo(
    () => view.nodes.find(n => n.name === pickNode) || null, [view.nodes, pickNode])

  /** ③ 的默认值：让内核只读探测一个空闲端口（`kctl server ports free`，不是 bind）。 */
  const pickPreviewPort = useCallback(async () => {
    setPortBusy(true)
    try {
      const r = await api.post<{ start: number; range: string }>(
        '/api/client/hysteria2/ports/free',
        { count: 1, min: 10000, max: 65000, proto: 'both' })
      setLocalPort(String(r.start))
      setPortNote(`默认 ${r.start}（内核只读探测到的空闲端口；要改直接改）`)
    } catch (e) {
      setPortNote(`自动挑端口失败：${errText(e)} —— 自己填一个 10000 以上的端口就行`)
    } finally {
      setPortBusy(false)
    }
  }, [])

  // 默认选中"第一个正在运行的节点"（数据源就是 kctl server nodes 的返回）
  useEffect(() => {
    if (pickNode || !view.nodes?.length) return
    const first = view.nodes.find(n => n.active) || view.nodes[0]
    setPickNode(first.name)
  }, [view.nodes, pickNode])

  // 首帧自动挑一个空闲本机端口（只挑一次，不覆盖用户后来改的值）
  useEffect(() => {
    if (portAuto.current) return
    portAuto.current = true
    void pickPreviewPort()
  }, [pickPreviewPort])

  /** ② 的第二个入口：粘贴节点链接 → 自动填 host:port（解析失败给明确原因）。 */
  const onUriPaste = useCallback((text: string) => {
    setUriText(text); setUriMsg(''); setUriErr('')
    if (!text.trim()) return
    const p = parseRelayTarget(text)
    if (!p.ok) { setUriErr(p.reason); return }
    if (!p.scheme) {
      setUriErr('这一格只收节点链接（hysteria2:// 或 socks5://）；host:port 直接填在左边那格')
      return
    }
    setTargetAddr(p.target)
    setUriMsg(p.note || `已解析出目标 ${p.target}`)
  }, [])

  /** 点「生成」：调**只读**端点拿 `client-relay.yaml`（不写盘、不重启、绝不 apply）。 */
  const generateClientConfig = useCallback(async (reveal: boolean) => {
    // 重新生成时**先留着上一份**：勾「包含完整凭据」被 403 时，脱敏结果不该凭空消失
    setGenBusy(true); setGenErr(''); setClientProbe(null)
    try {
      const r = await api.post<RelayClientConfig>(
        '/api/client/hysteria2/relay/client-config', {
          node: pickNode,
          target: targetAddr.trim(),
          local_port: localPort.trim() ? Number(localPort) : undefined,
          reveal,
        })
      setClient(r)
      push('ok', r.masked
        ? '已生成（凭据仍是脱敏前缀：要能直接跑请勾「包含完整凭据」）'
        : '已生成可直接运行的转发客户端配置')
    } catch (e) {
      setGenErr(errText(e))
    } finally {
      setGenBusy(false)
    }
  }, [pickNode, targetAddr, localPort, push])

  const copyClientConfig = useCallback(async () => {
    if (!client) return
    const ok = await copyToClipboard(client.config)
    push(ok ? 'ok' : 'info', copyHint(ok))
  }, [client, push])

  const downloadClientConfig = useCallback(() => {
    if (!client) return
    const blob = new Blob([client.config], { type: 'text/yaml;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = client.filename || 'client-relay.yaml'
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 2000)
    push('ok', `已下载 ${client.filename || 'client-relay.yaml'}`)
  }, [client, push])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const d = await api.get<RelayData>('/api/client/hysteria2/relay/mapping')
      setData(d)
      setErr('')
    } catch (e) {
      setErr(errText(e))
    } finally {
      setLoading(false)
    }
  }, [])

  /** 第 1 步的真相：relay-server.conf（`kctl server relay server show`，认证只回 auth_set）。 */
  const loadServer = useCallback(async () => {
    try {
      const v = await api.get<RelayServerView>('/api/client/hysteria2/relay/server')
      setSrv(v)
      setSrvErr('')
      setFAddr(v.addr || '')
      setFSni(v.sni || '')
      setFNode(v.node || '')
      setFAuth('')
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      setSrvErr(ae?.message ?? errText(e))
    }
  }, [])

  useEffect(() => { void loadServer() }, [loadServer])

  /** 保存第 1 步：`POST /api/client/hysteria2/relay/server` → kctl server relay server set。
   *  **只写文件**（内核备份 + 原子写 + 幂等），不重启；生效是第 3 步的事。 */
  const saveServer = useCallback(async () => {
    setSrvBusy(true); setFErr(''); setSrvResult(null)
    try {
      const body: Record<string, string> = {}
      if (fAddr.trim()) body.addr = fAddr.trim()
      if (fAuth) body.auth = fAuth
      if (fSni.trim()) body.sni = fSni.trim()
      if (fNode) body.from_node = fNode
      const r = await api.post<RelayServerView>('/api/client/hysteria2/relay/server', body)
      setSrvResult(r)
      setSrv(r)
      setFAuth('')
      onChanged?.()
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      setFErr(ae?.message ?? errText(e))
    } finally {
      setSrvBusy(false)
    }
  }, [fAddr, fAuth, fSni, fNode, onChanged])

  useEffect(() => { void load() }, [load])  // eslint-disable-line react-hooks/exhaustive-deps

  // 父组件（Tab）刷新 overview 之后，重新拉一次映射明细 + 向导状态。
  //   ★ 用 ref 跳过第一次：mount 时已经拉过一次，不要双请求。
  const firstView = useRef(true)
  useEffect(() => {
    if (firstView.current) { firstView.current = false; return }
    void load()
  }, [view.relay, load])

  const scPlan: RelayScenarioPlan = useMemo(() => planRelayScenario({
    reach: scReach, proto: scProto, auth: scAuth, targetPort: scPort,
    lanHost: scReach === 'server-lan' ? scHost : '',
    publicHost: scReach === 'public' ? scHost : '',
  }), [scReach, scProto, scAuth, scPort, scHost])

  const ops = data.ops
  const wizard = data.wizard
  const writable = !!ops?.available
  const canAdd = writable && !!ops?.ops?.mapping_add
  const canRemove = writable && !!ops?.ops?.mapping_remove
  const canApply = writable && !!wizard?.can_apply

  const currentStep = wizard?.current_step ?? 1
  const pickedNode = useMemo(
    () => view.nodes.find(n => n.name === (fNode || importNode)) || null,
    [view.nodes, importNode, fNode])

  /* ---------------- 动作：加映射 */
  const addMapping = useCallback(async () => {
    setBusy('add'); setFormErr(''); setNotice('')
    try {
      const r = await api.post<{ added: boolean; index: number; message: string
        local: string; remote: string; proto: string }>(
        '/api/client/hysteria2/relay/mapping', { local, remote, proto })
      setNotice(r.added
        ? `已添加映射 #${r.index}（${r.proto} ${r.local} → ${r.remote}）—— 还没生效，下一步点「应用」`
        : `这条映射已经存在（幂等，没有重复写入）—— 如未生效点「应用」即可`)
      setLocal(''); setRemote('')
      await load()
      onChanged?.()
    } catch (e) {
      if (e instanceof ApiError) {
        const d = (e.detail ?? {}) as { conflict_with?: { index: number; proto: string
          local: string; remote: string } }
        setFormErr(d.conflict_with
          ? `${e.message}（冲突的是 #${d.conflict_with.index}：${d.conflict_with.proto} `
            + `${d.conflict_with.local} → ${d.conflict_with.remote}）`
          : e.message)
      } else {
        setFormErr(errText(e))
      }
    } finally {
      setBusy('')
    }
  }, [local, remote, proto, load, onChanged])

  /* ---------------- 动作：自动挑一个空闲端口 */
  const pickFreePort = useCallback(async () => {
    setBusy('pick'); setFormErr('')
    try {
      const r = await api.post<{ start: number; range: string }>(
        '/api/client/hysteria2/ports/free', { count: 1, min: 10000, max: 65000, proto: 'both' })
      setLocal(String(r.start))
      setNotice(`已挑一个当前空闲的本地端口：${r.start}（区间 ${r.range}，内核只读探测）`)
    } catch (e) {
      setFormErr(`自动挑端口失败：${errText(e)}`)
    } finally {
      setBusy('')
    }
  }, [])

  /* ---------------- 动作：删映射（先确认：删完要点应用才生效，但误点没必要） */
  const askRemove = useCallback((m: RelayMapping) => setDelTarget(m), [])

  const removeMapping = useCallback(async (m: RelayMapping) => {
    setBusy(`del-${m.index}`); setFormErr(''); setNotice('')
    try {
      const r = await api.del<{ index: number; count: number; message: string }>(
        '/api/client/hysteria2/relay/mapping', { index: m.index })
      setNotice(`${r.message} —— 还没生效，点「应用」（删掉最后一条时应用会停掉中继客户端）`)
      await load()
      onChanged?.()
    } catch (e) {
      setFormErr(errText(e))
    } finally {
      setBusy('')
    }
  }, [load, onChanged])

  /* ---------------- 动作：探测可达性（映射行 / 手工地址） */
  const probeRemote = useCallback(async (remoteAddr: string, p: 'tcp' | 'udp',
    key: string) => {
    setBusy(`probe-${key}`)
    try {
      const r = await api.post<RelayProbeResult>('/api/client/hysteria2/relay/probe',
        { remote: remoteAddr, proto: p })
      if (key === 'server') setServerProbe(r)
      else if (key === 'client') setClientProbe(r)
      else setProbes(prev => ({ ...prev, [key]: r }))
    } catch (e) {
      const msg = errText(e)
      if (key === 'server') setServerProbe(null)
      if (key === 'client') setClientProbe(null)
      setFormErr(`探测 ${remoteAddr} 失败：${msg}`)
    } finally {
      setBusy('')
    }
  }, [])

  /* ---------------- 动作：应用（三态） */
  const applyNow = useCallback(async () => {
    setBusy('apply'); setOutcome(null); setApplyErr('')
    try {
      const r = await api.post<RelayApplyResult>('/api/client/hysteria2/relay/apply', {})
      setOutcome(r)
      await load()
      onChanged?.()
    } catch (e) {
      if (e instanceof ApiError) {
        const d = (e.detail ?? {}) as Partial<RelayApplyResult>
        setOutcome({
          ok: false,
          code: d.state ?? 'ERROR',
          state: d.state ?? 'failed',
          state_label: d.state_label ?? '没有生效',
          state_tone: d.state_tone ?? 'bad',
          state_what: d.state_what ?? '',
          message: e.message,
          applied: false, restarted: !!d.restarted, stopped: false,
          rolled_back: !!d.rolled_back,
          final_state: d.final_state ?? 'unknown',
          generated: d.generated ?? {
            written: false, path: '', tcp: 0, udp: 0, server: '', hop: '',
            obfs: false, ech: false, socks5: false, bytes: 0, sha256: '' },
          service: d.service ?? { unit: '', active: 'unknown', enabled: 'unknown' },
          backup: d.backup ?? '',
          conf_file: d.conf_file ?? '',
          failed_config_backup: d.failed_config_backup ?? '',
          kernel_error: d.kernel_error ?? '',
          log_tail: d.log_tail ?? [],
          manual_command: d.manual_command ?? '',
        })
      } else {
        setApplyErr(errText(e))
      }
      void load()
    } finally {
      setBusy('')
    }
  }, [load, onChanged])

  /* ---------------- 渲染 */
  if (err && !data) {
    return <Card className="p-4">
      <div className="text-[12.5px] font-medium text-danger">读取中继映射失败</div>
      <div className="mt-1 text-[11.5px] leading-relaxed text-muted">{err}</div>
      <button className="btn-outline btn-sm mt-3" onClick={() => void load()}>
        <RefreshCw size={12} /> 重试
      </button>
    </Card>
  }

  const server = data.server
  const mappings = data.mappings || []
  const service = data.service || { unit: 'hysteria-relayclient.service',
    active: 'unknown', enabled: 'unknown' }
  const steps = wizard?.steps || []
  const goStep = (i: number) => setStep(i)

  return (
    <div className="space-y-3">
      {/* ============================== 首屏：只问三件事 ==============================
          ① 用哪个节点连出去（kctl server nodes 下拉）② 要访问的地址（host:port，或直接粘贴
          一个节点链接）③ 本机端口（默认自动挑一个空闲的）→ 点「生成」拿一份转发客户端配置。

          用户原话决定了这个形状："我在我的感觉中，就是选一个节点，然后再选择一个 IP 和端口；
          或者我直接丢给你一个节点……它是不是会生成一个新的客户端配置？我是不是还要有，就
          相当于多了一个新的节点？"
          答案写在这一屏里：**生成的不是新节点，是一份转发客户端配置**（独立进程 + 本地端口）。
          其余（中继服务端表单 / 多映射 / UDP / 端口跳跃 / 直接下发到本机）全部收进「高级」折叠。 */}
      <Card>
        <CardHeader dense
          title="中继：三步生成一份转发客户端配置"
          icon={<ArrowRightLeft size={13} />}
          subtitle="生成的不是新节点，而是一份 client-relay.yaml：在你电脑上开一个本地端口，把流量经隧道送到远端目标"
          right={<div className="flex items-center gap-1.5">
            <Badge tone="accent" dot>不是新增节点</Badge>
            {writable ? <Badge tone="neutral">写操作可用</Badge>
              : <Badge tone="warn" dot>只能生成配置</Badge>}
          </div>} />
        <div className="space-y-2.5 p-3">
          {/* 一句话拓扑：本地端口 → 隧道 → 目标（目标以服务器视角填） */}
          <div className="overflow-x-auto rounded-lg border border-line bg-surface px-3 py-2 font-mono text-[11.5px] leading-relaxed">
            <span className="text-muted">你的电脑</span>
            <span className="mx-1 text-faint">──</span>
            <span className="text-ink">127.0.0.1:{localPort || '<本机端口>'}</span>
            <span className="mx-1 text-faint">──(</span>
            <span className="text-accent">Hysteria2 隧道</span>
            <span className="text-faint">)──&gt;</span>
            <span className="ml-1 text-ink">
              {pickNodeInfo ? (nodeAddr(pickNodeInfo) || pickNodeInfo.listen || pickNode) : '<节点>'}
            </span>
            <span className="mx-1 text-faint">──&gt;</span>
            <span className="text-ink">{targetPlan.ok ? targetPlan.target : '<目标地址>'}</span>
          </div>

          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {/* ① 节点下拉：数据来自 kctl server nodes（只读），带地址 + ECH/obfs 徽标 */}
            <Field label="① 用哪个节点连出去"
              hint="数据来自 kctl server nodes（只读）；下拉里带地址与 ECH / obfs 标记">
              <select className="input h-8 w-full text-[11.5px]" value={pickNode}
                disabled={!view.nodes?.length}
                onChange={(e) => { setPickNode(e.target.value); setClient(null) }}>
                {!view.nodes?.length && <option value="">（这台机器还没有节点）</option>}
                {view.nodes.map(n => (
                  <option key={n.name} value={n.name}>
                    {`${n.name} · ${nodeAddr(n) || n.listen || '—'}`
                      + `${n.ech?.enabled ? ' · ECH' : ''}`
                      + `${n.obfs?.enabled ? ` · obfs(${n.obfs.type || 'salamander'})` : ''}`
                      + `${n.active ? ' · 运行中' : ''}`}
                  </option>
                ))}
              </select>
            </Field>

            {/* ② 目标地址：host:port（可粘贴） */}
            <Field label="② 要访问的地址（host:port）"
              hint="以**服务器**视角填：127.0.0.1:22 = 服务器自己的 22 端口；10.0.0.6:80 = 服务器内网里的机器">
              <input className="input h-8 w-full font-mono text-[11.5px]" value={targetAddr}
                placeholder="127.0.0.1:22（可粘贴）"
                onChange={(e) => { setTargetAddr(e.target.value); setClient(null) }} />
            </Field>

            {/* ③ 本机端口：默认自动挑一个空闲的（只读探测），可改 */}
            <Field label="③ 本机端口" hint={portNote || '默认自动挑一个空闲端口（只读探测），可改'}>
              <div className="flex gap-1.5">
                <input className="input h-8 w-full font-mono text-[11.5px]" value={localPort}
                  inputMode="numeric" placeholder="18080"
                  onChange={(e) => {
                    setLocalPort(e.target.value.replace(/[^0-9]/g, '')); setClient(null)
                  }} />
                <button className="btn-outline btn-sm shrink-0" disabled={portBusy}
                  title="让内核只读探测一个当前空闲端口（kctl server ports free，不是 bind）"
                  onClick={() => void pickPreviewPort()}>
                  {portBusy ? <Spinner /> : <Wand2 size={12} />} 重新挑一个
                </button>
              </div>
            </Field>
          </div>

          {/* ② 的第二个入口：直接粘贴一个节点链接（自动解析出 host:port） */}
          <div>
            <Field label="或直接粘贴一个节点链接 / URI"
              hint="hysteria2://… 或 socks5://… 自动解析出 host:port 填进 ②；链接里的 auth / SNI / obfs 用不到">
              <input className="input h-8 w-full font-mono text-[11.5px]" value={uriText}
                placeholder="hysteria2://auth@1.2.3.4:8443/?sni=example.com　或　socks5://u:p@10.0.0.6:1080"
                onChange={(e) => onUriPaste(e.target.value)} />
            </Field>
            {uriErr && (
              <div className="mt-1 rounded-lg border border-danger/25 bg-danger-soft px-2.5 py-1.5 text-[11px] leading-relaxed text-danger">
                没解析出来：{uriErr}
              </div>
            )}
            {uriMsg && !uriErr && (
              <div className="mt-1 rounded-lg border border-ok/25 bg-ok-soft/60 px-2.5 py-1.5 text-[11px] leading-relaxed text-ok">
                {uriMsg}
              </div>
            )}
          </div>

          {targetAddr.trim() && !targetPlan.ok && (
            <div className="rounded-lg border border-danger/25 bg-danger-soft px-2.5 py-1.5 text-[11px] leading-relaxed text-danger">
              {targetPlan.reason}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <button className="btn-primary btn-sm"
              disabled={genBusy || !pickNode || !targetPlan.ok || !localPort.trim()}
              title={!pickNode ? '先选一个节点'
                : !targetPlan.ok ? (targetPlan.reason || '先填要访问的地址')
                  : !localPort.trim() ? '先填本机端口'
                    : '生成一份转发客户端配置（只读：不写盘、不重启）'}
              onClick={() => void generateClientConfig(revealCreds)}>
              {genBusy ? <Spinner /> : <Wand2 size={12} />} 生成
            </button>
            <span className="text-[10.5px] leading-relaxed text-faint">
              「生成」只读：不写任何文件、不重启任何服务（真正下发到本机在下面的「高级」里）。
            </span>
            {pickNodeInfo && (
              <span className="flex flex-wrap items-center gap-1">
                <Badge tone={pickNodeInfo.active ? 'ok' : 'neutral'}>
                  {pickNodeInfo.active ? '运行中' : (pickNodeInfo.state || '未运行')}
                </Badge>
                {pickNodeInfo.ech?.enabled ? <Badge tone="accent">ECH</Badge> : null}
                {pickNodeInfo.obfs?.enabled
                  ? <Badge tone="info">obfs {pickNodeInfo.obfs.type || 'salamander'}</Badge> : null}
                {pickNodeInfo.hop?.enabled
                  ? <Badge tone="neutral">跳跃 {pickNodeInfo.hop.range}</Badge> : null}
              </span>
            )}
          </div>
          {genErr && (
            <div className="rounded-lg border border-danger/25 bg-danger-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-danger">
              生成失败：{genErr}
            </div>
          )}

          {/* 「认识这三点」：默认折叠，3 行内回答用户的三个疑问 */}
          <details className="rounded-lg border border-accent/25 bg-accent-soft/20 px-2.5 py-2">
            <summary className="cursor-pointer text-[11.5px] font-medium">
              认识这三点（默认折叠）：生成什么 / 要不要新增节点 / 两套密码
            </summary>
            <ol className="mt-1 space-y-1 text-[11px] leading-relaxed text-muted">
              <li>
                <b className="text-ink">1. 生成什么</b>：一份
                <span className="mx-1 font-mono">client-relay.yaml</span>
                （转发客户端配置）—— 在你电脑上跑一个独立进程，本机开一个端口，把流量经隧道送到目标。
              </li>
              <li>
                <b className="text-ink">2. 要不要新增节点</b>：<b>不要</b>。
                不是给客户端 App 新增一个节点，只是多一个本地端口；客户端里看不到新节点。
              </li>
              <li>
                <b className="text-ink">3. 两套密码</b>：隧道认证（连节点用的 auth / obfs / ECH）
                在生成的配置里只出现一次；目标自己的认证（目标本身也是代理时才有）这里不用填 ——
                由你用这个本地端口的应用自己提供。
              </li>
            </ol>
          </details>
        </div>
      </Card>

      {/* ============================== 生成结果：一份客户端配置 ============================== */}
      {client && (
        <Card>
          <CardHeader dense title="生成好了：一份转发客户端配置（不是新节点）"
            icon={<Check size={13} />}
            subtitle={`${client.node} · ${client.local_addr} → ${client.target}（${client.proto}）`}
            right={<div className="flex items-center gap-1.5">
              {genBusy ? <Spinner /> : null}
              <button className="btn-outline btn-sm" onClick={() => void copyClientConfig()}>
                <Copy size={12} /> 复制
              </button>
              <button className="btn-primary btn-sm" onClick={downloadClientConfig}
                title="下载 client-relay.yaml（在你电脑上用 hysteria 跑它）">
                <Download size={12} /> 下载 client-relay.yaml
              </button>
            </div>} />
          <div className="space-y-2 p-3">
            <div className="rounded-lg border border-ok/30 bg-ok-soft/50 px-2.5 py-2 text-[12px] leading-relaxed">
              在你电脑上运行它，然后访问
              <code className="mx-1 font-mono">127.0.0.1:{client.local_port}</code>
              就等于访问 <code className="font-mono">{client.target}</code>。
            </div>
            <div className="rounded-lg border border-accent/30 bg-accent-soft/30 px-2.5 py-2 text-[11.5px] leading-relaxed">
              <b>这不是给客户端 App 新增一个节点</b>，它是一个独立的转发进程
              （客户端里不会多出节点，多的只是这一个本地端口）——
              <b>不是新增节点</b>，只是一份「转发配置」。
              运行命令：<code className="mx-0.5 font-mono">{client.command}</code>
            </div>

            <div className="grid gap-2 sm:grid-cols-3">
              <KV2 k="隧道入口（节点自己的地址）" v={client.tunnel.server || '—'} mono />
              <KV2 k="SNI（证书域名）" v={client.tunnel.sni || '—'} mono />
              <KV2 k="obfs / ECH / 跳跃" v={`${client.tunnel.obfs || '未开'} · `
                + `${client.tunnel.ech ? 'ECH' : '无 ECH'}`
                + `${client.tunnel.hop ? ` · ${client.tunnel.hop}` : ''}`} />
            </div>

            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-elevated/40 px-2.5 py-1.5">
              <span className="text-[11px] font-medium">凭据</span>
              {client.contains_credentials
                ? <Badge tone="warn" dot>含完整凭据（auth / obfs），别外发</Badge>
                : <Badge tone="neutral" dot>已脱敏（只显示前缀）</Badge>}
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted">
                <input type="checkbox" checked={revealCreds}
                  onChange={(e) => {
                    setRevealCreds(e.target.checked)
                    void generateClientConfig(e.target.checked)
                  }} />
                包含完整凭据（管理员操作，会记录审计）
              </label>
              <div className="ml-auto flex items-center gap-1.5">
                <button className="btn-outline btn-sm" disabled={busy === 'probe-client'}
                  title="从**服务器**发一次探测，确认目标端口通不通（只读）"
                  onClick={() => void probeRemote(client.target, client.proto, 'client')}>
                  {busy === 'probe-client' ? <Spinner /> : <Wand2 size={12} />} 探测目标可达性
                </button>
                <button className="btn-ghost btn-sm"
                  onClick={() => void generateClientConfig(revealCreds)}>
                  <RefreshCw size={12} /> 重新生成
                </button>
              </div>
            </div>

            {clientProbe && <ProbeBanner result={clientProbe} />}

            <pre className="scroll-thin max-h-64 overflow-auto whitespace-pre rounded-lg border border-line bg-ink/[0.03] p-2.5 font-mono text-[11px] leading-[1.55]">
              {client.config}
            </pre>
            <div className="flex flex-wrap items-center gap-2 text-[10.5px] text-faint">
              <span>{client.bytes} B</span>
              <span>·</span>
              <span>sha256 <span className="font-mono">{client.sha256.slice(0, 16)}…</span></span>
              <span>·</span>
              <span>文件名 <span className="font-mono">{client.filename}</span></span>
            </div>

            {client.warnings.length > 0 && (
              <ul className="space-y-1">
                {client.warnings.map((w, i) => (
                  <li key={i} className="rounded-lg border border-warn/25 bg-warn-soft px-2.5 py-1.5 text-[11px] leading-relaxed text-warn">
                    {w}
                  </li>
                ))}
              </ul>
            )}
            {client.notes.length > 0 && (
              <ul className="space-y-0.5">
                {client.notes.map((n, i) => (
                  <li key={i} className="text-[10.5px] leading-relaxed text-faint">· {n}</li>
                ))}
              </ul>
            )}
          </div>
        </Card>
      )}

      {/* ============================== 高级（默认折叠） ==============================
          手动改中继服务端 / 多映射 / UDP / 端口跳跃 / 直接下发到本机（唯一会重启的一步）。
          首屏不展开：用户第一次用只需要上面那三件事。 */}
      <details className="rounded-xl border border-line bg-elevated/30 px-3 py-2">
        <summary className="cursor-pointer text-[11.5px] font-medium">
          高级（默认折叠）：手动改中继服务端 / 多映射 / UDP / 端口跳跃 / 直接下发到本机
          <span className="ml-1 font-normal text-faint">
            这一步才会写文件、重启中继客户端；平时不用展开
          </span>
        </summary>
        <div className="mt-2 space-y-3">
      {/* ------------------------------ 拓扑图（最容易搞错的那件事先讲） */}
      <div className="rounded-xl border border-line bg-elevated/60 px-3.5 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <ArrowRightLeft size={13} className="text-accent" />
          <span className="text-[12.5px] font-semibold">中继是怎么走的</span>
          <Badge tone="neutral">不需要三台服务器</Badge>
          <Badge tone={writable ? 'accent' : 'neutral'}>
            {writable ? '可加映射 · 可应用' : '当前只能看'}
          </Badge>
          <div className="ml-auto flex items-center gap-1.5">
            {relayHelp('server')}
            {relayHelp('apply')}
            <button className="btn-ghost btn-sm" onClick={() => void load()}>
              <RefreshCw size={12} /> 刷新
            </button>
          </div>
        </div>
        <div className="mt-2 overflow-x-auto rounded-lg border border-line bg-surface px-3 py-2 font-mono text-[11.5px] leading-relaxed">
          <span className="text-muted">你的电脑</span>
          <span className="mx-1 text-faint">──(</span>
          <span className="text-accent">Hysteria2 隧道</span>
          <span className="text-faint">)──&gt;</span>
          <span className="ml-1 text-ink">{server.addr || '<服务端>'}</span>
          <span className="mx-1 text-faint">──&gt;</span>
          <span className="text-ink">
            {mappings.length ? (mappings[0].remote || '<目标地址>') : '<目标地址>'}
          </span>
          {mappings.length > 1
            ? <span className="ml-1 text-faint">等 {mappings.length} 个目标</span> : null}
        </div>
        <div className="mt-1.5 flex items-start gap-1 text-[11px] leading-relaxed text-warn">
          <AlertTriangle size={11} className="mt-[2px] shrink-0" />
          <span>
            <b>目标地址以服务端视角填写</b>：{wizard?.topology.note
              || '127.0.0.1:22 是服务端自己的端口，10.0.0.6:80 是服务端内网里的机器。'}
            这里说的"服务端"就是上面那个 Hysteria2 服务端，<b>不是</b>你眼前这台电脑。
          </span>
        </div>

        {/* 「这是什么」——默认折叠：不占版面，但用户一问"两套密码怎么填"就能在这里看到答案 */}
        <details className="mt-2 rounded-lg border border-line bg-surface px-2.5 py-2">
          <summary className="cursor-pointer text-[11.5px] font-medium">
            这是什么？（默认折叠：两套认证，但客户端只在最外层填一次）
          </summary>
          <div className="mt-1 space-y-1 text-[11px] leading-relaxed text-muted">
            <div>
              <b className="text-ink">第一套：隧道认证</b> = 客户端连服务端时那个 Hysteria2 节点自己的
              auth / obfs / ECH —— 就是<b>第 1 步</b>配的那一份，客户端只填这一次。
            </div>
            <div>
              <b className="text-ink">第二套：目标自己的认证</b>（目标端口本身也是个 Hysteria2/socks 时才有）——
              <b>不填在这里</b>：中继只把 TCP/UDP 字节流搬到目标端口，<b>不解析、也不使用</b>它的认证；
              等你用这个本地端口时，由你的应用自己填终点的账号密码。
            </div>
            <div>
              所以中继配置里永远只有<b>一个</b> auth。UDP 目标另说：走 udpForwarding，
              需要目标侧配合，成功率取决于链路（详见 <span className="font-mono">docs/14-relay-explained.md</span>）。
            </div>
          </div>
        </details>
        {!writable && ops?.reason && (
          <div className="mt-2 rounded-lg border border-warn/25 bg-warn-soft px-2.5 py-1.5 text-[11px] leading-relaxed text-warn">
            写操作已置灰：{ops.reason}
          </div>
        )}
      </div>

      {/* ------------------------------ 三步指示器 */}
      <div className="flex flex-wrap items-center gap-1.5">
        {steps.map((s, i) => (
          <div key={s.id} className="flex items-center gap-1.5">
            <button onClick={() => goStep(s.index)}
              className={clsx('flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[11.5px] transition-colors',
                step === s.index ? 'border-accent bg-accent-soft text-accent-ink'
                  : 'border-line bg-surface text-muted hover:text-ink')}>
              <span className={clsx('flex h-4 w-4 items-center justify-center rounded-full text-[10px]',
                s.status === 'done' ? 'bg-ok text-white'
                  : s.status === 'blocked' ? 'bg-danger text-white'
                    : s.status === 'warn' ? 'bg-warn text-white' : 'bg-line-strong text-ink')}>
                {s.status === 'done' ? <Check size={9} /> : s.index}
              </span>
              {s.label}
              <Badge tone={STEP_TONE[s.status]}>{STEP_LABEL[s.status]}</Badge>
            </button>
            {i < steps.length - 1 && <ArrowRight size={11} className="text-faint" />}
          </div>
        ))}
        {wizard?.completed && <Badge tone="ok" dot>三步都完成了</Badge>}
        {!wizard?.completed && currentStep <= 3 && (
          <span className="text-[11px] text-faint">下一步：第 {currentStep} 步</span>
        )}
      </div>

      {/* ============================== 第 1 步：中继服务端 */}
      {step === 1 && (
        <Card>
          <CardHeader title="1. 中继服务端（连哪台 Hysteria2）" dense
            icon={<ArrowRight size={13} />}
            subtitle="可直接编辑：写的是 relay-server.conf（kctl server relay server set，备份+原子写+幂等）"
            right={<div className="flex items-center gap-1.5">
              {relayHelp('server')}{relayHelp('import')}
            </div>} />
          <div className="space-y-2.5 p-3">
            {/* ---------- 当前状态（真相 = relay-server.conf） ---------- */}
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              <KV2 k="地址" v={(srvResult || srv)?.addr || server.addr || '—'} mono />
              <KV2 k="认证" v={((srvResult || srv)?.auth_set ?? server.auth_set)
                ? '已设置（不显示明文）' : '未设置'} />
              <KV2 k="SNI" v={(srvResult || srv)?.sni || server.sni || '—'} mono />
              <KV2 k="relay-server.conf" v={(srvResult || srv)?.present
                ? '已存在' : '不存在（还没写过）'} />
            </div>
            {(wizard?.server_conflict?.length ?? 0) > 0 && (
              <div className="rounded-lg border border-warn/30 bg-warn-soft px-2.5 py-2 text-[11px] leading-relaxed text-warn">
                <div className="font-medium">两份数据对不上，以 `relay server show` 为准：</div>
                <ul className="mt-0.5 space-y-0.5">
                  {(wizard?.server_conflict || []).map((x, i) => <li key={i}>· {x}</li>)}
                </ul>
              </div>
            )}
            {((srvResult || srv)?.fallback?.used ?? false) && (
              <div className="rounded-lg border border-line bg-elevated/50 px-2.5 py-2 text-[11px] leading-relaxed text-muted">
                现在没有 relay-server.conf，展示的是<b>回退值</b>（本机 default 节点）：
                <span className="ml-1 font-mono">{(srvResult || srv)?.fallback?.source || '—'}</span>
                —— 这正是以前第 1 步"一片空白"的根因（内核那时没有写 relay-server.conf 的命令）。
              </div>
            )}

            {/* ---------- 编辑表单（保存 = kctl server relay server set） ---------- */}
            <div className="rounded-xl border border-line bg-elevated/30 p-2.5">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-1.5">
                <div className="text-[11.5px] font-semibold">编辑中继服务端</div>
                <div className="flex items-center gap-1.5">
                  {(srvResult || srv)?.ops?.ops?.set === false && (
                    <Badge tone="warn" dot>{(srvResult || srv)?.ops?.reason || '这台机器的 kctl 不支持写'}</Badge>
                  )}
                  {srvResult && (
                    <Badge tone={srvResult.changed ? 'ok' : 'neutral'} dot>
                      {srvResult.changed ? '已写入（有变更）' : '内容未变（幂等）'}
                    </Badge>
                  )}
                </div>
              </div>
              <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                <Field label={<span className="flex items-center gap-1">服务端地址（IP:端口）{relayHelp('server')}</span>}>
                  <input className="input h-8 w-full font-mono text-[11.5px]" value={fAddr}
                    placeholder="127.0.0.1:443（中继客户端连的对端）"
                    onChange={(e) => setFAddr(e.target.value)} />
                </Field>
                <Field label="认证密码" hint="留空 = 不改（内核会保留原值）">
                  <input className="input h-8 w-full font-mono text-[11.5px]" value={fAuth}
                    type="password" autoComplete="new-password"
                    placeholder={((srvResult || srv)?.auth_set) ? '已设置：留空保持不变' : 'Hysteria2 节点的 auth 密码'}
                    onChange={(e) => setFAuth(e.target.value)} />
                </Field>
                <Field label="SNI（伪装域名）" hint="留空 = 不改">
                  <input className="input h-8 w-full font-mono text-[11.5px]" value={fSni}
                    placeholder="example.com"
                    onChange={(e) => setFSni(e.target.value)} />
                </Field>
              </div>
              <div className="mt-2 grid gap-2 sm:grid-cols-2">
                <Field label={<span className="flex items-center gap-1">
                  从我的节点导入 {relayHelp('import')}</span>}
                  hint="选节点 = 让内核自己抄 127.0.0.1:首端口 + auth + 证书 SAN，并记住 RS_NODE（渲染时靠它抄 obfs/ECH/跳跃）">
                  <select className="input h-8 w-full text-[11.5px]" value={fNode || importNode}
                    disabled={view.nodes.length === 0}
                    onChange={(e) => {
                      const n = e.target.value
                      setImportNode(n); setServerProbe(null)
                      setFNode(n)
                      const node = view.nodes.find(x => x.name === n)
                      if (node) {
                        // 地址/SNI 先在表单里预览，保存时仍由内核从节点 yaml 精确抄一遍
                        const first = firstPortOf(node)
                        if (first) setFAddr(`127.0.0.1:${first}`)
                        if (node.sni) setFSni(node.sni)
                      }
                    }}>
                    <option value="">（不导入，手工填地址/认证/SNI）</option>
                    {view.nodes.map(n => (
                      <option key={n.name} value={n.name}>
                        {n.name} {n.active ? '· 运行中' : '· 未运行'}
                      </option>
                    ))}
                  </select>
                </Field>
                <div className="flex items-end gap-1.5">
                  <button className="btn-primary btn-sm" disabled={srvBusy
                    || (srvResult || srv)?.ops?.ops?.set === false}
                    title={(srvResult || srv)?.ops?.ops?.set === false
                      ? ((srvResult || srv)?.ops?.reason || '不支持')
                      : '保存到 relay-server.conf（内核先备份，备份失败就拒绝写；内容没变则幂等跳过）'}
                    onClick={() => void saveServer()}>
                    {srvBusy ? <Spinner /> : <Check size={12} />} 保存
                  </button>
                  <button className="btn-outline btn-sm" disabled={srvBusy}
                    onClick={() => { void loadServer(); setSrvResult(null); setFErr('') }}>
                    <RefreshCw size={12} /> 重新读
                  </button>
                </div>
              </div>
              {fErr && (
                <div className="mt-2 rounded-lg border border-bad/25 bg-bad-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-bad">
                  内核拒绝了这次写入：{fErr}
                </div>
              )}
              {srvErr && !fErr && (
                <div className="mt-2 rounded-lg border border-warn/25 bg-warn-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-warn">
                  读不到 relay-server.conf：{srvErr}
                </div>
              )}
              {srvResult && (
                <div className="mt-2 rounded-lg border border-ok/25 bg-ok-soft/50 px-2.5 py-2 text-[11.5px] leading-relaxed">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge tone="ok" dot>{srvResult.changed ? '已写入 relay-server.conf' : '内容未变（幂等）'}</Badge>
                    <span className="font-mono text-[10.5px] text-muted">{srvResult.conf_file}</span>
                  </div>
                  {srvResult.backup && (
                    <div className="mt-1 text-[10.5px] text-faint">
                      写前备份：<span className="font-mono">{srvResult.backup}</span>
                    </div>
                  )}
                  <div className="mt-1 text-[11px] text-warn">
                    ⚠ 只改了文件，<b>还没生效</b>：必须去第 3 步点「应用」重新生成 client-relay.yaml
                    并重启中继客户端（{srvResult.service?.unit || 'hysteria-relayclient.service'}）。
                  </div>
                </div>
              )}
            </div>

            {/* 只有一个「从我的节点导入」下拉：它同时负责
                ① 预填地址/SNI ② 保存时作为 --from-node 交给内核精确抄 ③ 下面这张摘要卡。
                以前这里还有第二个同名下拉（只切摘要、不影响保存），用户分不清哪个生效。 */}
            <div className="grid gap-2 sm:grid-cols-2">
              <div>
                <Field label={<span className="flex items-center gap-1">
                  手工核对服务端地址（IP:端口）{relayHelp('probe')}</span>}
                  hint="用来核对/探测" >
                  <div className="flex gap-1.5">
                    <input className="input h-8 w-full font-mono text-[11.5px]" value={manualAddr}
                      placeholder="1.2.3.4:443"
                      onChange={(e) => { setManualAddr(e.target.value); setServerProbe(null) }} />
                    <button className="btn-outline btn-sm shrink-0"
                      disabled={!manualAddr || busy === 'probe-server'}
                      onClick={() => void probeRemote(manualAddr, 'udp', 'server')}>
                      {busy === 'probe-server' ? <Spinner /> : <Wand2 size={12} />} 探测
                    </button>
                  </div>
                </Field>
                <div className="mt-1 text-[10.5px] leading-relaxed text-faint">
                  服务端走 UDP（QUIC），所以这里只能证明「去程包已发出」，不代表一定通。
                </div>
              </div>
            </div>

            {pickedNode && (
              <div className="rounded-lg border border-line bg-surface p-2.5">
                <div className="flex flex-wrap items-center gap-1.5 text-[11.5px]">
                  <span className="font-medium">{pickedNode.name}</span>
                  <Badge tone={pickedNode.active ? 'ok' : 'neutral'}>
                    {pickedNode.active ? '运行中' : pickedNode.state || '未运行'}
                  </Badge>
                  <span className="font-mono text-[10.5px] text-faint">
                    {nodeAddr(pickedNode) || pickedNode.listen || '—'}
                  </span>
                  <span className="text-faint">·</span>
                  <span className="text-muted">SNI {pickedNode.sni || '—'}</span>
                  <span className="text-faint">·</span>
                  <span className="text-muted">
                    认证 {pickedNode.auth_summary?.password_set ? '已设置' : '未设置'}
                  </span>
                  <span className="text-faint">·</span>
                  <span className="text-muted">
                    obfs {pickedNode.obfs?.enabled
                      ? (pickedNode.obfs.type || 'salamander') : '未开'}
                  </span>
                  <span className="text-faint">·</span>
                  <span className="text-muted">
                    ECH {pickedNode.ech?.enabled
                      ? `已开${pickedNode.ech.public_name ? `（${pickedNode.ech.public_name}）` : ''}`
                      : '未开'}
                  </span>
                  {pickedNode.hop?.enabled && (
                    <>
                      <span className="text-faint">·</span>
                      <span className="text-muted">跳跃 {pickedNode.hop.range}</span>
                    </>
                  )}
                </div>
                <div className="mt-1 text-[10.5px] leading-relaxed text-faint">
                  摘要来自 kctl server nodes（只报"有没有设"，不显示密码）；生成配置时
                  obfs / ECH / 端口跳跃都会从这个节点的 yaml 抄进 client-relay.yaml。
                </div>
              </div>
            )}

            {serverProbe && <ProbeBanner result={serverProbe} />}

            <div className="flex items-center justify-between">
              <div className="text-[11px] text-faint">
                relay-server.conf：{data.present ? '存在' : '不存在'}
                {server.node ? ` · 目标节点 ${server.node}` : ''}
              </div>
              <button className="btn-primary btn-sm" onClick={() => goStep(2)}>
                下一步：映射表 <ArrowRight size={12} />
              </button>
            </div>
          </div>
        </Card>
      )}

      {/* ============================== 第 2 步：映射表 */}
      {step === 2 && (
        <Card>
          <CardHeader title="2. 映射表（本地端口 → 服务端视角的目标）" dense
            icon={<ArrowRightLeft size={13} />}
            subtitle="来自 kctl server relay mapping list --json · 增删只改 relay.conf，不重启"
            right={<div className="flex items-center gap-1.5">
              {relayHelp('localhost')}{relayHelp('remote')}{relayHelp('proto')}{relayHelp('enabled')}
            </div>} />
          <div className="space-y-2.5 p-3">
            {/* ---------- 用我的场景生成配置：3 个问题 → 「CC 上填什么」 ----------
                真实场景：CC ──HY2 隧道──> RN ──> 目标:端口（它本身也可能是 HY2 节点）。
                两套认证彼此独立；这里只决定**外层的本地端口 + 服务端视角的远端地址**。 */}
            <div className="rounded-xl border border-accent/30 bg-accent-soft/25 p-2.5">
              <div className="flex flex-wrap items-center gap-1.5">
                <Lightbulb size={12} className="text-accent" />
                <span className="text-[11.5px] font-semibold">用我的场景生成配置</span>
                <span className="text-[10.5px] text-faint">
                  回答 3 个问题，直接得到「客户端上该填的本地端口 + 远端地址」
                </span>
                <button className="btn-ghost btn-sm ml-auto" onClick={() => setScOpen((v) => !v)}>
                  {scOpen ? '收起' : '展开'}
                </button>
              </div>
              {scOpen && (
                <div className="mt-2 space-y-2">
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                    <Field label="① 目标在哪个网段可达？"
                      hint="'服务端本机'= 目标只监听 127.0.0.1；'服务端内网'= 服务端能直连的另一台机器">
                      <select className="input h-8 w-full text-[11.5px]" value={scReach}
                        onChange={(e) => setScReach(e.target.value as RelayReach)}>
                        {RELAY_REACH_OPTIONS.map(o => (
                          <option key={o.id} value={o.id}>{o.label}</option>
                        ))}
                      </select>
                    </Field>
                    {scReach !== 'server-local' && (
                      <Field label={scReach === 'server-lan' ? '目标的（内网）地址' : '目标的公网地址'}
                        hint={scReach === 'server-lan'
                          ? '必须是**服务端**能直连的内网 IP（不是客户端的内网）'
                          : '必须是**服务端**能解析/连到的公网地址（不是客户端的地址）'}>
                        <input className="input h-8 w-full font-mono text-[11.5px]" value={scHost}
                          placeholder={scReach === 'server-lan' ? '10.0.0.6' : 'node2.example.com'}
                          onChange={(e) => setScHost(e.target.value)} />
                      </Field>
                    )}
                    <Field label="② 目标端口是什么协议？"
                      hint="Hysteria2 自己走 UDP，但被中继的**目标**可以是 TCP（网页/面板/SSH/数据库）">
                      <select className="input h-8 w-full text-[11.5px]" value={scProto}
                        onChange={(e) => setScProto(e.target.value as 'tcp' | 'udp')}>
                        <option value="tcp">tcp（网页/面板/SSH/数据库）</option>
                        <option value="udp">udp（DNS/NTP/游戏/QUIC）</option>
                      </select>
                    </Field>
                    <Field label="目标端口" hint="目标服务真正监听的那个端口（不是本地端口）">
                      <input className="input h-8 w-full font-mono text-[11.5px]" value={scPort}
                        placeholder="443" inputMode="numeric"
                        onChange={(e) => setScPort(e.target.value.replace(/[^0-9]/g, ''))} />
                    </Field>
                    <Field label="③ 目标本身要不要认证？"
                      hint="选完会告诉你：目标那套账号密码**不填在这里**（中继不解析它）">
                      <select className="input h-8 w-full text-[11.5px]" value={scAuth}
                        onChange={(e) => setScAuth(e.target.value as RelayTargetAuth)}>
                        <option value="none">不需要认证（普通服务/面板）</option>
                        <option value="own">要认证（它本身也是个 Hysteria2/socks 代理）</option>
                      </select>
                    </Field>
                  </div>

                  <div className={clsx('rounded-lg border px-2.5 py-2 text-[11px] leading-relaxed',
                    scPlan.ok ? 'border-ok/30 bg-ok-soft/40' : 'border-line bg-surface')}>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={scPlan.ok ? 'ok' : 'neutral'} dot>
                        {scPlan.ok ? '照这个填' : '还差输入'}
                      </Badge>
                      <span className="font-mono text-[11px]">{scenarioSummary(scPlan)}</span>
                    </div>
                    {!scPlan.ok && (
                      <ul className="mt-1 space-y-0.5 text-muted">
                        {scPlan.missing.map((x, i) => <li key={i}>· 缺：{x}</li>)}
                      </ul>
                    )}
                    {scPlan.ok && (
                      <div className="mt-1 space-y-1 text-muted">
                        {scPlan.steps.map((x, i) => <div key={i}>{i + 1}. {x}</div>)}
                        {scPlan.warnings.map((x, i) => (
                          <div key={`w${i}`} className="text-warn">· {x}</div>
                        ))}
                        <div className="rounded border border-line bg-surface px-2 py-1">
                          <b className="text-ink">目标自己的账号密码：不用填在这里。</b>
                          <span className="ml-1">{scPlan.authNote}</span>
                        </div>
                        <div className="text-faint">{scPlan.protoNote}</div>
                        <button className="btn-primary btn-sm mt-1"
                          disabled={!canAdd || !!busy || proto === scPlan.proto
                            && local === String(scPlan.localPort) && remote === scPlan.remoteAddr}
                          title={canAdd ? '把建议值填进下面的「添加一行」表单（不自动写入）'
                            : (ops?.reason || '当前不可写')}
                          onClick={() => {
                            setLocal(String(scPlan.localPort))
                            setRemote(scPlan.remoteAddr)
                            setProto(scPlan.proto)
                            setNotice(`已填入表单：${scPlan.proto} ${scPlan.localAddr} → ${scPlan.remoteAddr}`
                              + '（核对后再点「添加这一行」，本步不写任何文件）')
                          }}>
                          <Wand2 size={12} /> 填入下面的表单
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>

            {mappings.length === 0 ? (
              <EmptyState compact icon={<ArrowRightLeft size={16} />}
                title="还没有映射"
                hint="至少加一条：本地端口（你电脑上监听）→ 远端地址（从服务端看）。加完再点「应用」。" />
            ) : (
              <div className="overflow-x-auto rounded-lg border border-line">
                <table className="table">
                  <thead>
                    <tr>
                      <th className="w-10">#</th>
                      <th>本地端口</th>
                      <th>远端（服务端视角）</th>
                      <th className="w-16">协议</th>
                      <th className="w-24">状态</th>
                      <th className="w-44">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {mappings.map((m) => {
                      const key = `${m.index}-${m.local}-${m.remote}`
                      const pr = probes[key]
                      return (
                        <tr key={key}>
                          <td className="tabular-nums text-faint">{m.index}</td>
                          <td className="font-mono text-[11px]">{m.local || '—'}</td>
                          <td className={clsx('font-mono text-[11px]',
                            m.malformed ? 'text-warn' : 'text-muted')}>
                            {m.remote || (m.malformed ? '（这一行格式不完整）' : '—')}
                          </td>
                          <td><span className="tag">{m.proto || '—'}</span></td>
                          <td>
                            {m.enabled
                              ? <Badge tone="ok" dot>已写入配置</Badge>
                              : <Badge tone="warn" dot>未应用</Badge>}
                          </td>
                          <td>
                            <div className="flex items-center gap-1">
                              <button className="btn-ghost btn-sm"
                                disabled={busy === `probe-${key}`}
                                onClick={() => void probeRemote(
                                  m.remote, (m.proto === 'udp' ? 'udp' : 'tcp'), key)}>
                                {busy === `probe-${key}` ? <Spinner /> : <Wand2 size={12} />}
                                探测可达性
                              </button>
                              <button className="btn-ghost btn-sm text-danger"
                                disabled={!canRemove || busy === `del-${m.index}`}
                                title={writable ? '删除这一条（不重启，删完要点应用）'
                                  : (ops?.reason || '当前不可写')}
                                onClick={() => askRemove(m)}>
                                {busy === `del-${m.index}` ? <Spinner /> : <Trash2 size={12} />}
                                删除
                              </button>
                            </div>
                            {pr && <div className="mt-1"><ProbeBanner result={pr} compact /></div>}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}

            {/* 添加一行 */}
            <div className="rounded-lg border border-dashed border-line-strong p-2.5">
              <div className="mb-2 flex items-center gap-1.5">
                <Plus size={12} className="text-accent" />
                <span className="text-[11.5px] font-medium">添加一行</span>
                <span className="text-[10.5px] text-faint">只写 relay.conf，不重启；写完记得点「应用」</span>
              </div>
              <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                <Field label={<span className="flex items-center gap-1">
                  本地端口{relayHelp('localhost')}</span>}>
                  <div className="flex gap-1.5">
                    <input className="input h-8 w-full font-mono text-[11.5px]" value={local}
                      placeholder="18080 或 0.0.0.0:18080"
                      onChange={(e) => setLocal(e.target.value)} />
                    <button className="btn-outline btn-sm shrink-0"
                      disabled={!canAdd || busy === 'pick'}
                      title="让内核只读探测一个当前空闲端口"
                      onClick={() => void pickFreePort()}>
                      {busy === 'pick' ? <Spinner /> : <Wand2 size={12} />} 自动挑一个空闲
                    </button>
                  </div>
                </Field>
                <Field label={<span className="flex items-center gap-1">
                  远端地址（服务端视角）{relayHelp('remote')}</span>}>
                  <input className="input h-8 w-full font-mono text-[11.5px]" value={remote}
                    placeholder="127.0.0.1:22"
                    onChange={(e) => setRemote(e.target.value)} />
                </Field>
                <Field label={<span className="flex items-center gap-1">
                  协议{relayHelp('proto')}</span>}>
                  <select className="input h-8 w-full text-[11.5px]" value={proto}
                    onChange={(e) => setProto(e.target.value as 'tcp' | 'udp')}>
                    <option value="tcp">tcp（网页/面板/SSH/数据库）</option>
                    <option value="udp">udp（DNS/NTP/游戏/QUIC）</option>
                  </select>
                </Field>
                <div className="flex items-end">
                  <button className="btn-primary btn-sm w-full"
                    disabled={!canAdd || !local || !remote || busy === 'add'}
                    title={writable ? '加一条映射（不重启）' : (ops?.reason || '当前不可写')}
                    onClick={() => void addMapping()}>
                    {busy === 'add' ? <Spinner /> : <Plus size={12} />} 添加这一行
                  </button>
                </div>
              </div>
              {!canAdd && (
                <div className="mt-1.5 text-[10.5px] leading-relaxed text-warn">
                  添加已置灰：{ops?.reason || '这台机器上的 kctl 没有 mapping add'}
                </div>
              )}
              {formErr && (
                <div className="mt-1.5 rounded-lg border border-danger/25 bg-danger-soft px-2.5 py-1.5 text-[11px] leading-relaxed text-danger">
                  {formErr}
                </div>
              )}
              {notice && (
                <div className="mt-1.5 rounded-lg border border-ok/25 bg-ok-soft px-2.5 py-1.5 text-[11px] leading-relaxed text-ok">
                  {notice}
                </div>
              )}
            </div>

            <div className="flex items-center justify-between">
              <div className="text-[11px] text-faint">
                共 {mappings.length} 条 · 已写入配置 {data.applied_count ?? 0} 条
                {data.pending_apply ? ` · 还有 ${data.pending_count ?? 0} 条没应用` : ''}
              </div>
              <div className="flex gap-1.5">
                <button className="btn-outline btn-sm" onClick={() => goStep(1)}>
                  上一步
                </button>
                <button className="btn-primary btn-sm" onClick={() => goStep(3)}>
                  下一步：应用 <ArrowRight size={12} />
                </button>
              </div>
            </div>
          </div>
        </Card>
      )}

      {/* ============================== 第 3 步：应用 */}
      {step === 3 && (
        <Card>
          <CardHeader title="3. 应用（唯一会重启中继客户端的一步）" dense
            icon={<Zap size={13} />}
            subtitle="生成 client-relay.yaml → 写/更新单元 → 重启 → 轮询确认 active；失败自动回滚"
            right={<div className="flex items-center gap-1.5">{relayHelp('apply')}</div>} />
          <div className="space-y-2.5 p-3">
            <div className="grid gap-2 sm:grid-cols-3">
              <KV2 k="映射" v={`${mappings.length} 条（${mappings.filter(m => m.enabled).length} 条已写入）`} />
              <KV2 k="单元" v={`${service.unit || 'hysteria-relayclient.service'} · ${service.active}`} />
              <KV2 k="写前备份" v="/tmp/hy2-relay-bak（由内核做，失败就拒绝写）" />
            </div>

            {mappings.length === 0 && (
              <div className="rounded-lg border border-line bg-elevated px-2.5 py-2 text-[11.5px] leading-relaxed text-muted">
                现在 <b>0 条映射</b>：点「应用」= 停止并 disable 中继客户端（删完最后一条时的正确终态，
                不是错误）。
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2">
              <button className="btn-primary btn-sm"
                disabled={!canApply || busy === 'apply'}
                title={canApply ? '生成配置并重启中继客户端'
                  : (wizard?.apply_blocked_reason || ops?.reason || '当前不可应用')}
                onClick={() => void applyNow()}>
                {busy === 'apply' ? <Spinner /> : <Zap size={12} />} 应用
              </button>
              <span className="text-[10.5px] leading-relaxed text-faint">
                成功判据不是 systemctl 返回码：要轮询到 active + running + MainPID≠0 并稳定 1.5s。
              </span>
            </div>
            {!canApply && (
              <div className="rounded-lg border border-warn/25 bg-warn-soft px-2.5 py-2 text-[11px] leading-relaxed text-warn">
                应用已置灰：{wizard?.apply_blocked_reason || ops?.reason
                  || '条件不满足（看向导第 1/2 步）'}
              </div>
            )}
            {applyErr && (
              <div className="rounded-lg border border-danger/25 bg-danger-soft px-2.5 py-2 text-[11px] text-danger">
                {applyErr}
              </div>
            )}

            {outcome && <ApplyOutcome outcome={outcome} />}

            <div className="flex items-center justify-between">
              <button className="btn-outline btn-sm" onClick={() => goStep(2)}>上一步</button>
              <span className="text-[10.5px] text-faint">
                想改中继服务端（连哪台 Hysteria2）？回到第 1 步在表单里改并保存，再点「应用」生效
                （也可在控制台面板 2 → 9 → 5 操作）
              </span>
            </div>
          </div>
        </Card>
      )}

      {/* 删除确认：列清楚要删哪一条 + 提醒"要应用才生效" */}
      <Modal open={!!delTarget} onClose={() => setDelTarget(null)}
        title="删除这条中继映射？" width="sm"
        footer={<>
          <button className="btn-ghost btn-sm" onClick={() => setDelTarget(null)}>取消</button>
          <button className="btn-danger btn-sm" disabled={busy === 'del'}
            onClick={async () => {
              const m = delTarget
              if (!m) return
              setBusy('del')
              await removeMapping(m)
              setDelTarget(null)
            }}>
            {busy === 'del' ? <Spinner /> : <Trash2 size={12} />} 删除
          </button>
        </>}>
        {delTarget && (
          <div className="space-y-2 text-[11.5px] leading-relaxed">
            <div className="rounded-lg border border-line bg-surface px-2.5 py-2 font-mono text-[11px]">
              #{delTarget.index} · {delTarget.proto || '—'} · {delTarget.local || '—'}
              {' → '}{delTarget.remote || '—'}
            </div>
            <div className="text-muted">
              删除只改 <span className="font-mono">relay.conf</span>（内核会先备份到
              <span className="font-mono"> /tmp/hy2-relay-bak</span>），<b>不会</b>立刻断开中继：
              要点「应用」才生效。删掉最后一条后应用 = 停止中继客户端。
            </div>
          </div>
        )}
      </Modal>

      {/* ------------------------------ 产物状态（overview 的只读块） */}
      {data.files && (
        <div className="rounded-lg border border-line">
          <div className="border-b border-line px-2.5 py-1.5 text-[10.5px] uppercase tracking-wide text-faint">
            中继的四件产物 / 一个单元（kctl server relay list --json）
          </div>
          <div className="divide-y divide-line/60">
            {Object.entries(data.files).map(([key, f]) => (
              <div key={key} className="flex items-start justify-between gap-2 px-2.5 py-1.5">
                <div className="min-w-0">
                  <div className="text-[11.5px]">{FILE_LABEL[key] ?? key}</div>
                  <div className="truncate font-mono text-[10px] text-faint" title={f.path}>
                    {f.path || '—'}
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  {f.present ? <Badge tone="ok">存在</Badge>
                    : <Badge tone="neutral">不存在</Badge>}
                  {f.active ? (
                    <Badge tone={f.active === 'active' ? 'ok' : 'warn'}>{f.active}</Badge>
                  ) : null}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

        </div>
      </details>

      {loading && <div className="flex items-center gap-1.5 text-[11px] text-faint">
        <Spinner /> 正在刷新…
      </div>}
      {err && <div className="text-[11px] text-danger">刷新失败：{err}</div>}
    </div>
  )
}

const FILE_LABEL: Record<string, string> = {
  relay_conf: 'relay.conf（映射清单）',
  server_conf: 'relay-server.conf（服务端信息）',
  client_config: 'client-relay.yaml（实际配置）',
  unit: 'hysteria-relayclient.service（单元）',
}

function KV2({ k, v, mono }: { k: string; v: string; mono?: boolean }) {
  return (
    <div className="rounded-lg border border-line bg-surface px-2.5 py-1.5">
      <div className="text-[10px] uppercase tracking-wide text-faint">{k}</div>
      <div className={clsx('mt-0.5 text-[11.5px] text-ink', mono && 'font-mono text-[11px]')}>{v}</div>
    </div>
  )
}

function ProbeBanner({ result, compact }: { result: RelayProbeResult; compact?: boolean }) {
  return (
    <div className={clsx('rounded-lg border px-2.5 py-1.5 text-[11px] leading-relaxed',
      result.state_tone === 'ok' ? 'border-ok/25 bg-ok-soft text-ok'
        : result.state_tone === 'warn' ? 'border-warn/25 bg-warn-soft text-warn'
          : 'border-danger/25 bg-danger-soft text-danger')}>
      <span className="font-medium">
        {result.state_label}
      </span>
      <span className="ml-1 font-mono text-[10.5px] opacity-80">
        {result.host}:{result.port}/{result.proto}
      </span>
      {result.evidence && <span className="ml-1 opacity-80">· evidence={result.evidence}</span>}
      {typeof result.elapsed_ms === 'number' && <span className="ml-1 opacity-80">{result.elapsed_ms}ms</span>}
      {!compact && (
        <div className="mt-0.5 text-[10.5px] opacity-90">
          {result.state_what}
          {result.note ? ` ${result.note}` : ''}
          {result.error ? `（${result.error}）` : ''}
        </div>
      )}
      {compact && (result.note || result.error) && (
        <div className="mt-0.5 text-[10px] opacity-90">{result.error || result.note}</div>
      )}
    </div>
  )
}

function ApplyOutcome({ outcome }: { outcome: RelayApplyResult }) {
  const tone = outcome.state_tone === 'ok' ? 'ok'
    : outcome.state_tone === 'warn' ? 'warn' : 'bad'
  return (
    <div className={clsx('rounded-lg border px-2.5 py-2 text-[11.5px] leading-relaxed',
      tone === 'ok' ? 'border-ok/25 bg-ok-soft'
        : tone === 'warn' ? 'border-warn/25 bg-warn-soft' : 'border-danger/25 bg-danger-soft')}>
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge tone={tone} dot>{outcome.state_label}</Badge>
        <span className="font-mono text-[10.5px] opacity-70">{outcome.code}</span>
        {outcome.applied && <Badge tone="ok">已下发</Badge>}
        {outcome.restarted && <Badge tone="ok">已重启</Badge>}
        {outcome.stopped && <Badge tone="warn">已停止（0 条映射）</Badge>}
        {outcome.rolled_back && <Badge tone="warn">已回滚</Badge>}
        <span className="text-[10.5px] opacity-80">
          final_state = <b className="font-mono">{outcome.final_state}</b>
        </span>
      </div>
      {outcome.message && <div className="mt-1 whitespace-pre-wrap">{outcome.message}</div>}

      {outcome.generated?.written && (
        <div className="mt-1.5 rounded-md border border-line/60 bg-surface px-2 py-1.5 font-mono text-[10.5px] text-muted">
          生成配置：tcp {outcome.generated.tcp} · udp {outcome.generated.udp}
          {' · '}server {outcome.generated.server || '—'}
          {outcome.generated.hop ? ` · 跳跃 ${outcome.generated.hop}` : ''}
          {outcome.generated.obfs ? ' · obfs' : ''}
          {outcome.generated.ech ? ' · ECH' : ''}
          {' · '}{outcome.generated.bytes}B · sha256 {outcome.generated.sha256 || '—'}
          <div className="truncate text-faint">{outcome.generated.path}</div>
        </div>
      )}

      {outcome.kernel_error && (
        <div className="mt-1.5">
          <div className="text-[10.5px] font-medium">内核原文（FATAL）</div>
          <pre className="mt-0.5 whitespace-pre-wrap break-all rounded-md bg-ink/80 px-2 py-1.5 font-mono text-[10px] text-white">
            {outcome.kernel_error}
          </pre>
        </div>
      )}
      {outcome.manual_command && (
        <div className="mt-1.5">
          <div className="text-[10.5px] font-medium">手工恢复命令</div>
          <pre className="mt-0.5 whitespace-pre-wrap break-all rounded-md bg-ink/80 px-2 py-1.5 font-mono text-[10px] text-white">
            {outcome.manual_command}
          </pre>
        </div>
      )}
      {(outcome.backup || outcome.failed_config_backup) && (
        <div className="mt-1 font-mono text-[10px] opacity-80">
          {outcome.backup ? `写前备份：${outcome.backup}` : ''}
          {outcome.failed_config_backup
            ? `${outcome.backup ? ' · ' : ''}坏配置另存：${outcome.failed_config_backup}` : ''}
        </div>
      )}
      {outcome.log_tail?.length > 0 && (
        <details className="mt-1.5">
          <summary className="cursor-pointer text-[10.5px] opacity-80">
            日志尾部（{outcome.log_tail.length} 行）
          </summary>
          <pre className="mt-0.5 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded-md bg-ink/80 px-2 py-1.5 font-mono text-[10px] text-white scroll-thin">
            {outcome.log_tail.join('\n')}
          </pre>
        </details>
      )}
      {!outcome.ok && (
        <div className="mt-1 flex items-start gap-1 text-[10.5px]">
          <Info size={10} className="mt-[2px] shrink-0" />
          <span>
            失败不影响已有映射：relay.conf 还在。改好映射（或端口）后重新点「应用」即可。
          </span>
        </div>
      )}
    </div>
  )
}
