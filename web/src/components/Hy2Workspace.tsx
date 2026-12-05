import { useCallback, useEffect, useState } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle, ArrowRightLeft, Info, ListTree, RefreshCw, Route, ShieldQuestion,
} from 'lucide-react'
import { api, type Role } from '../lib/api'
import { Badge, Card, CardHeader, EmptyState, Help, KV, Spinner } from './ui'

/** 口径：帮助文案**全部**转写自内核自己的中文说明书
 *  `hysteria2-core/docs/FEATURES.zh.md`（578 行），每项都标章节号。
 *  用户明确说过"不懂中转这类功能"，所以这里只写大白话：
 *  先「解决什么问题」，再「什么时候别用」，最后一句「风险」。 */

export interface Hy2Feature {
  key: string
  name: string
  section: string
  oneLine: string
  what: string
  when: string
  risk: string
}

export const HY2_FEATURES: Hy2Feature[] = [
  {
    key: 'port-hopping',
    name: '端口跳跃（port hopping）',
    section: '§3.2',
    oneLine: '一次开一整段端口，客户端轮流换着连，抗封锁',
    what: '服务端不只监听一个 UDP 端口，而是监听一整段（例如 30000-31000），'
      + '客户端在这些端口之间定时切换、每次重连换一个口。'
      + '解决的是"单个端口被 QoS／封锁打点"的问题：换端口不用改配置，封锁方很难持续命中。',
    when: '端口经常被墙、UDP 被限速时值得开。别用在：云厂商安全组只能放行少量端口的机器'
      + '（整段都要放行），或者端口跨度开得过大（几万个端口＝上万条防火墙规则）。',
    risk: '安全组只放行首个端口时，跳跃等于没开——客户端连其它端口会全部失败。',
  },
  {
    key: 'obfs',
    name: 'obfs / salamander 混淆',
    section: '§3.3',
    oneLine: '给流量再套一层"乱码"，让包看起来不像 HY2',
    what: '在 QUIC 之外再包一层"乱码化"（salamander 模式），让流量特征不像标准 HY2 握手。'
      + '解决的是"网络能识别 HY2 特征并限速／阻断"的问题。注意它只混淆、不加密，安全性仍靠 TLS。',
    when: '所在网络能识别 HY2 特征时用。别用在本来就很通畅的线路：多一层封装会掉一点性能，'
      + '而且"全随机流量"在某些环境里反而更显眼。',
    risk: '这是单向绑定——服务端改了混淆密码，所有已经分发出去的客户端立刻全部连不上。',
  },
  {
    key: 'ech',
    name: 'ECH（加密 SNI）',
    section: '§3.4',
    oneLine: '把"你访问哪个域名"这段握手信息也加密',
    what: '正常 TLS 握手时你访问的域名（SNI）是明文，middlebox 能看到并据此封锁；'
      + 'ECH 把内层 SNI 也加密，外面只露出一个"外层伪装域名"。解决的是"域名／SNI 被精准封锁"。',
    when: '别用在：① 客户端不是官方 hysteria 内核（mihomo／v2rayN 不认 ech 参数）；'
      + '② 内核版本低于 2.12.3；③ 排障阶段（它会让"连不上"更难查）。',
    risk: '客户端不认 ech 时会"看起来配了却连不上"，报错很难懂——这是最容易被误判成线路问题的一项。',
  },
  {
    key: 'bandwidth',
    name: '带宽 up/down 与 Brutal',
    section: '§3.7',
    oneLine: '填了带宽就按这个速率"硬发"，不因丢包减速',
    what: '带宽不是限速开关，而是告诉对端"我这条线路最快就这么多"。'
      + '填了带宽，该方向就走 Brutal（按设定速率硬发）；不填就走你选的拥塞控制（默认 BBR）。',
    when: '不确定真实带宽时不要乱填——宁小勿大。填得比实际带宽高，Brutal 会一直按这个速率硬发，'
      + '结果是丢包、延迟飙升，比不填还慢。多用户共享／怕被投诉抢带宽时也别开。',
    risk: '方向最容易填反：client.up 是"客户端→服务端"，填反等于上传按下载带宽跑，体验极差。',
  },
  {
    key: 'congestion',
    name: 'congestion（bbr / reno / profile）',
    section: '§3.8',
    oneLine: '没走 Brutal 的方向用哪个拥塞控制算法',
    what: '选拥塞控制算法，决定"遇到拥塞时怎么退让"。注意它只在**该方向没走 Brutal** 时起作用：'
      + '填了带宽的方向永远是 Brutal，congestion 管不到。',
    when: '别指望用它给已经填了带宽的方向调优；官方建议两端设成一致，只改一端效果打折。',
    risk: '老配置里写成 profile: 的其实是无效字段（内核只认 bbrProfile），选了也等于没生效。',
  },
  {
    key: 'forwarding',
    name: '中转（tcpForwarding / udpForwarding）',
    section: '§3.14',
    oneLine: '在本机开个端口，经隧道把流量送到服务器那边某个地址',
    what: '这就是你说的"中转"。在**客户端机器**上监听一个本地端口，把这个端口收到的连接，'
      + '经加密隧道送到服务器那一侧，再由服务器去连你指定的远端地址。'
      + '所以"远端地址"填的是**从服务器看**的地址：127.0.0.1:8080 是服务器自己的 8080，'
      + '10.0.0.6:6600 是服务器内网里的机器。典型用法：把服务器上只监听 127.0.0.1 的面板搬到本地用、'
      + '进服务器内网、借服务器当跳板。',
    when: '别用在：① 你拿 Clash／mihomo 当客户端——它不支持这两个字段；'
      + '② 想"让服务器把别人的流量转发到我这儿"（那是反向隧道／内网穿透，本项目没有这个能力）；'
      + '③ 大流量下载（中转单流没有多路复用优化，比直连慢）。',
    risk: '中继客户端里的"不校验服务端身份"（insecure: true）是写死的；而且改完映射必须重启中继客户端才生效。',
  },
  {
    key: 'relay',
    name: 'relay（中继的四件产物 + 服务单元）',
    section: '§3.15',
    oneLine: '中转要用的四个文件和一个 systemd 单元',
    what: '中转背后是四样东西：relay.conf（你要转发哪几对端口）、relay-server.conf（连哪个服务端、'
      + '认证与 SNI）、client-relay.yaml（真正喂给客户端的配置）、hysteria-relayclient.service（独立单元）。'
      + '看懂这四件产物的状态，就知道"我到底配了几条映射、服务端信息齐不齐、单元在不在"。',
    when: '别用它在 Web 里改映射——PCC 只读。要增删映射请进内核的原生菜单（客户端 → 9 中继管理）。',
    risk: '它没有端口占用预检，冲突只会在启动时失败，要去 journalctl -u hysteria-relayclient 看。',
  },
  {
    key: 'shunt',
    name: '分流（acl + outbounds）',
    section: '§3.16',
    oneLine: '按规则决定这条连接走哪个出口',
    what: 'outbounds 是出口清单（直连 / socks5 / http），acl 是规则清单，每条形如"出口(匹配器)"。'
      + '匹配顺序是**自上而下命中第一条**；一条都不命中时走 outbounds 的**第一项**（所以它是默认出口，'
      + '不是"默认直连"）。想"只分流一部分、其余直连"，最后要补一条 direct(all) 之类的兜底。',
    when: '别用在：① 你只有一条线路、也不需要拦截——多一层 ACL 只是多一份配置出错的机会；'
      + '② 想"链式套娃 HY2"——本项目没有 HY2 原生出站，要链得在下游机器跑一个 socks5 上游。',
    risk: '改完会自动重启该节点（断几秒），而且 PCC／面板的校验查不出 ACL 语法错——'
      + '写错可能让节点直接起不来，这是最容易把线上节点改挂的操作。',
  },
  {
    key: 'masquerade',
    name: 'masquerade（伪装反代）',
    section: '§3.13',
    oneLine: '别人用浏览器打开你的域名时，看到的是一个真网站',
    what: '有人直接用浏览器访问 https://<你的域名>:<端口> 时，HY2 会把请求反向代理到另一个真网站，'
      + '让他看到正常网页，不像"这是一台代理服务器"。面板只生成 proxy 模式（内核还支持 file／string，面板不做）。',
    when: '别用在：你没有可用的伪装域名／反代目标；反代目标挂了只会看到 404／502（不影响代理本身可用）。',
    risk: '伪装域名一个值同时决定自签证书、反代地址、客户端 SNI——改一处必须三处一起改，'
      + '等于所有客户端都要重新导入。',
  },
]

const FEATURE_BY_KEY = new Map(HY2_FEATURES.map((f) => [f.key, f]))

/** 一个功能 + 它的「说明」按钮（同一份文案，表格与卡片里复用）。 */
export function Hy2Help({ featureKey }: { featureKey: string }) {
  const f = FEATURE_BY_KEY.get(featureKey)
  if (!f) return null
  return <Help name={f.name} what={f.what} when={f.when} risk={f.risk}
    source={`FEATURES.zh.md ${f.section}`} />
}

/* ------------------------------------------------------------------ 顶部说明条 */
/** 「这个内核是干什么的」：3-4 行，招牌式回答"我在干什么"。
 *  解除只读之后仍要保留"单协议 + 没有客户端订阅"的诚实表达（D-006 修订）。 */
export function Hy2IntroBar({ role }: { role: Role }) {
  return (
    <div className="rounded-xl border border-line bg-elevated/60 px-3.5 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <Info size={13} className="text-accent" />
        <span className="text-[12.5px] font-semibold">这个内核是干什么的</span>
        <Badge tone="accent">单协议内核</Badge>
        <Badge tone="neutral">
          {role === 'client' ? '客户端只能看状态 / 启停，无订阅' : '服务端可管理 · 客户端仅状态'}
        </Badge>
        <Hy2Help featureKey="forwarding" />
      </div>
      <ul className="mt-2 space-y-1 text-[11.5px] leading-relaxed text-muted">
        <li>
          只有一种协议（<span className="font-mono">hysteria2</span>）：没有多协议可切，
          <b className="text-ink">也没有客户端订阅／导入</b>——节点只能一条条粘贴链接或 yaml。
        </li>
        <li>
          服务端在本机开 UDP 端口让别人连进来出网（一个节点＝一份
          <span className="font-mono"> /etc/hysteria/&lt;名&gt;.yaml</span> ＋一个
          <span className="font-mono"> hysteria-server@&lt;名&gt;</span> 单元）；
          客户端连别人的 HY2，在本机开 socks5／http 端口给本机软件用。
        </li>
        <li>
          适合 UDP 容易被限速／封锁的线路（端口跳跃、obfs、按带宽硬发都在这条路上）；
          不适合需要多用户、配额、流量统计或订阅分发的场景（这些它都没有）。
        </li>
        <li>
          与另外三家最大的区别：它是唯一「单协议」的内核，也是唯一没有客户端订阅的内核。
          本页的节点／中继／分流是<b className="text-ink">只读</b>展示，改动仍走内核自己的菜单。
        </li>
      </ul>
    </div>
  )
}

/* ------------------------------------------------------------------ 功能说明列表 */
export function Hy2FeaturesCard() {
  return (
    <Card>
      <CardHeader title="功能说明（写给非专家）" icon={<ShieldQuestion size={13} />} dense
        subtitle={`${HY2_FEATURES.length} 项 · 每项点「说明」看：解决什么问题 / 什么时候别用 / 风险`} />
      <div className="divide-y divide-line">
        {HY2_FEATURES.map((f) => (
          <div key={f.key} className="flex items-start justify-between gap-3 px-4 py-2">
            <div className="min-w-0">
              <div className="text-[12px] font-medium">{f.name}</div>
              <div className="mt-0.5 text-[11px] leading-relaxed text-muted">{f.oneLine}</div>
              <div className="mt-0.5 font-mono text-[10px] text-faint">
                hysteria2-core/docs/FEATURES.zh.md {f.section}
              </div>
            </div>
            <Hy2Help featureKey={f.key} />
          </div>
        ))}
      </div>
    </Card>
  )
}

/* ------------------------------------------------------------------ 后端契约 */
export interface Hy2Node {
  name: string; file: string; listen: string; sni: string
  state: string; active: boolean; unit: string; protocol: string
}
export interface Hy2RelayMapping {
  index: number; line: number; proto: string; listen: string; remote: string; malformed: boolean
}
export interface Hy2Overview {
  kernel: string
  role: string
  available: boolean
  state: string
  reason: string | null
  kctl: string
  nodes: Hy2Node[]
  counts: { nodes: number; nodes_active: number; relay_mappings: number }
  relay: {
    available: boolean; reason: string | null; ready: boolean; count: number
    mappings: Hy2RelayMapping[]
    server: { addr: string; sni: string; auth_set: boolean; source: string }
    files: Record<string, { path: string; present: boolean; active?: string
      enabled?: string; tcp_forwarding?: number; udp_forwarding?: number }>
  }
  shunt: {
    available: boolean; reason: string | null; node: string; file?: string
    listen?: string; mode: string; acl_count: number; acl_syntax: string
    rules: string[]; default_outbound: string
    outbounds: { name: string; type: string; addr: string
      has_username: boolean; has_password: boolean }[]
    outbound_count?: number; note: string
  }
  partial: boolean
  partial_fields: string[]
  notes: string[]
  requested_node?: string
}

const STATE_TEXT: Record<string, string> = {
  active: '运行中', inactive: '已停止', failed: '失败',
  activating: '启动中', deactivating: '停止中', unknown: '未知',
}

const FILE_LABEL: Record<string, string> = {
  relay_conf: 'relay.conf（映射清单）',
  server_conf: 'relay-server.conf（服务端信息）',
  client_config: 'client-relay.yaml（实际配置）',
  unit: 'hysteria-relayclient.service（单元）',
}

/* ------------------------------------------------------------------ 节点与中继 */
export function Hy2NodesRelayTab() {
  const [view, setView] = useState<Hy2Overview | null>(null)
  const [node, setNode] = useState('')
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')

  const load = useCallback(async (nodeName?: string) => {
    setLoading(true)
    try {
      const q = nodeName ? `?node=${encodeURIComponent(nodeName)}` : ''
      const v = await api.get<Hy2Overview>(`/api/client/hysteria2/overview${q}`)
      setView(v)
      setNode(v.shunt?.node || v.nodes[0]?.name || '')
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])  // eslint-disable-line react-hooks/exhaustive-deps

  const relay = view?.relay
  const shunt = view?.shunt

  if (loading && !view) {
    return <div className="flex h-40 items-center justify-center gap-2 text-[12px] text-muted">
      <Spinner /> 正在通过 kctl 只读读取节点 / 中继 / 分流…
    </div>
  }
  if (err) {
    return <Card className="p-4">
      <div className="text-[12.5px] font-medium text-danger">读取失败</div>
      <div className="mt-1 text-[11.5px] leading-relaxed text-muted">{err}</div>
      <button className="btn-outline btn-sm mt-3" onClick={() => void load()}><RefreshCw size={12} /> 重试</button>
    </Card>
  }
  if (!view) return null

  if (!view.available) {
    return (
      <div className="space-y-3">
        <Card>
          <EmptyState icon={<AlertTriangle size={18} />} title="这台机器上没法只读读取 HY2 的结构"
            hint={view.reason || 'kctl 不可用。'}
            action={<button className="btn-outline btn-sm" onClick={() => void load()}>
              <RefreshCw size={12} /> 再试一次</button>} />
          <div className="border-t border-line px-4 py-3 text-[11px] leading-relaxed text-muted">
            为什么不去直接读配置：HY2 的节点、中继、分流分散在
            <span className="font-mono"> /etc/hysteria/*.yaml</span>、
            <span className="font-mono"> relay.conf</span>、
            <span className="font-mono"> client-relay.yaml</span> 和 systemd 单元里，
            PCC 自己去解析等于制造第二套真相。所以这里只认内核自己的
            <span className="kbd mx-1">kctl.sh</span> 只读命令：
            <span className="font-mono"> server nodes / relay list / shunt show</span>。
            {view.kctl ? <div className="mt-1 font-mono text-[10.5px] text-faint">kctl: {view.kctl}</div> : null}
          </div>
        </Card>
      </div>
    )
  }

  return (
    <div className="space-y-3">
      {view.partial && (
        <div className="rounded-lg border border-warn/25 bg-warn-soft px-3 py-2 text-[11.5px] leading-relaxed text-warn">
          有字段没读到（PCC 不做推断，缺的显示为 —）：{view.partial_fields.slice(0, 6).join('；')}
          {view.partial_fields.length > 6 ? ` 等 ${view.partial_fields.length} 项` : ''}
        </div>
      )}

      {/* ---------------- 节点 */}
      <Card>
        <CardHeader title="节点" icon={<ListTree size={13} />} dense
          subtitle={`来自 kctl server nodes --json · ${view.counts.nodes} 个（${view.counts.nodes_active} 运行中）`}
          right={<div className="flex items-center gap-1.5">
            <Hy2Help featureKey="port-hopping" />
            <button className="btn-ghost btn-sm" onClick={() => void load(node)}>
              <RefreshCw size={12} /> 刷新
            </button>
          </div>} />
        {view.nodes.length === 0 ? (
          <EmptyState compact icon={<ListTree size={18} />} title="还没有节点"
            hint={view.reason || 'kctl 读不到节点。节点要在内核自己的菜单里创建（服务端 → 1 多节点管理 → 2 新增节点）。'} />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>名称</th>
                  <th>监听<span className="ml-1 text-[10px] font-normal text-faint">端口 / 端口跳跃</span></th>
                  <th>SNI</th>
                  <th>状态</th>
                  <th>单元</th>
                </tr>
              </thead>
              <tbody>
                {view.nodes.map((n) => (
                  <tr key={n.name} className={clsx(node === n.name && 'bg-accent/5')}>
                    <td className="font-medium">
                      {n.name}
                      {n.name === 'default'
                        ? <span className="ml-1 text-[10px] text-faint">（默认节点）</span> : null}
                    </td>
                    <td className="font-mono text-[11px]">{n.listen || '—'}</td>
                    <td className="font-mono text-[11px] text-muted">{n.sni || '—'}</td>
                    <td>
                      <Badge tone={n.active ? 'ok' : n.state === 'failed' ? 'bad' : 'warn'} dot>
                        {STATE_TEXT[n.state] ?? n.state}
                      </Badge>
                    </td>
                    <td className="max-w-[220px] truncate font-mono text-[10.5px] text-faint" title={n.unit}>
                      {n.unit || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <div className="grid gap-3 lg:grid-cols-2">
        {/* ---------------- 中继 */}
        <Card>
          <CardHeader title="中继（客户端 tcpForwarding / udpForwarding）"
            icon={<ArrowRightLeft size={13} />} dense
            subtitle="来自 kctl server relay list --json · 只读"
            right={<div className="flex items-center gap-1.5">
              <Hy2Help featureKey="forwarding" />
              <Hy2Help featureKey="relay" />
            </div>} />
          <div className="space-y-2 p-3">
            <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
              <span className="text-muted">中继状态</span>
              {relay?.ready ? <Badge tone="ok" dot>就绪</Badge>
                : <Badge tone="warn" dot>未就绪</Badge>}
              <span className="text-faint">·</span>
              <span className="text-muted">映射 <b className="text-ink">{relay?.mappings.length ?? 0}</b> 条</span>
              {relay?.server.addr && (
                <span className="font-mono text-[10.5px] text-faint">{relay.server.addr}</span>
              )}
              {relay?.server.auth_set ? <Badge tone="neutral">认证已设置</Badge>
                : <Badge tone="warn">认证未设置</Badge>}
            </div>

            {relay?.reason && (
              <div className="rounded-lg border border-line bg-elevated px-2.5 py-1.5 text-[11px] leading-relaxed text-muted">
                {relay.reason}
              </div>
            )}

            {relay && relay.mappings.length > 0 && (
              <div className="overflow-x-auto rounded-lg border border-line">
                <table className="table">
                  <thead>
                    <tr><th className="w-10">#</th><th>协议</th><th>本地监听</th><th>远端（从服务器看）</th></tr>
                  </thead>
                  <tbody>
                    {relay.mappings.map((m) => (
                      <tr key={`${m.index}-${m.line}`}>
                        <td className="tabular-nums text-faint">{m.index}</td>
                        <td><span className="tag">{m.proto || '—'}</span></td>
                        <td className="font-mono text-[11px]">{m.listen || '—'}</td>
                        <td className={clsx('font-mono text-[11px]',
                          m.malformed ? 'text-warn' : 'text-muted')}
                          title={m.malformed ? '这一行少于 3 段，面板会静默跳过' : ''}>
                          {m.remote || (m.malformed ? '（这一行格式不完整）' : '—')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <div className="rounded-lg border border-line">
              <div className="border-b border-line px-2.5 py-1.5 text-[10.5px] uppercase tracking-wide text-faint">
                相关文件 / 单元
              </div>
              <div className="divide-y divide-line/60">
                {relay && Object.entries(relay.files).map(([key, f]) => (
                  <div key={key} className="flex items-start justify-between gap-2 px-2.5 py-1.5">
                    <div className="min-w-0">
                      <div className="text-[11.5px]">{FILE_LABEL[key] ?? key}</div>
                      <div className="truncate font-mono text-[10px] text-faint" title={f.path}>
                        {f.path || '—'}
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      {f.present ? <Badge tone="ok">存在</Badge> : <Badge tone="neutral">不存在</Badge>}
                      {f.active ? (
                        <Badge tone={f.active === 'active' ? 'ok' : 'warn'}>{f.active}</Badge>
                      ) : null}
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="text-[10.5px] leading-relaxed text-faint">
              这条链路是"客户端 → 服务器方向"：本机开端口，经隧道送到服务器网络里的地址。
              增删映射仍要进内核原生菜单（客户端 → 9 中继管理），Web 侧只读。
            </div>
          </div>
        </Card>

        {/* ---------------- 分流 */}
        <Card>
          <CardHeader title="分流（acl + outbounds）" icon={<Route size={13} />} dense
            subtitle="来自 kctl server shunt show --name <节点> --json · 只读"
            right={<Hy2Help featureKey="shunt" />} />
          <div className="space-y-2 p-3">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11.5px] text-muted">查看节点</span>
              <select className="input h-7 w-40 text-[11.5px]" value={node}
                onChange={(e) => { setNode(e.target.value); void load(e.target.value) }}>
                {view.nodes.length === 0 && <option value="">（无节点）</option>}
                {view.nodes.map((n) => <option key={n.name} value={n.name}>{n.name}</option>)}
              </select>
              {shunt?.available && (
                <>
                  <Badge tone={shunt.mode === 'direct' ? 'neutral' : 'accent'}>{shunt.mode}</Badge>
                  <span className="text-[11px] text-muted">
                    ACL 规则 <b className="text-ink">{shunt.acl_count}</b> 条
                  </span>
                </>
              )}
            </div>

            {shunt?.reason && (
              <div className="rounded-lg border border-line bg-elevated px-2.5 py-1.5 text-[11px] leading-relaxed text-muted">
                {shunt.reason}
              </div>
            )}

            {shunt?.available && (
              <>
                <div className="grid gap-0 rounded-lg border border-line px-2.5 py-1.5 sm:grid-cols-2">
                  <KV k="默认出口" v={shunt.default_outbound
                    ? <span className="font-mono text-[11px]">{shunt.default_outbound}</span>
                    : <span className="text-faint">—（没有出站）</span>} />
                  <KV k="ACL 语法" v={shunt.acl_syntax || '—'} />
                  <KV k="出站数量" v={String(shunt.outbound_count ?? shunt.outbounds.length)} />
                  <KV k="分流开关" v={shunt.mode === 'direct' ? '未启用' : '已启用'} />
                </div>

                {shunt.rules.length > 0 && (
                  <div className="rounded-lg border border-line">
                    <div className="border-b border-line px-2.5 py-1.5 text-[10.5px] uppercase tracking-wide text-faint">
                      ACL 规则（自上而下命中第一条）
                    </div>
                    <ol className="divide-y divide-line/60">
                      {shunt.rules.slice(0, 8).map((r, i) => (
                        <li key={`${i}-${r}`} className="flex items-start gap-2 px-2.5 py-1.5">
                          <span className="shrink-0 tabular-nums text-[10.5px] text-faint">{i + 1}</span>
                          <span className="min-w-0 break-all font-mono text-[11px]">{r}</span>
                        </li>
                      ))}
                    </ol>
                    {shunt.rules.length > 8 && (
                      <div className="border-t border-line px-2.5 py-1.5 text-[10.5px] text-faint">
                        还有 {shunt.rules.length - 8} 条未展开
                      </div>
                    )}
                  </div>
                )}

                {shunt.outbounds.length > 0 && (
                  <div className="rounded-lg border border-line">
                    <div className="border-b border-line px-2.5 py-1.5 text-[10.5px] uppercase tracking-wide text-faint">
                      出站（第一项就是默认出口）
                    </div>
                    <div className="divide-y divide-line/60">
                      {shunt.outbounds.map((o, i) => (
                        <div key={`${i}-${o.name}`} className="flex items-center justify-between gap-2 px-2.5 py-1.5">
                          <div className="min-w-0">
                            <div className="text-[11.5px]">
                              <span className="font-mono">{o.name}</span>
                              {i === 0 && <span className="ml-1.5 text-[10px] text-accent-ink">默认</span>}
                            </div>
                            <div className="truncate font-mono text-[10px] text-faint">
                              {o.type}{o.addr ? ` · ${o.addr}` : ''}
                            </div>
                          </div>
                          <div className="flex shrink-0 items-center gap-1">
                            {o.has_username && <Badge tone="neutral">有账号</Badge>}
                            {o.has_password && <Badge tone="neutral">有密码</Badge>}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
                <div className="text-[10.5px] leading-relaxed text-faint">
                  {shunt.note || 'ACL 规则自上而下命中第一条；都不命中时走 outbounds 第一项。'}
                  规则与出站都只报"有没有账号/密码"，不回显明文。
                </div>
              </>
            )}

            {!shunt?.available && !shunt?.reason && (
              <div className="text-[11px] text-faint">先选一个节点</div>
            )}
          </div>
        </Card>
      </div>

      {view.notes.length > 0 && (
        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11px] leading-relaxed text-muted">
          {view.notes.map((n, i) => <div key={i}>· {n}</div>)}
        </div>
      )}

    </div>
  )
}
