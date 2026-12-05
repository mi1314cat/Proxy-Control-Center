import { type ReactNode, useCallback, useEffect, useState } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle, ArrowRightLeft, CheckCircle2, Copy, Info, ListTree, Lock, Plus,
  RefreshCw, Route, ShieldQuestion, Sparkles, XCircle,
} from 'lucide-react'
import { api, ApiError, type Role } from '../lib/api'
import { Badge, Card, CardHeader, EmptyState, Field, Help, KV, Modal, Spinner } from './ui'
import {
  explainDomainText, type Hy2Egress,
} from '../lib/hy2Egress'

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

/* ------------------------------------------------------------------ 建节点表单的字段说明 */
/** 建节点表单里每一格的「说明」：与上面 HY2_FEATURES 同一口径（转写自
 *  `FEATURES.zh.md`），但按"我这一格该填什么"重写，并标出章节号。
 *  为什么单独一份：功能说明讲的是"这个功能是干什么的"，表单讲的是"这格怎么填、
 *  填错会怎样"——混在一起两边都不好读。 */
interface FieldHelp {
  name: string
  section: string
  what: string
  when: string
  risk: string
}

const CREATE_HELP: Record<string, FieldHelp> = {
  name: {
    name: '节点名（文件名的一部分）',
    section: '§3.17',
    what: '一个节点 = 一份 /etc/hysteria/<节点名>.yaml + 一个 hysteria-server@<节点名> 单元。'
      + '所以这个名字会变成文件名和 systemd 单元名，建完不能随便改（改等于新建一个节点）。',
    when: '只允许小写字母/数字/下划线/短横线，1-24 位，首字符必须是字母或数字；'
      + '不能用 config / default / hysteria / server 这四个保留名（面板会拒绝）。',
    risk: '重名会直接失败（内核回"节点已存在"）；名字改了，已经分发出去的客户端配置就得重新导入。',
  },
  port: {
    name: '监听端口（UDP）',
    section: '§3.1',
    what: '服务端在这台机器的哪个 UDP 端口等人来连。HY2 走 QUIC，也就是 UDP——不是 TCP。',
    when: '必填，范围 1-65535。面板会随机挑一个 10000-20000 之间、ss 显示没被占用的端口；'
      + '这里先替你摇一个同区间的数字填在框里，不满意可以点「换一个」或直接改。',
    risk: '换端口 = 所有客户端都要重新导入；云厂商安全组/防火墙要放行 UDP，只放行 TCP 等于没开。',
  },
  domain: {
    name: '伪装域名 / 自签证书的 SNI',
    section: '§3.5',
    what: 'HY2 的客户端 SNI 必须等于服务端证书里的域名，否则 QUIC 握手直接报 CRYPTO_ERROR 0x150。'
      + '走自签证书时，这个域名同时决定：自签证书的 CN/SAN、伪装反代地址、客户端导出的 SNI。',
    when: '面板默认从 bing.com / cloudflare.com / microsoft.com / apple.com 里随机挑一个（回车=随机）；'
      + '你也可以填自己的域名。没有域名才需要填证书/私钥路径（二选一）。',
    risk: '随手改这个域名会重签自签证书、客户端 SNI 跟着变——所有客户端都要重新导入。',
  },
  cert: {
    name: '证书与私钥（真证书）',
    section: '§3.5',
    what: '用本机已有的正式证书（Let\'s Encrypt / 商业 CA）时：客户端能正常校验证书链，不用 insecure、'
      + '也不怕中间人。填了证书和私钥，就不用域名走自签了。',
    when: '两个路径必须同时给、必须真实存在且证书没过期。kctl 会把证书复制到 /etc/hysteria/'
      + '（因为 hysteria 用户读不到 /root）。没有正式证书就留空走自签。',
    risk: '自签换真证书（或反过来）→ 所有客户端要重新导入；证书到期要你自己换，面板不做 ACME 自动签发。',
  },
  obfs: {
    name: 'obfs 混淆（salamander）',
    section: '§3.3',
    what: '在 QUIC 之外再包一层"乱码"，让流量特征不像标准 HY2 握手。只混淆、不加密，安全性仍靠 TLS。',
    when: '所在网络能识别 HY2 特征并限速/阻断时才开（面板默认**不开**）。'
      + '密码只能用 A-Z a-z 0-9 . _ ~ + / = -，1-128 位。',
    risk: '这是单向绑定：改了服务端密码，所有已经分发出去的客户端立刻全部连不上。',
  },
  bandwidth: {
    name: '带宽 up/down 与 Brutal',
    section: '§3.7',
    what: '填了带宽，该方向就走 Brutal（按设定速率硬发，不因丢包减速）；不填就走拥塞控制（默认 BBR）。'
      + '服务端 up = 客户端→服务端方向，服务端 down = 服务端→客户端方向。',
    when: '**宁小勿大**：填得比实际带宽高，Brutal 会一直按这个速率硬发，结果是丢包、延迟飙升，比不填还慢。'
      + '要不填就上下一块留空（面板默认就是不设置）。单位可写 100mbps / 2 gbps，只写数字按 mbps。',
    risk: '方向最容易填反：服务端 up 是"客户端上传"的方向，填反等于上传按下载带宽跑，体验极差。',
  },
  hop: {
    name: '端口跳跃（port hopping）',
    section: '§3.2',
    what: '服务端监听一整段 UDP 端口（如 30000-31000），客户端在这些端口间定时切换，封锁方很难持续命中。',
    when: '面板建节点时会问（默认关闭，默认区间 30000-31000）。**但 kctl 的 `server node create` '
      + '不接受跳跃参数**（FEATURES.zh.md §3.2 明确写了「kctl：不支持」），所以这一项在 Web 里只展示、不能填。'
      + '要开跳跃请进内核原生菜单建节点。',
    risk: '安全组只放行首个端口时跳跃等于没开；没有 nft/iptables 时内核起不来或只有首端口可用。',
  },
  congestion: {
    name: '拥塞控制（congestion / BBR profile）',
    section: '§3.8',
    what: '只在"该方向没走 Brutal"时起作用。面板建节点时的默认是选项 1「默认/自动」'
      + '（有 bandwidth=Brutal，没有=BBR），BBR 调优风格默认 standard。',
    when: '**kctl 没有 --congestion 参数**，所以这一项在 Web 里也只展示：实际值由内核默认值决定。'
      + '要选 reno / BBR profile 请进内核原生菜单。',
    risk: '老配置里写成 profile: 的字段是无效的（内核只认 bbrProfile），选了也等于没生效。',
  },
}

function CreateHelp({ field }: { field: keyof typeof CREATE_HELP }) {
  const h = CREATE_HELP[field]
  if (!h) return null
  return <Help name={h.name} what={h.what} when={h.when} risk={h.risk}
    source={`FEATURES.zh.md ${h.section}`} />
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
/** 建节点表单的"规则"与"默认值"：**全部来自后端**（`hy2.CREATE_DEFAULTS` /
 *  `hy2.CREATE_CONSTRAINTS`，源头是 hy2-panel-b.sh 里"直接回车"的默认与
 *  kctl.sh 的真实参数表）。前端不写死这些数字，避免两处漂移。 */
export interface Hy2CreateDefaults {
  name_template: string
  port_min: number
  port_max: number
  hop_range: string
  obfs: boolean
  ech: boolean
  bandwidth: string
  congestion: string
  bbr_profile: string
  masq_domains: string[]
}
export interface Hy2CreateConstraints {
  name_re: string
  name_max: number
  reserved_names: string[]
  port_min: number
  port_max: number
  domain_re: string
  obfs_re: string
  bandwidth_field_re: string
  unsupported_fields: string[]
}
export interface Hy2CreateView {
  available: boolean
  reason: string
  requires_root: boolean
  defaults: Hy2CreateDefaults
  constraints: Hy2CreateConstraints
  notes: string[]
  kctl?: string
  options?: string[]
}
export interface Hy2CreatedNode {
  name: string; file: string; cert: string; key: string; sni: string
  port: number; obfs: boolean; bandwidth: string; unit: string
  unit_template: boolean; started: boolean; client_yaml: string
}
export interface Hy2CreateResult {
  ok: boolean
  node: Hy2CreatedNode
  kctl: { code: string; message: string; duration_ms: number }
  command: string[]
  notes: string[]
}
export interface Hy2CertCandidate {
  domain: string; cert_path: string; key_path: string
  days_left: number | null; trusted_ca: boolean; self_signed: boolean; source_dir: string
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
  /** 「出站与分流」Tab 的展示模型（后端 shunt_display 收敛好的，前端只画） */
  egress: Hy2Egress
  partial: boolean
  partial_fields: string[]
  notes: string[]
  requested_node?: string
  /** 建节点能不能用 + 表单默认值/校验规则（后端唯一真源） */
  create: Hy2CreateView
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

/* ------------------------------------------------------------------ 新建节点 */
/** 「默认：xxx」这一行小字：用户反馈"终端里每一步都有默认值，Web 里也要有"。
 *  默认值一律来自后端 `create.defaults`（= 面板 hy2-panel-b.sh 里回车即用的值），
 *  并且**显示在界面上**而不是塞进 placeholder —— placeholder 会随输入消失，用户看不到。 */
function DefaultLine({ children }: { children: ReactNode }) {
  return (
    <div className="mt-1 flex items-start gap-1 text-[10.5px] leading-relaxed text-faint">
      <Sparkles size={10} className="mt-[2px] shrink-0" />
      <span className="min-w-0">{children}</span>
    </div>
  )
}

type CertMode = 'self' | 'existing' | 'manual'

interface CreateForm {
  name: string; port: string; domain: string
  certMode: CertMode; cert: string; key: string
  certPick: string
  obfs: string; bwUp: string; bwDown: string
}

function _pad2(n: number) { return String(n).padStart(2, '0') }

/** 默认节点名：与面板 `node_add` 同规则（`hnode` + 时+分），撞名时再接两位随机。 */
function defaultNodeName(d: Hy2CreateDefaults, taken: string[]): string {
  const now = new Date()
  const base = d.name_template.replace('{hhmm}', `${_pad2(now.getHours())}${_pad2(now.getMinutes())}`)
  if (!taken.includes(base)) return base
  for (let i = 0; i < 20; i += 1) {
    const cand = `${base}-${_pad2(Math.floor(Math.random() * 100))}`.slice(0, 24)
    if (!taken.includes(cand)) return cand
  }
  return base
}

/** 默认端口：面板 `generate_port` 的同区间随机（10000-20000），摇到占用由内核兜底。 */
function randomPort(d: Hy2CreateDefaults): string {
  const span = Math.max(1, d.port_max - d.port_min + 1)
  return String(d.port_min + Math.floor(Math.random() * span))
}

function randomDomain(d: Hy2CreateDefaults): string {
  const list = d.masq_domains ?? []
  return list.length ? list[Math.floor(Math.random() * list.length)] : ''
}

function emptyForm(d: Hy2CreateDefaults, taken: string[], certs: Hy2CertCandidate[]): CreateForm {
  const usable = certs.length > 0
  return {
    name: defaultNodeName(d, taken),
    port: randomPort(d),
    domain: randomDomain(d),
    // 打开表单时先按面板 ask_cert 的默认（选项 1 = 自签）；证书候选拉回来之后，
    // 如果本机有可用的正式证书，openModal 会把默认切成「本机已有证书」并预选第一个。
    certMode: 'self',
    cert: usable ? certs[0].cert_path : '',
    key: usable ? certs[0].key_path : '',
    certPick: usable ? certs[0].cert_path : '',
    obfs: '',
    bwUp: '',
    bwDown: '',
  }
}

function validateForm(f: CreateForm, c: Hy2CreateConstraints): string[] {
  const errs: string[] = []
  // 名字：正则 + 保留名（与后端 hy2.validate_create 同一套，后端会再拒一次）
  if (!f.name.trim()) errs.push('节点名不能为空')
  else if (!new RegExp(c.name_re).test(f.name.trim())) {
    errs.push('节点名只允许小写字母/数字/下划线/短横线，1-24 位，首字符必须是字母或数字')
  } else if (c.reserved_names.includes(f.name.trim())) {
    errs.push(`节点名不能用保留名：${c.reserved_names.join(' / ')}`)
  }
  // 端口：整数 + 范围
  const portRaw = f.port.trim()
  if (!portRaw) errs.push(`端口必须填（${c.port_min}-${c.port_max}）`)
  else if (!/^\d+$/.test(portRaw)) errs.push('端口必须是纯数字')
  else if (Number(portRaw) < c.port_min || Number(portRaw) > c.port_max) {
    errs.push(`端口超出范围 ${c.port_min}-${c.port_max}`)
  }
  // 证书方案
  if (f.certMode === 'self') {
    if (!f.domain.trim()) errs.push('自签证书必须填域名（它同时是证书 SAN 和客户端 SNI）')
    else if (!new RegExp(c.domain_re).test(f.domain.trim())) {
      errs.push('域名不合法：只允许字母/数字/点/短横线，且首尾必须是字母或数字')
    }
  } else {
    if (!f.cert.trim() || !f.key.trim()) errs.push('证书和私钥必须同时填写')
    for (const [label, p] of [['证书', f.cert], ['私钥', f.key]] as const) {
      const v = p.trim()
      if (!v) continue
      if (/\s/.test(v)) errs.push(`${label}路径不能含空白字符`)
      else if (!v.startsWith('/')) errs.push(`${label}路径要写绝对路径（例如 /etc/hysteria/server.crt）`)
    }
  }
  if (f.obfs && !new RegExp(c.obfs_re).test(f.obfs)) {
    errs.push('obfs 密码只能用 A-Z a-z 0-9 . _ ~ + / = - 这些字符，长度 1-128')
  }
  // 带宽：要么都不填，要么都填且格式对（只写数字 = mbps）
  const up = f.bwUp.trim(); const down = f.bwDown.trim()
  if (!!up !== !!down) errs.push('带宽要么不填（走 BBR），要么上下行都填（填了哪个方向就哪个方向走 Brutal）')
  for (const [label, v] of [['上行', up], ['下行', down]] as const) {
    if (v && !new RegExp(c.bandwidth_field_re).test(v.toLowerCase())) {
      errs.push(`${label}带宽格式不对：数字 + bps/kbps/mbps/gbps，或只写数字（按 mbps）`)
    }
  }
  return errs
}

export function Hy2CreateNode({ view, onCreated }:
  { view: Hy2Overview; onCreated: () => void }) {
  const [open, setOpen] = useState(false)
  const [certs, setCerts] = useState<Hy2CertCandidate[]>([])
  const [certNote, setCertNote] = useState('')
  const [form, setForm] = useState<CreateForm>(() => emptyForm(
    view.create.defaults, view.nodes.map((n) => n.name), []))
  const [errs, setErrs] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<Hy2CreateResult | null>(null)
  const [failure, setFailure] = useState<{ code: string; message: string; errors: string[] } | null>(null)

  const c = view.create.constraints
  const d = view.create.defaults
  const set = useCallback(<K extends keyof CreateForm>(k: K, v: CreateForm[K]) => {
    setForm((f) => ({ ...f, [k]: v }))
    setErrs([])
  }, [])

  /* 打开时重新摇默认值 + 拉一次本机证书候选（只有打开表单才扫，避免每次进页面都扫盘） */
  const openModal = useCallback(() => {
    setForm(emptyForm(d, view.nodes.map((n) => n.name), certs))
    setErrs([]); setResult(null); setFailure(null)
    setOpen(true)
    api.get<{ candidates: Hy2CertCandidate[]; reason: string }>(
      '/api/client/hysteria2/node/certificates')
      .then((r) => {
        const list = r.candidates ?? []
        setCerts(list)
        setCertNote(r.reason || '')
        // 默认证书方案：有可用正式证书就用第一个（certs.py 已按"有私钥 + CA 可信 + 过期晚"
        // 排过序），没有就保持面板的默认（自签）。默认值始终显示在界面上。
        if (list.length > 0) {
          setForm((f) => ({
            ...f, certMode: 'existing',
            cert: list[0].cert_path, key: list[0].key_path, certPick: list[0].cert_path,
          }))
        }
      })
      .catch((e) => setCertNote(e instanceof Error ? e.message : String(e)))
  }, [certs, d, view.nodes])

  const submit = useCallback(async () => {
    const found = validateForm(form, c)
    if (found.length) { setErrs(found); return }   // 校验失败**不发请求**
    setBusy(true); setFailure(null); setResult(null)
    const body: Record<string, unknown> = {
      name: form.name.trim(),
      port: Number(form.port.trim()),
    }
    if (form.certMode === 'self') body.domain = form.domain.trim()
    else { body.cert = form.cert.trim(); body.key = form.key.trim() }
    if (form.obfs) body.obfs = form.obfs
    if (form.bwUp.trim()) {
      body.bandwidth_up = form.bwUp.trim()
      body.bandwidth_down = form.bwDown.trim()
    }
    try {
      const r = await api.post<Hy2CreateResult>('/api/client/hysteria2/node', body)
      setResult(r)
      onCreated()
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      const detail = (ae?.detail ?? {}) as { errors?: string[]; kctl_message?: string }
      setFailure({
        code: ae?.code ?? 'error',
        message: ae?.message ?? (e instanceof Error ? e.message : String(e)),
        errors: detail.errors ?? [],
      })
    } finally {
      setBusy(false)
    }
  }, [c, form, onCreated])

  const disabled = !view.create.available
  const unsupported = new Set(c.unsupported_fields ?? [])

  return (
    <>
      <button
        type="button"
        className={clsx('btn-primary btn-sm', disabled && 'opacity-50')}
        onClick={openModal}
        disabled={disabled}
        title={disabled
          ? `这台机器上暂时不能建节点：${view.create.reason}`
          : '用 kctl 的非交互命令建节点（PCC 不生成 yaml，也不直接写 /etc/hysteria）'}
      >
        <Plus size={12} /> 新建节点
      </button>

      {disabled && (
        <span className="flex items-center gap-1 text-[10.5px] leading-relaxed text-faint">
          <Lock size={10} /> {view.create.reason}
        </span>
      )}

      <Modal open={open} onClose={() => setOpen(false)} width="lg"
        title={<span className="flex items-center gap-2"><Plus size={13} className="text-accent" />
          新建 HY2 节点（走 kctl，不自己写配置）</span>}
        footer={<div className="flex w-full items-center justify-end gap-2">
          <button className="btn-outline btn-sm" onClick={() => setOpen(false)}>关闭</button>
          <button className="btn-primary btn-sm" onClick={() => void submit()} disabled={busy}>
            {busy ? <Spinner className="h-3 w-3" /> : <Plus size={12} />} 创建节点
          </button>
        </div>}>
        <div className="space-y-3">
          {(view.create.notes ?? []).map((n, i) => (
            <div key={i} className="flex items-start gap-2 rounded-lg border border-line bg-elevated px-2.5 py-1.5 text-[11px] leading-relaxed text-muted">
              <Info size={11} className="mt-0.5 shrink-0 text-accent" /><span>{n}</span>
            </div>
          ))}

          {/* ---------------- 节点名 */}
          <Field label="节点名" required
            hint="会变成 /etc/hysteria/<节点名>.yaml 与 hysteria-server@<节点名> 单元，建完不能随便改">
            <div className="flex items-center gap-1.5">
              <input className="input h-8 flex-1 font-mono text-[12px]" value={form.name}
                placeholder="例如 hnode1234 或 tokyo"
                onChange={(e) => set('name', e.target.value)} />
              <CreateHelp field="name" />
            </div>
            <DefaultLine>
              默认：<span className="font-mono">{d.name_template.replace('{hhmm}', '时分')}</span>
              （面板 node_add 的同名规则）；撞名时会自动加两位随机数
            </DefaultLine>
          </Field>

          {/* ---------------- 端口 */}
          <Field label="监听端口（UDP）" required
            hint={`范围 ${c.port_min}-${c.port_max}；HY2 走 QUIC/UDP，安全组要放行 UDP`}>
            <div className="flex items-center gap-1.5">
              <input className="input h-8 w-32 font-mono text-[12px]" value={form.port}
                inputMode="numeric" placeholder={`${d.port_min}-${d.port_max} 随机`}
                onChange={(e) => set('port', e.target.value)} />
              <button type="button" className="btn-outline btn-sm"
                onClick={() => set('port', randomPort(d))}>
                <RefreshCw size={11} /> 换一个
              </button>
              <CreateHelp field="port" />
            </div>
            <DefaultLine>
              默认：{d.port_min}-{d.port_max} 之间随机（与面板 generate_port 同区间）。
              kctl 的 <span className="font-mono">--port</span> 是必填、没有内核默认值，
              所以这里先摇好填在框里；端口冲突由内核的配置预检兜底（失败会原样报回来）
            </DefaultLine>
          </Field>

          {/* ---------------- 证书方案 */}
          <Field label="证书方案" required>
            <div className="flex flex-wrap items-center gap-2">
              {([
                ['self', '自签（用域名）'],
                ['existing', `本机已有证书（${certs.length}）`],
                ['manual', '手动填路径'],
              ] as const).map(([mode, label]) => (
                <button key={mode} type="button"
                  className={clsx('btn-sm rounded-md border px-2 py-1 text-[11.5px]',
                    form.certMode === mode
                      ? 'border-accent bg-accent-soft text-accent-ink'
                      : 'border-line bg-elevated text-muted')}
                  onClick={() => set('certMode', mode)}>
                  {label}
                </button>
              ))}
              <CreateHelp field="cert" />
            </div>
            <DefaultLine>
              默认：本机扫到可用正式证书就用它（{certs.length > 0
                ? `已选中 ${certs[0]?.domain ?? ''}`
                : '当前没扫到，退回自签'}）；面板 ask_cert 的默认是自签（选项 1）。
              自签时客户端会自动拿到「跳过校验 + 锁指纹」；用正式证书时客户端能正常校验证书链
            </DefaultLine>
          </Field>

          {form.certMode === 'self' && (
            <Field label="伪装域名 / 自签证书 SNI" required
              hint="自签证书的 CN/SAN、伪装反代地址、客户端 SNI 都由它决定">
              <div className="flex flex-wrap items-center gap-1.5">
                <input className="input h-8 w-52 font-mono text-[12px]" value={form.domain}
                  placeholder="bing.com" onChange={(e) => set('domain', e.target.value)} />
                <select className="input h-8 w-40 text-[11.5px]"
                  value={d.masq_domains.includes(form.domain) ? form.domain : ''}
                  onChange={(e) => { if (e.target.value) set('domain', e.target.value) }}>
                  <option value="">（自定义 / 从列表选）</option>
                  {(d.masq_domains ?? []).map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
                <button type="button" className="btn-outline btn-sm"
                  onClick={() => set('domain', randomDomain(d))}>
                  <RefreshCw size={11} /> 随机
                </button>
                <CreateHelp field="domain" />
              </div>
              <DefaultLine>
                默认：随机取 {(d.masq_domains ?? []).join(' / ')} 之一（面板 select_masq_domain 回车=随机）
              </DefaultLine>
            </Field>
          )}

          {form.certMode !== 'self' && (
            <Field label="证书 / 私钥路径" required
              hint="两个都要填；kctl 会把它们复制到 /etc/hysteria/（hysteria 用户读不到 /root）">
              {form.certMode === 'existing' && (
                <div className="mb-2">
                  {certs.length === 0 ? (
                    <div className="rounded-lg border border-warn/25 bg-warn-soft px-2 py-1.5 text-[11px] leading-relaxed text-warn">
                      {certNote || '本机没扫到可用的正式证书；建议用自签（切回上一个选项）'}
                    </div>
                  ) : (
                    <select className="input h-8 w-full text-[11.5px]"
                      value={form.certPick}
                      onChange={(e) => {
                        const pick = certs.find((x) => x.cert_path === e.target.value)
                        set('certPick', e.target.value)
                        if (pick) { set('cert', pick.cert_path); set('key', pick.key_path) }
                      }}>
                      {certs.map((x) => (
                        <option key={x.cert_path} value={x.cert_path}>
                          {x.domain} · 剩 {x.days_left ?? '?'} 天
                          {x.trusted_ca ? ' · CA 可信' : ''} · {x.cert_path}
                        </option>
                      ))}
                    </select>
                  )}
                </div>
              )}
              <div className="grid gap-1.5 sm:grid-cols-2">
                <input className="input h-8 font-mono text-[11.5px]" value={form.cert}
                  placeholder="/etc/letsencrypt/live/<域名>/fullchain.pem"
                  onChange={(e) => set('cert', e.target.value)} />
                <input className="input h-8 font-mono text-[11.5px]" value={form.key}
                  placeholder="/etc/letsencrypt/live/<域名>/privkey.pem"
                  onChange={(e) => set('key', e.target.value)} />
              </div>
              <DefaultLine>
                默认：不填（走自签）。路径必须是绝对路径且文件真实存在——文件存在性由服务端校验，
                PCC 不猜
              </DefaultLine>
            </Field>
          )}

          {/* ---------------- obfs */}
          <Field label="obfs 混淆密码（可选）"
            hint="留空 = 不开混淆（面板默认也是关的）">
            <div className="flex items-center gap-1.5">
              <input className="input h-8 flex-1 font-mono text-[12px]" value={form.obfs}
                placeholder="留空表示不开 obfs"
                onChange={(e) => set('obfs', e.target.value)} />
              <button type="button" className="btn-outline btn-sm"
                onClick={() => {
                  const bytes = new Uint8Array(16)
                  window.crypto.getRandomValues(bytes)
                  set('obfs', Array.from(bytes).map((b) => b.toString(16).padStart(2, '0')).join(''))
                }}>
                <Sparkles size={11} /> 生成
              </button>
              <CreateHelp field="obfs" />
            </div>
            <DefaultLine>默认：不开（面板 ask_obfs 默认「否」）；开启后客户端必须填同一个密码</DefaultLine>
          </Field>

          {/* ---------------- 带宽 */}
          <Field label="带宽 up / down（可选）"
            hint="服务端 up = 客户端→服务端；服务端 down = 服务端→客户端。宁小勿大">
            <div className="flex flex-wrap items-center gap-1.5">
              <input className="input h-8 w-36 font-mono text-[12px]" value={form.bwUp}
                placeholder="上行，如 45mbps" onChange={(e) => set('bwUp', e.target.value)} />
              <input className="input h-8 w-36 font-mono text-[12px]" value={form.bwDown}
                placeholder="下行，如 150mbps" onChange={(e) => set('bwDown', e.target.value)} />
              <CreateHelp field="bandwidth" />
            </div>
            <DefaultLine>
              默认：不填（面板 ask_srv_congestion 里的 bandwidth 默认「否」→ 两个方向都走拥塞控制/BBR）。
              只写数字按 mbps；只填一个方向会被拒绝（kctl 的 --bandwidth 是 up:down）
            </DefaultLine>
          </Field>

          {/* ---------------- kctl 不支持的项：如实展示，不假装能填 */}
          <div className="rounded-lg border border-line bg-elevated/60 px-2.5 py-2">
            <div className="mb-1 flex items-center gap-1.5 text-[11.5px] font-medium">
              <Lock size={11} className="text-muted" />
              这三项 kctl 的 <span className="font-mono">server node create</span> 不接受，所以只展示、不能填
            </div>
            <div className="space-y-1 text-[10.5px] leading-relaxed text-muted">
              <div className="flex flex-wrap items-center gap-1.5">
                <span>端口跳跃：</span>
                <Badge tone="neutral">默认关闭</Badge>
                <span className="font-mono">区间默认 {d.hop_range}</span>
                {unsupported.has('port_hopping') && <Badge tone="neutral">不可设置</Badge>}
                <CreateHelp field="hop" />
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <span>ECH（加密 SNI）：</span>
                <Badge tone="neutral">默认关闭</Badge>
                {unsupported.has('ech') && <Badge tone="neutral">不可设置</Badge>}
                <span>要开请进内核原生菜单</span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <span>拥塞控制：</span>
                <Badge tone="neutral">默认 {d.congestion === 'default' ? '默认/自动' : d.congestion}</Badge>
                <span className="font-mono">BBR profile 默认 {d.bbr_profile}</span>
                {unsupported.has('congestion') && <Badge tone="neutral">不可设置</Badge>}
                <CreateHelp field="congestion" />
              </div>
            </div>
          </div>

          {/* ---------------- 校验错误 / 结果 */}
          {errs.length > 0 && (
            <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-danger">
              <div className="mb-1 flex items-center gap-1.5 font-medium">
                <AlertTriangle size={12} /> 有 {errs.length} 项要改（还没发请求）
              </div>
              <ul className="space-y-0.5">
                {errs.map((e, i) => <li key={i}>· {e}</li>)}
              </ul>
            </div>
          )}

          {failure && (
            <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-danger">
              <div className="mb-1 flex items-center gap-1.5 font-medium">
                <XCircle size={12} /> 内核拒绝了这次创建（{failure.code}）
              </div>
              <div className="break-words">{failure.message}</div>
              {failure.errors.length > 0 && (
                <ul className="mt-1 space-y-0.5">
                  {failure.errors.map((e, i) => <li key={i}>· {e}</li>)}
                </ul>
              )}
              <div className="mt-1 text-[10.5px] text-danger/80">
                上面是内核自己的原话（PCC 不改写、不吞掉）；对应内核菜单里的同一条校验。
              </div>
            </div>
          )}

          {result && (
            <div className="rounded-lg border border-ok/30 bg-ok-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-ok">
              <div className="mb-1 flex items-center gap-1.5 font-medium">
                <CheckCircle2 size={12} /> 节点已创建：{result.node.name}
              </div>
              <div className="grid gap-x-4 gap-y-0.5 sm:grid-cols-2">
                <div>配置文件：<span className="font-mono">{result.node.file || '—'}</span></div>
                <div>单元：<span className="font-mono">{result.node.unit || '—'}</span></div>
                <div>端口：<span className="font-mono">{result.node.port}</span></div>
                <div>SNI：<span className="font-mono">{result.node.sni || '—'}</span></div>
                <div>混淆：{result.node.obfs ? '已开启' : '未开启'}</div>
                <div>带宽：<span className="font-mono">{result.node.bandwidth || '未设置'}</span></div>
                <div>启动：{result.node.started ? '已启动' : '未启动（要手动启动）'}</div>
                <div>耗时：{result.kctl.duration_ms} ms</div>
              </div>
              <div className="mt-1 text-[10.5px] leading-relaxed">
                客户端配置：<span className="font-mono">{result.node.client_yaml || '（内核没给路径）'}</span>
              </div>
              {(result.notes ?? []).map((n, i) => (
                <div key={i} className="mt-1 text-[10.5px] leading-relaxed">{n}</div>
              ))}
              <div className="mt-1 flex items-start gap-1.5 text-[10.5px] text-faint">
                <span className="shrink-0">实际执行：</span>
                <code className="min-w-0 break-all font-mono">
                  kctl.sh {result.command.join(' ')}
                </code>
                <button type="button" className="shrink-0 text-muted hover:text-ink"
                  title="复制这条命令（obfs 口令已打码）"
                  onClick={() => void navigator.clipboard?.writeText(`bash kctl.sh ${result.command.join(' ')}`)}>
                  <Copy size={11} />
                </button>
              </div>
            </div>
          )}
        </div>
      </Modal>
    </>
  )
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
          right={<div className="flex flex-wrap items-center gap-1.5">
            {/* 后端老版本没有 create 块时直接不渲染，不要抛错整页白屏 */}
            {view.create ? <Hy2CreateNode view={view} onCreated={() => void load(node)} /> : null}
            <Hy2Help featureKey="port-hopping" />
            <button className="btn-ghost btn-sm" onClick={() => void load(node)}>
              <RefreshCw size={12} /> 刷新
            </button>
          </div>} />
        {view.nodes.length === 0 ? (
          <EmptyState compact icon={<ListTree size={18} />} title="还没有节点"
            hint={view.reason || '点右上角「新建节点」直接在这建一个（走 kctl，PCC 不自己写配置）；'
              + '也可以进内核原生菜单「服务端 → 1 多节点管理 → 2 新增节点」。'} />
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
                  /* 点一行 = 选中该节点（「出站与分流」Tab 用的是同一个选中口径） */
                  <tr key={n.name}
                    className={clsx('cursor-pointer', node === n.name && 'bg-accent/5')}
                    title="点这一行可切换到该节点查看"
                    onClick={() => { if (node !== n.name) { setNode(n.name); void load(n.name) } }}>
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

      <div className="space-y-3">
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

        {/* 「出站与分流」已独立成一个 Tab（规则多、要看"条件 → 出口"的对应关系，
            塞在中继旁边只会被折叠掉）。这里只留一行指路，不重复渲染两份。 */}
        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11px] leading-relaxed text-muted">
          <Info size={11} className="mr-1 inline align-[-1px] text-accent" />
          出站（socks5 / http）与 ACL 分流规则在
          <b className="text-ink">「出站与分流」Tab</b>
          ：那里把每条规则渲染成「条件 → 出口」的表格，也能查某个域名当前落到哪个出口。
          {view.egress?.counts && (
            <span className="ml-1 text-faint">
              （当前 {view.egress.counts.outbounds} 个出站 · {view.egress.counts.rules} 条规则）
            </span>
          )}
        </div>
      </div>

      {view.notes.length > 0 && (
        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11px] leading-relaxed text-muted">
          {view.notes.map((n, i) => <div key={i}>· {n}</div>)}
        </div>
      )}

    </div>
  )
}

/* ------------------------------------------------------------------ 出站与分流 */
/** 出站（socks5 / http）+ ACL 规则：**只读**，但要让用户"看得见"。
 *
 *  用户的原话有两层：
 *    1. "出口那一块，我们没有添加出口的东西。这个内核支持什么协议出口？"
 *    2. "我 gpt.com 想从指定节点出口出来，有没有方法？最好能直观看见。"
 *
 *  所以这一页做三件事（都不写内核配置）：
 *    * 把出站清单摊开（名称 / 类型 / 地址 / 有没有账号密码 / 谁是默认出口）；
 *    * 把 ACL 规则渲染成「条件 → 出口」的表格，并标出"这条出口在不在出站清单里"；
 *    * 给一个"查一个域名"的小输入框，用 `explainDomainText()`（纯函数）回答
 *      "它现在从哪个出口出去"——包括"没有规则命中，走默认出口"这种情况。
 *
 *  写入口为什么没有：见后端 `hy2.EGRESS_WRITE`（面板是逐项 read 的交互流程，
 *  kctl 只有 `server shunt show` 一条只读命令）。这里如实显示，不做假按钮。
 */
export function Hy2ShuntTab() {
  const [view, setView] = useState<Hy2Overview | null>(null)
  const [node, setNode] = useState('')
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [probe, setProbe] = useState('gpt.com')

  const load = useCallback(async (nodeName?: string) => {
    setLoading(true)
    try {
      const q = nodeName ? `?node=${encodeURIComponent(nodeName)}` : ''
      const v = await api.get<Hy2Overview>(`/api/client/hysteria2/overview${q}`)
      setView(v)
      setNode(v.egress?.node || v.shunt?.node || v.nodes[0]?.name || '')
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])  // eslint-disable-line react-hooks/exhaustive-deps

  if (loading && !view) {
    return <div className="flex h-40 items-center justify-center gap-2 text-[12px] text-muted">
      <Spinner /> 正在通过 kctl 只读读取这个节点的出站与分流…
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

  const eg = view.egress
  // 后端老版本没有 egress 块时不要整页白屏（与 view.create 的处理口径一致）
  if (!eg) {
    return (
      <Card>
        <EmptyState compact icon={<AlertTriangle size={18} />} title="这个版本的服务端还没有出站数据"
          hint="「出站与分流」需要服务端提供 overview 的 egress 块；升级控制中心后刷新即可。" />
      </Card>
    )
  }
  const select = (
    <div className="flex flex-wrap items-center gap-1.5">
      <span className="text-[11px] text-muted">节点</span>
      <select className="input h-7 w-40 text-[11.5px]" value={node}
        onChange={(e) => { setNode(e.target.value); void load(e.target.value) }}>
        {view.nodes.length === 0 && <option value="">（无节点）</option>}
        {view.nodes.map((n) => <option key={n.name} value={n.name}>{n.name}</option>)}
      </select>
      <button className="btn-ghost btn-sm" onClick={() => void load(node)}>
        <RefreshCw size={12} /> 刷新
      </button>
      <Hy2Help featureKey="shunt" />
    </div>
  )

  return (
    <div className="space-y-3">
      {/* ------------------------------ 一句话把规则讲清楚 */}
      <div className="rounded-xl border border-line bg-elevated/60 px-3.5 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <Route size={13} className="text-accent" />
          <span className="text-[12.5px] font-semibold">出站与分流怎么看</span>
          <Badge tone="accent">只读</Badge>
          <Badge tone="neutral">出站只有 socks5 / http</Badge>
        </div>
        <ul className="mt-2 space-y-1 text-[11.5px] leading-relaxed text-muted">
          <li>
            每条 <span className="font-mono">acl</span> 规则写成「
            <b className="text-ink">出口(条件)</b>」，例如
            <span className="font-mono"> socks01(suffix:gpt.com)</span>
            ：意思是"凡是 gpt.com 及其子域，都从 socks01 这个出口出去"。
          </li>
          <li>
            规则<b className="text-ink">自上而下，命中第一条就停</b>；一条都不命中时走
            <b className="text-ink">默认出口</b>——也就是出站列表的
            <b className="text-ink">第一项</b>，<u>不是"默认直连"</u>。
            所以想让"只分流一部分、其余直连"，最后要补一条
            <span className="font-mono"> direct(all)</span>。
          </li>
          <li>
            想加一条 gpt.com 的规则？<b className="text-ink">前提是那个 socks5/http 出站已经在面板里配好</b>，
            然后在原生菜单「服务端 → 5 分流管理 → 4 添加分流规则」里加。
            出站本身也只能在「2 添加 socks5 出站 / 3 添加 http 出站」里加——
            这个内核没有 VMess / VLESS / Trojan / Shadowsocks / Hysteria2 出站。
          </li>
        </ul>
      </div>

      <Card>
        <CardHeader title="出站与分流" icon={<Route size={13} />} dense
          subtitle={eg.available
            ? `来自 kctl server shunt show --name ${eg.node || node || '—'} --json · 只读`
            : '这个节点的出站与分流读不到'}
          right={select} />

        {!eg.available ? (
          <EmptyState compact icon={<AlertTriangle size={18} />} title="读不到这个节点的出站与分流"
            hint={eg.unavailable_reason || 'kctl 没有返回这个节点的 shunt 结构。'} />
        ) : (
          <div className="space-y-3 p-3">
            <div className="grid gap-0 rounded-lg border border-line px-2.5 py-1.5 sm:grid-cols-2">
              <KV k="默认出口" v={eg.default_outbound
                ? <span className="font-mono text-[11px]">{eg.default_outbound}</span>
                : <span className="text-faint">direct（没有出站，全直连）</span>} />
              <KV k="分流模式" v={<Badge tone={eg.mode === 'direct' ? 'neutral' : 'accent'}>{eg.mode || '—'}</Badge>} />
              <KV k="出站数量" v={String(eg.counts.outbounds)} />
              <KV k="ACL 规则" v={String(eg.counts.rules)} />
            </div>

            {/* 空态：明确说「没有出站」，并给出下一步去哪（不是一张空表格） */}
            {eg.empty ? (
              <EmptyState compact icon={<Route size={18} />} title="这个节点还没有出站与规则"
                hint={eg.empty_reason} />
            ) : null}

            {/* ---------------- 出站清单 */}
            {eg.outbounds.length > 0 && (
              <div className="overflow-x-auto rounded-lg border border-line">
                <table className="table">
                  <thead>
                    <tr>
                      <th className="w-10">#</th><th>名称</th><th>类型</th>
                      <th>地址</th><th>认证</th><th>角色</th>
                    </tr>
                  </thead>
                  <tbody>
                    {eg.outbounds.map((o, i) => (
                      <tr key={`${i}-${o.name}`}>
                        <td className="tabular-nums text-faint">{i + 1}</td>
                        <td className="font-mono text-[11.5px]">{o.name || '—'}</td>
                        <td>
                          <span className="tag">{o.type || '—'}</span>
                          {!o.supported && <Badge tone="bad">{o.supported_note}</Badge>}
                        </td>
                        <td className="max-w-[240px] truncate font-mono text-[11px] text-muted"
                          title={o.addr}>{o.addr || '—'}</td>
                        <td>
                          {o.has_credentials ? (
                            <div className="flex flex-wrap gap-1">
                              {o.has_username && <Badge tone="neutral">有账号</Badge>}
                              {o.has_password && <Badge tone="neutral">有密码</Badge>}
                            </div>
                          ) : <span className="text-[11px] text-faint">无认证</span>}
                        </td>
                        <td>
                          {o.is_default
                            ? <Badge tone="accent">默认出口</Badge>
                            : <span className="text-[11px] text-faint">—</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {/* ---------------- 规则：条件 → 出口 */}
            {eg.rules.length > 0 && (
              <div className="overflow-x-auto rounded-lg border border-line">
                <table className="table">
                  <thead>
                    <tr>
                      <th className="w-10">#</th><th>条件（域名 / IP）</th>
                      <th>类别</th><th>→ 出口</th><th>这条规则的状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {eg.rules.map((r) => (
                      <tr key={`${r.index}-${r.raw}`}>
                        <td className="tabular-nums text-faint">{r.index}</td>
                        <td className="max-w-[280px]">
                          <div className="break-all font-mono text-[11.5px]">{r.match || r.raw}</div>
                          {r.malformed && (
                            <div className="text-[10.5px] text-warn">格式看不懂，原样显示：{r.raw}</div>
                          )}
                        </td>
                        <td><span className="tag">{r.kind_label}</span></td>
                        <td className="font-mono text-[11.5px]">{r.outbound || '—'}</td>
                        <td>
                          {r.outbound_builtin ? <Badge tone="neutral">内置出口</Badge>
                            : r.outbound_in_list ? <Badge tone="ok">出站清单里有</Badge>
                              : <Badge tone="warn">出站清单里没有这个名字</Badge>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {/* ---------------- "我会怎么配"：3-5 行路径说明，不是表单 */}
            <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2.5">
              <div className="mb-1 flex items-center gap-1.5 text-[11.5px] font-medium">
                <Info size={11} className="text-accent" />
                我会怎么配（以 gpt.com 走指定出口为例）
              </div>
              <ol className="ml-4 list-decimal space-y-0.5 text-[11px] leading-relaxed text-muted">
                <li>先确认有一个能用的 socks5 / http 代理（例如本机再跑一个 hysteria 客户端，它会开 socks5 端口）。</li>
                <li>原生菜单「1 服务端 → 5 分流管理」→「2 添加 socks5 出站」（或 3 添加 http 出站），给它起个名字，如 <span className="font-mono">socks01</span>。</li>
                <li>同一个菜单「4 添加分流规则」→ 自由填写 <span className="font-mono">socks01(suffix:gpt.com)</span>。</li>
                <li>想让其余流量仍走直连，最后再加一条 <span className="font-mono">direct(all)</span>；顺序不能反（命中第一条就停）。</li>
                <li>保存后面板会重启该节点（断几秒）——分流编辑没有自动备份，改之前先 <span className="font-mono">cp /etc/hysteria/&lt;节点&gt;.yaml</span> 一份。</li>
              </ol>
            </div>

            {/* ---------------- 查一个域名当前走哪 */}
            <div className="rounded-lg border border-line px-3 py-2.5">
              <div className="mb-1 flex flex-wrap items-center gap-1.5 text-[11.5px] font-medium">
                <Route size={11} className="text-accent" />
                这个域名现在从哪个出口出去
                <span className="font-normal text-[10.5px] text-faint">
                  （按规则自上而下比一遍；只按字面判断域名类条件，不跑用户写的正则）
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <input className="input h-7 w-56 font-mono text-[11.5px]" value={probe}
                  placeholder="例如 gpt.com"
                  onChange={(e) => setProbe(e.target.value)} />
                <span className="text-[11.5px] leading-relaxed text-muted">
                  {explainDomainText(eg, probe)}
                </span>
              </div>
              {!eg.empty && !eg.rules.some((r) => r.kind === 'domain') && (
                <div className="mt-1 text-[10.5px] leading-relaxed text-faint">
                  当前没有任何域名类规则：gpt.com 这类域名会和其它流量一样走默认出口
                  「{eg.default_outbound || 'direct'}」。
                </div>
              )}
            </div>

            {/* ---------------- 协议能力（调研结论）+ 为什么没有写入口 */}
            <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2.5">
              <div className="flex flex-wrap items-center gap-1.5 text-[11.5px] font-medium">
                <ShieldQuestion size={11} className="text-accent" />
                这个内核支持什么出口
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="text-muted">支持：</span>
                {eg.supported_types.map((t) => <span key={t} className="tag">{t}</span>)}
                <span className="ml-1 text-muted">面板能加：</span>
                {eg.writable_types.map((t) => <span key={t} className="tag">{t}</span>)}
                <span className="ml-1 text-muted">不支持：</span>
                {eg.unsupported_types.slice(0, 6).map((t) => (
                  <span key={t} className="rounded-md border border-line px-1.5 py-0.5 text-[10.5px] text-faint line-through">
                    {t}
                  </span>
                ))}
                {eg.unsupported_types.length > 6 && (
                  <span className="text-[10.5px] text-faint">等 {eg.unsupported_types.length} 种</span>
                )}
              </div>
              <div className="mt-1.5 text-[10.5px] leading-relaxed text-muted">
                {eg.capability_note}
              </div>
              {!eg.write.available && (
                <div className="mt-2 rounded-lg border border-line px-2.5 py-1.5">
                  <div className="flex items-center gap-1.5 text-[11px] font-medium">
                    <Lock size={10} className="text-muted" />
                    为什么 Web 里现在不能加出站
                  </div>
                  <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
                    {eg.write.reason}
                  </div>
                  <ul className="mt-1 space-y-0.5 text-[10.5px] leading-relaxed text-faint">
                    {eg.write.blocked_by.map((b, i) => <li key={i}>· {b}</li>)}
                  </ul>
                  <div className="mt-1 text-[10.5px] leading-relaxed text-muted">
                    <b className="text-ink">内核侧要补的：</b>{eg.write.kernel_requirement}
                  </div>
                </div>
              )}
            </div>

            <div className="text-[10.5px] leading-relaxed text-faint">
              {eg.note || 'ACL 规则自上而下命中第一条；都不命中时走 outbounds 第一项。'}
              出站只报"有没有账号/密码"，不回显明文（kctl 自己就把 http 出站的 url 脱敏成 ***@）。
            </div>
          </div>
        )}
      </Card>
    </div>
  )
}
