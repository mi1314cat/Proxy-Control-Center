import { type ReactNode, useCallback, useEffect, useState } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle, ArrowRightLeft, CheckCircle2, Copy, Download, Info, ListTree, Lock, Play, Plus,
  Power, RefreshCw, RotateCw, Route, ScrollText, Share2, ShieldQuestion, Sparkles, Square,
  Trash2, Wifi, XCircle,
} from 'lucide-react'
import { api, ApiError, type CoreState, type Role } from '../lib/api'
import { copyText } from '../lib/clipboard'
import { lanShareHint, listenRowLabel, parseHy2ClientListen } from '../lib/coreCards'
import {
  Badge, Card, CardHeader, EmptyState, Field, Help, KV, Modal, RiskBadge, Spinner,
} from './ui'
import { Hy2ShareDrawer } from './Hy2ShareDrawer'
import {
  explainDomainText, type Hy2Egress, type Hy2EgressRule, type Hy2ShuntOps,
} from '../lib/hy2Egress'
import {
  buildExtrasBody, checkCreateExtras, defaultHop, hopCountSupported, parseRange,
  type CreateExtras, type CreateExtraFields, type HopMode,
  BBR_PROFILE_FALLBACK, CONGESTION_FALLBACK, ECH_MODES_FALLBACK, HOP_COUNT_FALLBACK,
} from '../lib/hy2CreateForm'
import {
  buildRuleText, checkOutboundForm, checkRuleForm, checkTag, matchHelp,
  outboundOptions, outboundWarnings, RULE_MATCH_HELP,
  type OutboundForm, type RuleForm,
} from '../lib/hy2ShuntForm'
import {
  Hy2RelayWizard, type RelayOps, type RelayStatefulLabel, type RelayWizardState,
} from './Hy2RelayWizard'

/** 口径：帮助文案**全部**转写自内核自己的中文说明书
 *  `hysteria2-core/docs/FEATURES.zh.md`（578 行），每项都标章节号。
 *  用户明确说过"不懂中转这类功能"，所以这里只写大白话：
 *  先「解决什么问题」，再「什么时候别用」，最后一句「风险」。 */

import { DoctorNodeLamp, Hy2DoctorChip } from './Hy2Doctor'
import { reloadDoctorAfterWrite, setDoctorFocus, useDoctor } from '../lib/hy2Doctor'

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
    when: '端口经常被墙、UDP 被限速时值得开。别用在：端口跨度开得过大'
      + '（几万个端口＝上万条本机防火墙规则），或者机器资源很少。'
      + '建节点表单里能直接填（起点必须等于监听端口），前提是这台机器的 kctl 支持 --hop。',
    risk: '本机的首端口没放行时跳不起来（客户端连首端口就失败）；'
      + '另外端口跨度开太大，本机防火墙规则会变多。',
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
    when: '别指望用它给已经填了带宽的方向调优；官方建议两端设成一致，只改一端效果打折。'
      + '建节点表单里能直接选 bbr / reno 和 BBR profile（profile 只能配 bbr），'
      + '前提是这台机器的 kctl 支持 --congestion / --bbr-profile。',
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
    when: '别指望"改完映射就生效"：加/删只改 relay.conf，必须再点「应用」（或 `kctl server relay apply`）'
      + '才会重启中继客户端。中继服务端（relay-server.conf：连哪台 HY2 + 认证）现在能在外面的'
      + '三步向导第 1 步直接改并保存（内核备份+原子写+幂等），改完同样要点「应用」才生效。',
    risk: '应用会重启中继客户端（断几秒）。端口占用、本地端口已被另一条映射占用都会在"加映射"时就被内核拒绝；'
      + 'apply 失败会自动回滚上一份配置，但第一次下发失败没有备份可回，会停掉服务并把内核 FATAL 原文给你。',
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
    what: '服务端在这台机器的哪个 UDP 端口等人来连。HY2 走 QUIC，也就是 UDP——不是 TCP。'
      + 'PCC 会先用只读命令 kctl server ports free --count 1 --min 10000 帮你挑一个**当前确实空闲**的端口'
      + '（10000 以上＝五位数，避开系统保留段与已有节点占用的区间），也可以点「自动挑一个空闲端口」重挑。',
    when: '必填，范围 1-65535。填完离开输入框会当场校验：不和已有节点的监听/跳跃区间冲突、'
      + '不被本机别的程序占着；冲突时给"为什么不行 + 建议值"，一键改用建议端口。'
      + '点「随机」只是按面板 generate_port 同区间摇号（不探测占用）。',
    risk: '换端口 = 所有客户端都要重新导入；HY2 走的是 UDP —— 本机防火墙要放行的是 UDP，只放行 TCP 等于没开。',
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
  ech: {
    name: 'ECH（加密 SNI）',
    section: '§3.4',
    what: '正常 TLS 握手时你访问的域名（SNI）是明文，middlebox 能看到并据此封锁；'
      + 'ECH 把内层 SNI 也加密，外面只露出一个外层幌子域名（public-name）。'
      + '三种模式：off（不写 ech 块）/ own（内核现生成自有密钥，推荐）/ public（自有密钥 + '
      + '校验你域名 DNS 里发布的 ech= 就是本节点这把）。**不开 ECH 也能连；自有 ECH 也不改变 SNI 的用途**'
      + '——内层 SNI 仍是真实证书域名、仍决定证书校验，只是对中间设备不可见。',
    when: '域名/SNI 被精准封锁时用。own 由内核现生成密钥（`hysteria ech --public-name <幌子域名>`，'
      + '实测唯一必填就是幌子域名，不需要先有 pem），所以 PCC 把它做成默认：幌子域名预填当前伪装域名，'
      + '建完直接把 pem 里的 configList 显示出来可一键复制。**别用**：① 客户端不是官方 hysteria 内核'
      + '（mihomo/v2rayN 不认 ech）；② 内核 < 2.12.3；③ 排障阶段（让"连不上"更难查）。'
      + '老 kctl 只有 on|off 时，表单只提供开关并显示原因。',
    risk: '客户端配了 ECH 而服务端不认会 fail-closed（连不上）；客户端不认 ech 时"看起来配了却连不上"，'
      + '报错很难懂——最容易被误判成线路问题；换 ECH 密钥 = 所有客户端都要重新导入链接。',
  },
  bbr: {
    name: 'BBR profile（bbrProfile）',
    section: '§3.8',
    what: 'BBR 的调优风格：standard（默认）/ aggressive（激进）/ conservative（稳妥）。'
      + '只在拥塞控制选了 bbr 时才有意义——内核字段名是 bbrProfile，老的 profile: 是无效字段。',
    when: '**必须先把拥塞控制选成 bbr**（reno 带 profile 会被内核 exit 2 拒绝），所以没选 bbr 时这一格是灰的。'
      + '线路质量差、越调越糟时先退回 standard 再看。',
    risk: '官方建议两端设成一致，只改一端效果打折；换成不认的值内核会直接拒绝。',
  },
  hop: {
    name: '端口跳跃（port hopping）',
    section: '§3.2',
    what: '服务端监听一整段 UDP 端口（如 30000-31009），内核自己把整段重定向到第一个端口，'
      + '客户端在这些端口间定时切换，封锁方很难持续命中。**主用法是"填个数"**：'
      + '填 10 就由内核只读探测、自动挑连续 10 个空闲端口（起点 10000 以上），不用你自己想区间；'
      + '「高级：手工指定区间」给需要固定区间的人（那时提交的是 --hop 起-止）。',
    when: '面板建节点时会问（默认关闭）。**起点必须等于监听端口**（内核硬要求，不一致会 exit 2）：'
      + '填个数模式会自动把端口设成挑出来的区间起点；手工区间模式改端口会同步改起点。'
      + '自动挑选依赖这台机器的 kctl 有 `--hop-count` 和 `server ports free`（缺任意一个按钮就置灰并说明原因）。',
    risk: '本机首端口没放行时跳不起来（内核 REDIRECT 也只管本机这一层）；'
      + '没有 nft/iptables 时内核起不来或只有首端口可用；'
      + '跳跃开着时客户端 hopInterval 固定 30s，不能随机区间。',
  },
  congestion: {
    name: '拥塞控制（congestion / BBR profile）',
    section: '§3.8',
    what: '只在"该方向没走 Brutal"时起作用。面板建节点时的默认是选项 1「默认/自动」'
      + '（有 bandwidth=Brutal，没有=BBR），BBR 调优风格默认 standard。'
      + '内核字段名是 bbrProfile（老的 profile: 写法是无效字段）。',
    when: '能不能填取决于这台机器的 kctl 支不支持 `--congestion` / `--bbr-profile`'
      + '（旧版 kctl 会显示"不可设置"，那时实际值由内核默认决定）。'
      + 'BBR profile 只能配 congestion=bbr（reno 带 profile 会被内核 exit 2 拒绝），'
      + '所以没选 bbr 时那一格是灰的。',
    risk: '老配置里写成 profile: 的字段是无效的（内核只认 bbrProfile），选了也等于没生效；'
      + '官方建议两端设成一致，只改一端效果打折。',
  },
}

function CreateHelp({ field }: { field: keyof typeof CREATE_HELP }) {
  const h = CREATE_HELP[field]
  if (!h) return null
  return <Help name={h.name} what={h.what} when={h.when} risk={h.risk}
    source={`FEATURES.zh.md ${h.section}`} />
}

/* ------------------------------------------------------------------ 客户端：局域网接入 */
/** 「局域网接入」= 客户端角色**唯一**真正对外提供的东西：socks5 / http 两个端口。
 *
 *  用户反馈（客户端角色）："内核管理那边压根看不见内核" / "HY2 客户端和其它三个内核格格不入"。
 *  修好检测之后还差一步：进了 HY2 客户端工作区，必须能一眼看到
 *  ① 这台机器给本机软件开了哪个端口 ② 有没有真的让**局域网里的其它设备**能用。
 *
 *  ★ 2026-12 的真相与修法（写在这里，别再退回"只给命令"）：
 *    PCC 以前调的是内核占位命令 `client lan on` —— 内核回 UNSUPPORTED，PCC 只能显示一张
 *    "请你 SSH 去改 current.yaml" 的黄色告警。用户在操作日志里看到 client.lan.open
 *    **返回 ok 两次**、界面却始终是黄告警，就是这个假成功。
 *    现在内核补了真命令：`kctl.sh client lan --listen <addr:port> --proto both --json`
 *    （备份 → 校验 → 写 → 校验配置 → 重启 → 轮询 active → ss 复核 → 失败自动回滚）。
 *    所以这张卡**真的能开**：成功就绿色显示"已开放到局域网：IP:端口"+ 可复制的 socks5:// URL；
 *    失败/回滚就红色显示内核原文。只有内核确实太旧（没有 client.lan）时才提示
 *    "这台机器的内核不支持，请先更新 kctl"。
 */
interface Hy2LanEntry {
  kernel: string
  installed: boolean
  lan_open: boolean
  lan_urls: string[]
  lan_ips: string[]
  loopback_urls: string[]
  warning: string
  notes: string[]
  client_lan_capability?: { supported: boolean; since?: number; command?: string; reason?: string }
  action?: {
    available?: boolean
    already_open?: boolean
    needs_kernel_support?: boolean
    reason?: string
    kctl_command?: string
    suggested_commands?: string[]
    kernel_side_todo?: string
  }
}

/** 「开放到局域网」的返回（后端 `lan.open_to_lan` 的真实契约）。 */
export interface LanOpenResult {
  ok: boolean
  already_open?: boolean
  unsupported?: boolean
  needs_kernel_support?: boolean
  kernel?: string
  code?: string
  message?: string
  reason?: string
  listen?: { socks5?: string; http?: string }
  urls?: string[]
  primary?: string
  warning?: string
  close_command?: string
  kernel_error?: string
  failed_step?: string
  rolled_back?: boolean
  rollback_verified?: boolean
  restarted?: boolean
  backup?: string
  manual_commands?: string[]
  suggested_commands?: string[]
  kernel_side_todo?: string
}

export function Hy2ClientAccessCard({ core, onGotoLogs, onGotoSetup }:
  { core: CoreState | null
    onGotoLogs?: () => void
    onGotoSetup?: () => void }) {
  const rows = parseHy2ClientListen(core?.listen)
  const installed = Boolean(core?.installed)
  const status = (core?.service_status ?? '').toLowerCase()
  const running = ['active', 'running', 'enabled'].includes(status)
  const enabled = core?.enabled

  /** 局域网入口的**只读**视图（含内核能力 / 是否已开放） */
  const [lan, setLan] = useState<Hy2LanEntry | null>(null)
  const [lanErr, setLanErr] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<LanOpenResult | null>(null)
  const [copied, setCopied] = useState('')

  const loadLan = useCallback(async () => {
    try {
      const r = await api.get<{ hysteria2?: Hy2LanEntry }>('/api/client/lan')
      setLan(r.hysteria2 ?? null)
      setLanErr('')
    } catch (e) {
      setLanErr(e instanceof Error ? e.message : String(e))
    }
  }, [])
  useEffect(() => { void loadLan() }, [loadLan])

  const capSupported = lan?.client_lan_capability?.supported !== false
  const lanOpen = Boolean(lan?.lan_open)
  const lanUrls = lan?.lan_urls ?? []

  const open = async () => {
    setBusy(true)
    setResult(null)
    try {
      const r = await api.post<LanOpenResult>('/api/client/lan/open', { kernel: 'hysteria2' })
      setResult(r)
      if (r.ok) {
        const url = r.primary || r.urls?.[0] || ''
        setResult({ ...r, message: r.message || (url ? `已开放到局域网：${url.replace(/^\w+:\/\//, '')}` : '已开放到局域网') })
      }
      await loadLan()
    } catch (e) {
      const msg = e instanceof ApiError ? e.message : (e instanceof Error ? e.message : String(e))
      setResult({ ok: false, reason: msg, code: 'ERROR' })
    } finally {
      setBusy(false)
    }
  }

  const copy = async (text: string) => {
    const ok = await copyText(text)
    setCopied(ok ? text : '')
    setTimeout(() => setCopied(''), 1500)
  }

  return (
    <Card>
      <CardHeader title="局域网接入（socks5 / http）" icon={<Wifi size={13} />} dense
        subtitle="客户端在本机开代理端口给本机软件用；节点是「连别人」的那一步" />
      <div className="grid gap-3 p-3 sm:grid-cols-2">
        <div className="space-y-1.5">
          <KV k="服务状态" v={<span className="flex items-center justify-end gap-1.5">
            {installed
              ? <Badge tone={running ? 'ok' : 'warn'} dot>{running ? '运行中' : (core?.service_status || '未运行')}</Badge>
              : <Badge tone="warn">未安装</Badge>}
          </span>} />
          <KV k="服务单元" v={core?.unit || core?.service_name || 'hysteria-client.service'} mono />
          <KV k="开机自启" v={enabled == null
            ? (installed ? <span className="text-faint">未知（本机读不到 systemd）</span> : <span className="text-faint">—</span>)
            : <Badge tone={enabled ? 'ok' : 'warn'}>{enabled ? '已启用' : '未启用'}</Badge>} />
          <KV k="客户端目录" v={core?.install_dir || '—'} mono />
        </div>
        <div className="space-y-1.5">
          <div className="text-[11.5px] font-medium text-ink">
            本机代理端口{rows.length ? `（${rows.length} 个）` : ''}
          </div>
          {rows.length === 0 ? (
            <div className="rounded-md border border-line bg-elevated px-2 py-1.5 text-[11px] leading-relaxed text-muted">
              {installed
                ? '配置里没有读到 socks5 / http 监听（current.yaml 里没有这两段，或还没导入节点）。'
                : '这个内核没在本机检测到，所以没有端口可读。'}
            </div>
          ) : rows.map((r) => (
            <div key={r.kind} className="flex items-center justify-between rounded-md border border-line bg-elevated px-2 py-1.5">
              <Badge tone="accent">{(r.kind || '').toUpperCase()}</Badge>
              <span className="font-mono text-[11px]">{listenRowLabel(r).replace(/^[A-Z0-9]+ /, '')}</span>
            </div>
          ))}
          <div className="text-[10.5px] leading-relaxed text-faint">{lanShareHint(rows)}</div>
        </div>
      </div>

      {/* ---- 局域网开放（真的能开：PCC → kctl client lan → 内核状态机）---- */}
      <div className="space-y-2 border-t border-line px-3 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[11.5px] font-medium text-ink">局域网开放状态</span>
          {lanOpen
            ? <Badge tone="ok" dot>已开放到局域网</Badge>
            : <Badge tone="neutral">仅本机（127.0.0.1）</Badge>}
          {lanErr && <span className="text-[10.5px] tone-danger">{lanErr}</span>}
          {!lanOpen && installed && capSupported && (
            <button className="btn-outline btn-sm ml-auto" disabled={busy} onClick={() => void open()}>
              {busy ? <Spinner /> : <Wifi size={12} />} 开放到局域网
            </button>
          )}
          {lanOpen && (
            <button className="btn-outline btn-sm ml-auto" disabled={busy}
              onClick={() => void loadLan()} title="重新读取真实监听（ss）">
              <RefreshCw size={12} /> 刷新
            </button>
          )}
        </div>

        {lanOpen && lanUrls.length > 0 && (
          <div className="space-y-1">
            <div className="text-[10.5px] text-faint">同一局域网的设备填这些（点一下复制）：</div>
            {lanUrls.map((u) => (
              <div key={u} className="flex items-center gap-1.5">
                <code className="min-w-0 flex-1 truncate rounded bg-elevated px-1.5 py-0.5 font-mono text-[10.5px]">{u}</code>
                <button className="btn-ghost btn-sm" onClick={() => void copy(u)}>
                  <Copy size={11} /> {copied === u ? '已复制' : '复制'}
                </button>
              </div>
            ))}
          </div>
        )}

        {lanOpen && (
          <div className="text-[10.5px] leading-relaxed tone-warn">
            这些是给局域网设备填的入口，不是 PCC 的出网；**别**在路由器上把端口映射到公网。
            {lan?.warning ? ` ${lan.warning}` : ''}
          </div>
        )}

        {busy && (
          <div className="text-[10.5px] leading-relaxed text-muted">
            正在改配置并重启 hysteria-client，然后等真实监听出现 —— 客户端是**服务端握手成功之后**
            才建 socks5/http 监听的，通常 3~30 秒（连不上服务端时最多等 30s 就会自动回滚，不会留坏配置）。
          </div>
        )}

        {!lanOpen && !capSupported && (
          <div className="rounded-md border border-warn/30 bg-warn-soft/40 px-2 py-1.5 text-[11px] leading-relaxed tone-warn">
            <b>这台机器的内核不支持，请先更新 kctl</b>（{lan?.client_lan_capability?.reason
              || lan?.action?.reason
              || '内核没有 client.lan：老版把 client * 全写成 UNSUPPORTED'}）。
            更新后这里会出现「开放到局域网」按钮，一键改配置 + 重启 + 复核。
            <div className="mt-1 text-[10.5px] text-muted">{lan?.action?.kernel_side_todo}</div>
          </div>
        )}

        {/* 结果：成功绿色 / 失败·回滚红色（带内核原文，不美化） */}
        {result?.ok && (
          <div className="rounded-md border border-ok/30 bg-ok-soft/40 px-2 py-1.5 text-[11px] leading-relaxed tone-ok">
            <div className="font-medium">
              {result.already_open ? '已经开放到局域网' : '已开放到局域网'}
              {result.listen?.socks5 ? `：${result.listen.socks5}` : ''}
            </div>
            {(result.urls ?? []).map((u) => (
              <div key={u} className="mt-1 flex items-center gap-1.5">
                <code className="min-w-0 flex-1 truncate rounded bg-elevated px-1.5 py-0.5 font-mono text-[10.5px]">{u}</code>
                <button className="btn-ghost btn-sm" onClick={() => void copy(u)}>
                  <Copy size={11} /> {copied === u ? '已复制' : '复制'}
                </button>
              </div>
            ))}
            {result.warning && <div className="mt-1 tone-warn">{result.warning}</div>}
            {result.close_command && (
              <div className="mt-1 text-[10.5px] text-muted">
                改回仅本机：<code className="font-mono">{result.close_command}</code>
              </div>
            )}
          </div>
        )}
        {result && !result.ok && !result.unsupported && !result.needs_kernel_support && (
          <div className="rounded-md border border-danger/30 bg-danger-soft/40 px-2 py-1.5 text-[11px] leading-relaxed tone-danger">
            <div className="font-medium">
              {result.rolled_back
                ? (result.rollback_verified ? '内核已自动回滚（配置已恢复，服务仍正常）' : '回滚失败，需要人工处理')
                : (result.code ? `开放失败（${result.code}）` : '开放失败')}
            </div>
            <div className="mt-0.5 whitespace-pre-wrap break-words">{result.reason || result.message || '没有给出原因'}</div>
            {result.kernel_error && (
              <div className="mt-1 font-mono text-[10px] text-muted">内核原文：{result.kernel_error}</div>
            )}
            {(result.manual_commands ?? []).length > 0 && (
              <div className="mt-1 text-[10.5px] text-muted">
                手工恢复：<code className="font-mono">{(result.manual_commands ?? []).join(' ; ')}</code>
              </div>
            )}
          </div>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2 border-t border-line px-3 py-2 text-[11px] text-muted">
        <Power size={12} className="text-accent" />
        <span>启停：用上方<b className="text-ink">「常用操作」</b>条的 启动 / 停止 / 重启（只重启
          <span className="font-mono"> hysteria-client.service</span>，不影响其它服务）。</span>
        {onGotoLogs && (
          <button className="btn-ghost btn-sm ml-auto" onClick={onGotoLogs}>
            <ScrollText size={12} /> 看日志
          </button>
        )}
        {!installed && onGotoSetup && (
          <button className="btn-outline btn-sm" onClick={onGotoSetup}>
            <Download size={12} /> 去安装
          </button>
        )}
      </div>
    </Card>
  )
}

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
          只有一种协议（<span className="font-mono">hysteria2</span>）：没有多协议可切。
          <b className="text-ink">没有"四合一"订阅</b>（xray 通道会丢弃 hysteria2://，mihomo/sing-box 通道只读
          各自项目的产物）；但节点行上的「分享」可以<b>按单个节点</b>导出 mihomo / sing-box / xray 片段，
          并把那一份内容发布成订阅链接（scope=只含这个节点）。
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
          与另外三家最大的区别：它是唯一「单协议」的内核；它的"订阅"只能是**单节点分享**
          （没有机场式的多节点四合一订阅，也不假装有）。
          节点／中继／分流的写操作都<b className="text-ink">能在这里做</b>，但都只透传内核的 kctl，
          而且一律「先写、再应用」两步——写不会重启，应用才重启。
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
export interface Hy2NodeHop {
  enabled: boolean; range: string; first_port: number; range_length: number
}
export interface Hy2Node {
  name: string; file: string; listen: string; sni: string
  state: string; active: boolean; unit: string; protocol: string
  /** 端口跳跃（kctl server nodes 的 hop{}）：PCC 用它做端口/区间冲突校验 */
  hop?: Hy2NodeHop
  /** 单元是否开机自启（systemctl is-enabled）。三态徽标靠它区分
   *  「已停止」= 停着但 enabled，「未启用」= 建完从没启动过（disabled）。 */
  enabled?: string
  /** 证书是怎么进来的：copy（副本，不跟续期）/ link（直引，续期自动跟随）/ selfsigned */
  cert?: string
  cert_mode?: string
  cert_source?: string
  cert_stale?: boolean | null
  /** `kctl server firewall` 的判定合并进来的：首端口放行了吗。
   *  **null = 没读到**（PCC 不猜），不是"没放行"。 */
  first_port_open?: boolean | null
  hop_range_open?: boolean | null
  /** 每节点防火墙块（新版 kctl `server nodes` 自带；老 kctl 由探测结果补） */
  firewall?: Hy2NodeFirewall
  /** obfs / auth_summary / ECH 摘要（只报"有没有设"；中继向导"从我的节点导入"用） */
  obfs?: { type?: string; enabled?: boolean; password_set?: boolean }
  auth_summary?: { type?: string; password_set?: boolean }
  ech?: { enabled?: boolean; public_name?: string; parse_ok?: boolean | null }
}

/** 一条由 pcc-auto 标记的规则（“放行端口”加进去的，撤销只删这些）。 */
export interface Hy2AutoRule {
  backend: string
  port: number
  proto: string
  v6: boolean
  raw: string
}

/** kctl `server nodes` 的每节点 firewall{}：放行判定 + 我们加的规则。 */
export interface Hy2NodeFirewall {
  available: boolean
  first_port_open: boolean | null
  hop_range_open: boolean | null
  backend: string
  auto_rules: Hy2AutoRule[]
  auto_rule_count: number
}

/** 「放行端口 / 撤销放行」的能力（真源 = kctl capabilities 的 server.firewall.allow|deny）。 */
export interface Hy2FirewallOpEntry {
  supported: boolean
  key: string
  label: string
  root_required: boolean
  idempotent: boolean
  restarts_service: boolean
  default_proto: string
  reason: string
  note: string
}
export interface Hy2FirewallOps {
  available: boolean
  reason: string
  ops: Record<string, Hy2FirewallOpEntry>
  supported_actions: string[]
  states: Record<string, { tone: string; label: string; partial: boolean; what: string }>
  backends: Record<string, string>
  cloud_security_group: { required: boolean; text: string; how?: string }
  kctl: string
  notes: string[]
}

/** 影响预览：会调哪个后端 / 加什么规则 / **不会**动什么（后端算好的，前端只画）。 */
export interface Hy2FirewallImpact {
  action: string
  action_label: string
  port: number
  proto: string
  protos: string[]
  backend: string
  backends: string[]
  backend_notes: string[]
  will_do: { backend: string; proto: string; command: string }[]
  wont_touch: string[]
  // 注意：后端仍会返回 cloud_security_group（诊断用），但界面**不展示**它
  cloud_security_group?: { required: boolean; text: string }
  rollback: string
  why_single_port: string
}

/** 防火墙只读探测（`kctl server firewall`）收敛后的展示块 + 写能力 + 预览模板。 */
export interface Hy2Firewall {
  available: boolean
  reason: string
  backend: string
  backends_active: string[]
  active: boolean | null
  notes: string[]
  ports_open_count: number
  /** 由 `pcc-auto-<port>` 标记的规则（allow 加的、deny 只删这些） */
  auto_rules: Hy2AutoRule[]
  auto_rules_count: number
  pcc_auto_table_present: boolean
  marker_prefix: string
  /** 放行/撤销能不能点（缺能力 → 按钮置灰 + reason） */
  ops: Hy2FirewallOps
  /** 规则模板（含 {port}/{proto} 占位；文本与内核真执行的命令同源） */
  impact_templates: Record<string, string>
  deny_templates: Record<string, string>
  wont_touch: string[]
  backends: Record<string, string>
  cloud_security_group: { required: boolean; text: string; how?: string }
}

/** `POST /api/client/hysteria2/firewall/allow|deny` 的返回（成功与失败同构）。 */
export interface Hy2FirewallResult {
  ok: boolean
  action: string
  action_label: string
  state: string
  state_label: string
  state_tone: 'ok' | 'warn' | 'bad'
  partial: boolean
  state_what: string
  node: string
  port: number
  proto: string
  protos: string[]
  marker: string
  backend: string
  backends_active: string[]
  applied: { backend: string; proto: string; rule: string; changed: boolean }[]
  skipped: { backend: string; proto: string; rule: string; changed: boolean; skipped: string }[]
  failed: { backend: string; proto: string; error: string }[]
  verified: {
    by_backend?: Record<string, Record<string, { present: boolean; owned: boolean }>>
    port_open?: boolean | null
    owned?: boolean | null
    still_allowed_by_others?: boolean | null
    effective_backends?: string[]
    nft_blocked?: boolean
    nft_note?: string
    nft_shadow?: { policy_drop_present: boolean; dport_drop_rules: string[] } | null
  }
  port_open: boolean | null
  owned: boolean | null
  still_allowed_by_others: boolean | null
  changed: boolean
  backup: string
  rollback_hint: string
  // 注意：后端仍会返回 cloud_security_group（诊断用），但界面**不展示**它
  cloud_security_group?: { required: boolean; text: string }
  notes: string[]
  scope: string
  /** 失败时唯一要看的根因（内核原文，不是"失败了"） */
  kernel_error: string
  message: string
  is_ok: boolean
  is_partial: boolean
  is_failed: boolean
  impact?: Hy2FirewallImpact
  kctl?: { code: string; message: string; duration_ms?: number }
  command?: string[]
}

/** 一条启停/删除能力的可用性（真源 = kctl capabilities）。 */
export interface Hy2NodeOpEntry {
  supported: boolean
  key: string
  label: string
  root_required: boolean
  restarts_service: boolean
  reason: string
  note: string
}

/** 节点操作能力块：缺能力时按钮置灰 + 说明原因，不做"点了才知道"。 */
export interface Hy2NodeOps {
  available: boolean
  reason: string
  actions: Record<string, Hy2NodeOpEntry>
  supported_actions: string[]
  /** 内核启停状态机的 code → 中文三态（前端只画，不自己判定） */
  states: Record<string, { tone: string; label: string; rollback: boolean; what: string }>
  kctl: string
  notes: string[]
}

/** `POST /api/client/hysteria2/node/action` 的返回（成功与失败同构）。 */
export interface Hy2NodeActionResult {
  ok: boolean
  action: string
  action_label: string
  state: string
  state_label: string
  state_tone: 'ok' | 'warn' | 'bad'
  rollback: boolean
  state_what: string
  node: string
  unit: string
  file: string
  changed: boolean
  previous_state: string
  final_state: string
  enabled: string
  /** 内核 FATAL 原文（失败时唯一要看的根因） */
  kernel_error: string
  message: string
  log_tail: string[]
  is_ok: boolean
  is_rolled_back: boolean
  is_failed: boolean
  kctl?: { code: string; message: string; duration_ms?: number }
  command?: string[]
}

/** `POST /api/client/hysteria2/node/delete` 的返回。 */
export interface Hy2NodeDeleteResult {
  ok: boolean
  node: string
  removed: boolean
  already_gone: boolean
  backup: string
  backup_dir: string
  removed_paths: string[]
  unit: string
  message: string
}
export interface Hy2RelayMapping {
  index: number; line: number; proto: string; listen: string; remote: string; malformed: boolean
  /** 同 listen（新版 kctl 叫 local）；port = 本地端口数字；enabled = 已写进 client-relay.yaml */
  local: string; port: number; enabled: boolean
}
/** 建节点表单的"规则"与"默认值"：**全部来自后端**（`hy2.CREATE_DEFAULTS` /
 *  `hy2.CREATE_CONSTRAINTS`，源头是 hy2-panel-b.sh 里"直接回车"的默认与
 *  kctl.sh 的真实参数表）。前端不写死这些数字，避免两处漂移。 */
export interface Hy2CreateDefaults {
  name_template: string
  port_min: number
  port_max: number
  hop_range: string
  /** 端口跳跃「填个数」的默认（kctl --hop-count）与其上下限 */
  hop_count: number
  hop_count_min: number
  hop_count_max: number
  /** 自动挑端口/区间的扫描窗口（kctl server ports free 的默认：10000-65000） */
  free_port_min: number
  free_port_max: number
  /** ECH 表单默认模式（own = 内核现生成；老 kctl 会退回 off） */
  ech_mode: string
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
  /** 内核自己声明的默认值（capabilities.defaults；老 kctl 没有这一段） */
  caps_defaults?: Record<string, string>
  /** 四个可选能力：端口跳跃 / ECH / 拥塞控制 / BBR profile。
   *  **这台机器的 kctl 认不认、默认值是多少，全看这里** —— 前端不写死。
   *  老后端没有这个字段时按"都不支持"渲染（降级，不白屏）。 */
  fields?: CreateExtraFields
  /** `kctl server ports free` 在这台机器上能不能用（「自动挑选」按钮的依据）。
   *  老 kctl 没有这条只读命令 → supported=false + reason，按钮置灰并说明原因。 */
  ports_free?: Hy2PortsFree
}
/** 只读探测命令的可用性（后端 `ports_free_availability()` 的产物）。 */
export interface Hy2PortsFree {
  supported: boolean
  command: string
  kctl_command: string
  min: number
  max: number
  proto: string
  count_min: number
  count_max: number
  root_required: boolean
  reason: string
}
/** `POST /api/client/hysteria2/ports/free` 的返回。 */
export interface Hy2FreePorts {
  ok: boolean
  range: string; start: number; end: number; count: number
  scanned_ms?: number
  skipped: { start: number; range: string; blocked_count: number
    blocked: { port: number; why: string }[] }[]
  skipped_count: number
  methods: string[]
  proto: string
  base: number[] | string
  avoided_node_ranges: { node: string; start: number; end: number; range: string }[]
  attempts?: number
}
/** `POST /api/client/hysteria2/ports/check` 的返回。 */
export interface Hy2PortCheck {
  port: number
  ok: boolean
  free: boolean
  reasons: { kind: string; message: string; node?: string; range?: string }[]
  suggestion: number | null
  checked_against: string[]
  ports_free_supported: boolean
}
export interface Hy2CreatedNode {
  name: string; file: string; cert: string; key: string; sni: string
  port: number; obfs: boolean; bandwidth: string; unit: string
  unit_template: boolean; started: boolean; client_yaml: string
  /** 这几项是 PCC 实际请求的值（内核 payload 不回时就回显请求值） */
  hop?: string; hop_count?: number
  hop_pick?: { range?: string; scanned_ms?: number; skipped_count?: number } | null
  ech?: string; ech_mode?: string; ech_public_name?: string; ech_domain?: string
  /** ⭐ 客户端要的 configList（base64，来自 pem 的 ECH CONFIGS 块） */
  ech_config_list?: string
  ech_dns_verified?: boolean | null
  congestion?: string; bbr_profile?: string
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
/** 证书本身合格、但**当前进程读不到/复制不了**的那批（后端 `certs.blocked_certs()`）。
 *  仍然列在下拉里，只是标灰 + 显示 reason——用户报的"点了才报证书复制失败"就是这么修的。 */
export interface Hy2CertBlocked extends Hy2CertCandidate {
  reason: string
  copyable: boolean
}
export interface Hy2Overview {
  kernel: string
  role: string
  available: boolean
  state: string
  reason: string | null
  kctl: string
  nodes: Hy2Node[]
  counts: { nodes: number; nodes_active: number; nodes_never_started: number
    relay_mappings: number }
  relay: {
    available: boolean; reason: string | null; ready: boolean; count: number
    mappings: Hy2RelayMapping[]
    /** 映射有没有"写进配置"：pending_apply=true 就是"改了还没应用" */
    applied_count?: number; pending_count?: number; pending_apply?: boolean
    conf_file?: string; present?: boolean
    server: { addr: string; sni: string; auth_set: boolean; source: string; node?: string }
    service?: { unit: string; unit_file?: string; unit_file_present?: boolean
      active: string; enabled: string }
    files: Record<string, { path: string; present: boolean; active?: string
      enabled?: string; tcp_forwarding?: number; udp_forwarding?: number }>
    /** 中继写能力（真源 = kctl capabilities；缺就灰按钮 + 原因） */
    ops?: RelayOps
    /** 三步向导状态机（后端 relay_wizard 算好，前端只画） */
    wizard?: RelayWizardState
    protos?: { id: string; note: string }[]
    apply_states?: Record<string, RelayStatefulLabel>
    probe_states?: Record<string, RelayStatefulLabel>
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
  /** 防火墙只读探测（`kctl server firewall`）：只为了回答"首端口放行了吗" */
  firewall: Hy2Firewall
  /** 启停/删除的写能力（kctl capabilities 的真值；缺能力就灰按钮 + 原因） */
  node_ops: Hy2NodeOps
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
  /** 四个可选能力（kctl 的 --hop/--hop-count / --ech-mode / --congestion / --bbr-profile） */
  hopOn: boolean
  /** 主路径 = count（只填个数，内核挑）；高级 = manual（手工区间） */
  hopMode: HopMode
  hopCount: string
  hopStart: string; hopEnd: string
  echMode: string; echPublicName: string; echDomain: string
  congestion: string; bbrProfile: string
}

/** 把表单里这四项的取值收成一个纯对象，交给 `lib/hy2CreateForm.ts` 校验。 */
function extrasOf(f: CreateForm): CreateExtras {
  return {
    hopOn: f.hopOn, hopMode: f.hopMode, hopCount: f.hopCount,
    hopStart: f.hopStart, hopEnd: f.hopEnd,
    echMode: f.echMode, echPublicName: f.echPublicName, echDomain: f.echDomain,
    congestion: f.congestion, bbrProfile: f.bbrProfile,
  }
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

function emptyForm(d: Hy2CreateDefaults, taken: string[], certs: Hy2CertCandidate[],
  fields?: CreateExtraFields): CreateForm {
  const usable = certs.length > 0
  const port = randomPort(d)
  const hop = defaultHop(port, fields?.hop)
  return {
    name: defaultNodeName(d, taken),
    port,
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
    // 这四项的默认值来自内核 capabilities（后端 create.fields）：前端不写死。
    // 端口跳跃默认关；打开后主路径是「填个数」（默认 10，内核自动挑区间）。
    hopOn: false,
    hopMode: 'count',
    hopCount: String(fields?.hop?.count?.default ?? HOP_COUNT_FALLBACK.default),
    hopStart: hop.hopStart,
    hopEnd: hop.hopEnd,
    // ECH 默认 = 后端给的 default_mode（own：内核现生成密钥 + 幌子域名预填伪装域名）；
    // 老 kctl 只有 on|off → default_mode='off'，表单照旧关闭。
    echMode: fields?.ech?.default_mode ?? 'off',
    echPublicName: fields?.ech?.default_public_name ?? '',
    echDomain: '',
    congestion: '',
    bbrProfile: '',
  }
}

function validateForm(f: CreateForm, c: Hy2CreateConstraints,
  fields?: CreateExtraFields): string[] {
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
  // 四个可选能力（端口跳跃 / ECH / 拥塞控制 / BBR profile）：
  // 规则在 lib/hy2CreateForm.ts（纯函数，后端再用同一套拒一次）。
  // `--hop` 起点 ≠ 端口 就是这里拦下来的（内核那边会 exit 2）。
  errs.push(...checkCreateExtras(extrasOf(f), f.port, fields))
  return errs
}

export function Hy2CreateNode({ view, onCreated }:
  { view: Hy2Overview; onCreated: () => void }) {
  const [open, setOpen] = useState(false)
  const [certs, setCerts] = useState<Hy2CertCandidate[]>([])
  // 证书本身合格、但当前进程读不到/复制不了的那批（下拉里标灰 + 写原因）
  const [blockedCerts, setBlockedCerts] = useState<Hy2CertBlocked[]>([])
  const [certNote, setCertNote] = useState('')
  const [form, setForm] = useState<CreateForm>(() => emptyForm(
    view.create.defaults, view.nodes.map((n) => n.name), []))
  const [errs, setErrs] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<Hy2CreateResult | null>(null)
  const [failure, setFailure] = useState<{ code: string; message: string; errors: string[] } | null>(null)
  /** 「建完问一句」：创建成功之后**不自动启动**，而是给一个明确的「立即启动」按钮。
   *  启动结果按内核的三态呈现（成功带 final_state / 失败带 kernel_error 原文 / 已回滚）。 */
  const [startBusy, setStartBusy] = useState(false)
  const [startOutcome, setStartOutcome] = useState<Hy2NodeActionResult | null>(null)
  /** 自动挑选端口/区间时的忙闲与错误（按钮上的 Spinner 与说明） */
  const [pickBusy, setPickBusy] = useState<'' | 'port' | 'hop'>('')
  const [pickErr, setPickErr] = useState('')
  /** 端口预检（`ports/check`）**自己失败**时的黄条：不拦创建，但绝不静默吞掉 */
  const [portWarn, setPortWarn] = useState('')
  /** 「自动挑一个空闲端口」的结果（显示"已检测空闲 / 扫描 xx ms"） */
  const [portInfo, setPortInfo] = useState<Hy2PortCheck | null>(null)
  /** 「自动挑选」挑出来的跳跃区间预览：将使用 30000-30009（已检测空闲） */
  const [hopPreview, setHopPreview] = useState<Hy2FreePorts | null>(null)
  /** 高级：手工指定区间（折叠区） */
  const [advancedHop, setAdvancedHop] = useState(false)

  const c = view.create.constraints
  const d = view.create.defaults
  // 四个可选能力的真值（这台机器的 kctl 认不认、默认多少、约束是什么）全在这里
  const fields = view.create.fields ?? {}
  const fHop = fields.hop
  const fEch = fields.ech
  const fCong = fields.congestion
  const fBbr = fields.bbr_profile
  // `kctl server ports free` 的可用性：老 kctl 没有这条命令 → 按钮置灰 + 说明原因
  const pf: Hy2PortsFree = view.create.ports_free ?? {
    supported: false, command: 'server.ports.free', kctl_command: '',
    min: d.free_port_min ?? 10000, max: d.free_port_max ?? 65000, proto: 'both',
    count_min: 1, count_max: 100, root_required: false,
    reason: '这台机器的后端没有返回 ports_free 信息（PCC 版本较旧，或 kctl 不可用）',
  }
  const freeMin = pf.min || d.free_port_min || 10000
  const freeMax = pf.max || d.free_port_max || 65000
  const countOk = hopCountSupported(fHop) && pf.supported
  const countMin = fHop?.count?.min ?? 1
  const countMax = fHop?.count?.max ?? 100
  const set = useCallback(<K extends keyof CreateForm>(k: K, v: CreateForm[K]) => {
    setForm((f) => ({ ...f, [k]: v }))
    setErrs([])
  }, [])

  /** 端口一改，端口跳跃的起点**跟着改**：内核规定「跳跃时主监听端口恒为区间起点」，
   *  起点 ≠ 端口 会被内核 exit 2 拒绝。这里联动是首要防线，validateForm 里的
   *  `checkHop` 是第二道（状态被改坏时仍然拦得住并说清怎么改）。
   *  「填个数」模式下预先挑好的区间会作废（因为起点变了），提示重新挑选。 */
  const setPort = useCallback((v: string) => {
    setForm((f) => {
      if (!f.hopOn) return { ...f, port: v }
      if (f.hopMode === 'manual') {
        const hop = defaultHop(v, fHop)
        return { ...f, port: v, hopStart: hop.hopStart, hopEnd: hop.hopEnd }
      }
      // count 模式：区间是自动挑的，端口改了 → 预览作废，等用户再点「自动挑选」
      return { ...f, port: v }
    })
    setHopPreview(null)
    setPortInfo(null)
    setPickErr('')
    setErrs([])
  }, [fHop])

  const toggleHop = useCallback((on: boolean) => {
    setForm((f) => (on ? { ...f, hopOn: true, ...defaultHop(f.port, fHop) }
      : { ...f, hopOn: false }))
    setHopPreview(null)
    setPickErr('')
    setErrs([])
  }, [fHop])

  /** 「自动挑一个空闲端口」：后端 → `kctl server ports free --count 1 --min 10000`。
   *  用户明确要求："默认就建议一个"——打开表单时也会自动跑一次（见 openModal）。 */
  const pickPort = useCallback(async () => {
    if (!pf.supported) return
    setPickBusy('port'); setPickErr('')
    try {
      const r = await api.post<Hy2FreePorts>('/api/client/hysteria2/ports/free', {
        count: 1, min: freeMin, max: freeMax, proto: pf.proto,
      })
      setForm((f) => ({ ...f, port: String(r.start) }))
      setHopPreview(null)
      setPortInfo({
        port: r.start, ok: true, free: true, reasons: [], suggestion: null,
        checked_against: [], ports_free_supported: true,
      })
    } catch (e) {
      setPortInfo(null)
      const ae = e instanceof ApiError ? e : null
      setPickErr(ae?.message ?? (e instanceof Error ? e.message : String(e)))
    } finally { setPickBusy('') }
  }, [freeMax, freeMin, pf.proto, pf.supported])

  /** 端口校验（走后端：已有节点区间 + 真实占用 + 跳跃起点联动）。
   *  失败**不阻断**输入，只把"为什么不行 + 建议值"显示出来（用户报"手动填端口各种问题"）。 */
  const checkPortNow = useCallback(async (port: string, hopOn: boolean,
    hopStart?: string, hopEnd?: string) => {
    if (!/^\d+$/.test(port.trim())) { setPortInfo(null); return }
    try {
      const body: Record<string, unknown> = { port: Number(port.trim()) }
      if (hopOn) {
        if (/^\d+$/.test((hopStart ?? '').trim())) body.hop_start = Number((hopStart ?? '').trim())
        if (/^\d+$/.test((hopEnd ?? '').trim())) body.hop_end = Number((hopEnd ?? '').trim())
      }
      const r = await api.post<Hy2PortCheck>('/api/client/hysteria2/ports/check', body)
      setPortInfo(r)
    } catch {
      setPortInfo(null)     // 校验本身失败不冒充"端口有问题"
    }
  }, [])

  /** 「自动挑选」跳跃区间：后端 → `kctl server ports free --count N`，
   *  回填区间并把端口设成区间起点（内核硬要求：起点 = 主监听端口）。 */
  const pickHopRange = useCallback(async () => {
    if (!countOk) return
    const n = Number(form.hopCount.trim())
    if (!/^\d+$/.test(form.hopCount.trim()) || n < countMin || n > countMax) {
      setPickErr(`「要几个端口」要在 ${countMin}-${countMax} 之间（现在是 ${form.hopCount || '空'}）`)
      return
    }
    setPickBusy('hop'); setPickErr('')
    try {
      const r = await api.post<Hy2FreePorts>('/api/client/hysteria2/ports/free', {
        count: n, min: freeMin, max: freeMax, proto: pf.proto,
      })
      setHopPreview(r)
      setForm((f) => ({
        ...f, hopMode: 'count',
        port: String(r.start), hopStart: String(r.start), hopEnd: String(r.end),
      }))
      setPortInfo({
        port: r.start, ok: true, free: true, reasons: [], suggestion: null,
        checked_against: [], ports_free_supported: true,
      })
    } catch (e) {
      setHopPreview(null)
      const ae = e instanceof ApiError ? e : null
      setPickErr(ae?.message ?? (e instanceof Error ? e.message : String(e)))
    } finally { setPickBusy('') }
  }, [countMax, countMin, countOk, form.hopCount, freeMax, freeMin, pf.proto])

  /* 打开时重新摇默认值 + 拉一次本机证书候选（只有打开表单才扫，避免每次进页面都扫盘） */
  const openModal = useCallback(() => {
    setForm(emptyForm(d, view.nodes.map((n) => n.name), certs, fields))
    setErrs([]); setResult(null); setFailure(null)
    setStartOutcome(null); setStartBusy(false)
    setPortInfo(null); setHopPreview(null); setPickErr(''); setAdvancedHop(false)
    setOpen(true)
    // 「默认就建议一个」：打开表单就先让内核挑一个空闲端口（只读，不写任何文件）。
    // 老 kctl 没有 server ports free → 保持面板同区间的随机值，并显示原因。
    if (pf.supported) {
      api.post<Hy2FreePorts>('/api/client/hysteria2/ports/free', {
        count: 1, min: freeMin, max: freeMax, proto: pf.proto,
      })
        .then((r) => {
          setForm((f) => ({ ...f, port: String(r.start) }))
          setPortInfo({
            port: r.start, ok: true, free: true, reasons: [], suggestion: null,
            checked_against: [], ports_free_supported: true,
          })
        })
        .catch((e) => {
          setPickErr(e instanceof ApiError ? e.message
            : (e instanceof Error ? e.message : String(e)))
        })
    }
    api.get<{ candidates: Hy2CertCandidate[]; blocked?: Hy2CertBlocked[]
      reason: string }>(
      '/api/client/hysteria2/node/certificates')
      .then((r) => {
        const list = r.candidates ?? []
        setCerts(list)
        setBlockedCerts(r.blocked ?? [])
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
  }, [certs, d, fields, freeMax, freeMin, pf.proto, pf.supported, view.nodes])

  const submit = useCallback(async () => {
    const found = validateForm(form, c, fields)
    if (found.length) { setErrs(found); return }   // 校验失败**不发请求**
    setBusy(true); setFailure(null); setResult(null); setPortWarn('')
    // 提交前用后端再核一次端口（已有节点区间 + 真实占用 + 跳跃起点联动）：
    // 这一步失败就**不建**，把"为什么不行 + 建议值"直接摆在表单上。
    try {
      const chk = await api.post<Hy2PortCheck>('/api/client/hysteria2/ports/check', {
        port: Number(form.port.trim()),
        ...(form.hopOn && form.hopStart.trim() && form.hopEnd.trim()
          ? { hop_start: Number(form.hopStart.trim()), hop_end: Number(form.hopEnd.trim()) }
          : {}),
      })
      setPortInfo(chk)
      setPortWarn('')
      if (!chk.ok) {
        setErrs(chk.reasons.map((r) => r.message))
        setBusy(false)
        return
      }
    } catch (e) {
      // 校验服务本身失败（超时/老后端没有这个端点）**不拦创建**，但也**不静默**：
      // 端口只做了内核侧校验（内核 bind 探测看不到已停止节点的跳跃区间），必须让用户看见。
      setPortWarn(`端口预检没跑成：${e instanceof ApiError ? e.message
        : (e instanceof Error ? e.message : String(e))}`
        + '｜这次只做内核侧校验（建节点时 kctl 还会再查一次），建议先确认端口没被占用')
    }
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
    // 四项可选能力：只带"这台机器的 kctl 支持 + 用户真填了"的（见 buildExtrasBody）
    Object.assign(body, buildExtrasBody(extrasOf(form), fields))
    try {
      const r = await api.post<Hy2CreateResult>('/api/client/hysteria2/node', body)
      setResult(r)
      onCreated()
      reloadDoctorAfterWrite()          // 节点表变了：体检里的 nodes[]/灯必须重算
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
  }, [c, fields, form, onCreated])

  /** 「立即启动」：调后端 → `kctl server node start --name N`（与「节点」Tab 的按钮同一条路）。 */
  const startCreated = useCallback(async () => {
    if (!result) return
    setStartBusy(true); setStartOutcome(null)
    const node = result.node.name
    try {
      const r = await api.post<Hy2NodeActionResult>('/api/client/hysteria2/node/action',
        { node, action: 'start' })
      setStartOutcome(r)
      onCreated()
      reloadDoctorAfterWrite()          // 一键启动了节点：体检结论立刻作废重拉
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      const d = (ae?.detail ?? {}) as Partial<Hy2NodeActionResult>
      setStartOutcome({
        ok: false, action: 'start', action_label: '启动',
        state: (d.state as string) ?? ae?.code ?? 'error',
        state_label: (d.state_label as string) ?? '启动失败',
        state_tone: 'bad', rollback: !!d.rollback,
        state_what: (d.state_what as string) ?? '',
        node, unit: (d.unit as string) ?? result.node.unit,
        file: (d.file as string) ?? result.node.file, changed: !!d.changed,
        previous_state: (d.previous_state as string) ?? '',
        final_state: (d.final_state as string) ?? '',
        enabled: (d.enabled as string) ?? '',
        kernel_error: (d.kernel_error as string) ?? '',
        message: ae?.message ?? (e instanceof Error ? e.message : String(e)),
        log_tail: (d.log_tail as string[]) ?? [],
        is_ok: false, is_rolled_back: !!d.is_rolled_back, is_failed: d.is_failed !== false,
      })
    } finally {
      setStartBusy(false)
    }
  }, [onCreated, result])

  const disabled = !view.create.available
  const unsupported = new Set(c.unsupported_fields ?? [])
  /** 这台机器的 kctl 不支持的选项（旧 kctl 的降级清单）：只有这些才显示"不可设置"。
   *  优先读 capabilities 派生的 `create.fields`；老后端没有 fields 时退回
   *  `constraints.unsupported_fields`（与升级前的行为一致）。 */
  const extraUnsupported = ([
    ['port_hopping', 'hop', '端口跳跃'],
    ['ech', 'ech', 'ECH（加密 SNI）'],
    ['congestion', 'congestion', '拥塞控制'],
    ['bbr_profile', 'bbr_profile', 'BBR profile'],
  ] as const).filter(([key, field]) => (fields[field]
    ? !fields[field]!.supported
    : unsupported.has(key)))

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

          {/* ---------------- 端口（自动挑一个空闲端口 + 冲突校验） */}
          <Field label="监听端口（UDP）" required
            hint={`范围 ${c.port_min}-${c.port_max}；HY2 走 QUIC/UDP（放行时选 UDP）`}>
            <div className="flex flex-wrap items-center gap-1.5">
              <input className="input h-8 w-32 font-mono text-[12px]" value={form.port}
                inputMode="numeric" placeholder={`${freeMin}-${freeMax} 自动挑`}
                onChange={(e) => setPort(e.target.value)}
                onBlur={() => void checkPortNow(form.port, form.hopOn, form.hopStart, form.hopEnd)} />
              <button type="button" className="btn-outline btn-sm"
                onClick={() => void pickPort()}
                disabled={!pf.supported || pickBusy !== ''}
                title={pf.supported
                  ? pf.kctl_command
                  : `这台机器上的 kctl 没有只读探测命令（server ports free），没法自动挑空闲端口：${pf.reason}`}>
                {pickBusy === 'port' ? <Spinner className="h-3 w-3" /> : <Sparkles size={11} />} 自动挑一个空闲端口
              </button>
              <button type="button" className="btn-ghost btn-sm"
                onClick={() => setPort(randomPort(d))}
                title="按面板 generate_port 同区间随机（不探测占用）">
                <RefreshCw size={11} /> 随机
              </button>
              <CreateHelp field="port" />
            </div>
            <DefaultLine>
              默认：打开表单时用 <span className="font-mono">kctl server ports free --count 1 --min {freeMin}</span>
              {' '}先挑一个<b className="text-ink">当前空闲</b>的端口（{freeMin} 以上＝五位数；
              老 kctl 没有这条命令时退回 {d.port_min}-{d.port_max} 随机，按钮置灰并说明原因）。
              kctl 的 <span className="font-mono">--port</span> 是必填、没有内核默认值
            </DefaultLine>
            {portInfo && portInfo.ok && (
              <div className="mt-1 flex items-start gap-1 rounded-lg border border-ok/30 bg-ok-soft px-2 py-1 text-[10.5px] leading-relaxed text-ok">
                <CheckCircle2 size={10} className="mt-[2px] shrink-0" />
                <span>
                  端口 {portInfo.port} 已检测：本机没有程序占着它、也不落在任何已有节点的监听/跳跃区间里
                  {portInfo.checked_against.length > 0 ? `（已比对 ${portInfo.checked_against.length} 个节点）` : ''}
                </span>
              </div>
            )}
            {portInfo && !portInfo.ok && (
              <div className="mt-1 rounded-lg border border-warn/30 bg-warn-soft px-2 py-1 text-[10.5px] leading-relaxed text-warn">
                <div className="flex items-center gap-1 font-medium">
                  <AlertTriangle size={10} /> 这个端口有问题（还没发请求）
                </div>
                <ul className="mt-0.5 space-y-0.5">
                  {portInfo.reasons.map((r, i) => <li key={i}>· {r.message}</li>)}
                </ul>
                {portInfo.suggestion && (
                  <button type="button" className="btn-outline btn-sm mt-1"
                    onClick={() => { setPort(String(portInfo.suggestion)); setPortInfo(null) }}>
                    <Sparkles size={10} /> 改用建议的空闲端口 {portInfo.suggestion}
                  </button>
                )}
              </div>
            )}
            {pickErr && (
              <div className="mt-1 rounded-lg border border-warn/30 bg-warn-soft px-2 py-1 text-[10.5px] leading-relaxed text-warn">
                <AlertTriangle size={10} className="mr-1 inline" />{pickErr}
              </div>
            )}
            {portWarn && (
              <div className="mt-1 rounded-lg border border-warn/30 bg-warn-soft px-2 py-1 text-[10.5px] leading-relaxed text-warn">
                <AlertTriangle size={10} className="mr-1 inline" />
                <b>端口预检失败，这次只做了内核侧校验</b>：{portWarn}
              </div>
            )}
            {form.hopOn && (
              <div className="mt-1 flex items-start gap-1 rounded-lg border border-accent/25 bg-accent-soft px-2 py-1 text-[10.5px] leading-relaxed text-accent-ink">
                <Info size={10} className="mt-[2px] shrink-0" />
                <span>
                  端口跳跃开着：<b>起点必须等于端口</b>（内核强制，起点 ≠ 端口 会 exit 2 拒绝）。
                  「填个数」模式下端口会被设成自动挑选出来的区间起点；你手改端口 → 请重新点「自动挑选」
                </span>
              </div>
            )}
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
                <div className="mb-2 space-y-1.5">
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
                      {/* 不可用的证书**仍然列出来**，只是 select 里选不了（disabled）+ 写明原因。
                          这样用户不会"点了才发现复制失败"（真机 bug：/home/web/certs/* 属主 web）。 */}
                      {blockedCerts.length > 0 && (
                        <optgroup label="— 不可用（PCC 读不到/复制不了，点了必然失败）—">
                          {blockedCerts.map((x) => (
                            <option key={`blocked-${x.cert_path}`} value={x.cert_path} disabled>
                              ⚠ {x.domain} · {x.cert_path}（{x.reason}）
                            </option>
                          ))}
                        </optgroup>
                      )}
                    </select>
                  )}
                  {blockedCerts.length > 0 && (
                    <div className="rounded-lg border border-line bg-elevated px-2 py-1.5 text-[10.5px] leading-relaxed text-muted">
                      <div className="mb-0.5 flex items-center gap-1 font-medium text-[11px]">
                        <Lock size={10} className="text-muted" />
                        有 {blockedCerts.length} 个证书本机读不到/复制不了（已从候选里排除，仅列出）
                      </div>
                      <ul className="space-y-0.5">
                        {blockedCerts.slice(0, 3).map((x) => (
                          <li key={x.cert_path} className="break-all">
                            · <span className="font-mono">{x.cert_path}</span>：{x.reason}
                          </li>
                        ))}
                        {blockedCerts.length > 3 && (
                          <li className="text-faint">· 还有 {blockedCerts.length - 3} 个同类证书…</li>
                        )}
                      </ul>
                      <div className="mt-0.5 text-faint">
                        想用它们：先让 PCC 进程能读（<span className="font-mono">chown/chmod</span>），
                        或者改用域名走自签。
                      </div>
                    </div>
                  )}
                  {certs.length > 0 && blockedCerts.length === 0 && certNote && (
                    <div className="text-[10.5px] leading-relaxed text-faint">{certNote}</div>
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

          {/* ---------------- 端口跳跃（主：填个数自动挑；高级：手工区间） */}
          {fHop?.supported && (
            <Field label="端口跳跃（可选）"
              hint="一次开一整段 UDP 端口，客户端在这些端口间切换；起点就是主监听端口">
              <div className="flex flex-wrap items-center gap-1.5">
                <div className="flex items-center gap-1">
                  <button type="button"
                    className={clsx('btn-sm rounded-md border px-2 py-1 text-[11.5px]',
                      form.hopOn
                        ? 'border-accent bg-accent-soft text-accent-ink'
                        : 'border-line bg-elevated text-muted')}
                    onClick={() => toggleHop(true)}>开启</button>
                  <button type="button"
                    className={clsx('btn-sm rounded-md border px-2 py-1 text-[11.5px]',
                      !form.hopOn
                        ? 'border-accent bg-accent-soft text-accent-ink'
                        : 'border-line bg-elevated text-muted')}
                    onClick={() => toggleHop(false)}>关闭</button>
                </div>
                <CreateHelp field="hop" />
              </div>

              {form.hopOn && (
                <div className="mt-2 space-y-1.5">
                  {/* 主输入：要几个端口 */}
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[11.5px] text-muted">要几个端口</span>
                    <input className="input h-8 w-20 font-mono text-[12px]"
                      value={form.hopCount} inputMode="numeric"
                      min={countMin} max={countMax}
                      title={`1-${countMax}；填个数，内核自动挑连续这么多空闲端口`}
                      onChange={(e) => {
                        set('hopCount', e.target.value)
                        setHopPreview(null)
                      }} />
                    <button type="button" className="btn-outline btn-sm"
                      onClick={() => void pickHopRange()}
                      disabled={!countOk || pickBusy !== ''}
                      title={countOk
                        ? 'kctl server ports free --count N：只读探测，返回连续 N 个空闲端口'
                        : (fHop?.count?.reason
                          || '这台机器的 kctl 不支持 --hop-count 或没有 server ports free 只读命令')}>
                      {pickBusy === 'hop' ? <Spinner className="h-3 w-3" /> : <Sparkles size={11} />} 自动挑选
                    </button>
                    {!countOk && (
                      <Badge tone="neutral">自动挑选不可用</Badge>
                    )}
                  </div>
                  {!countOk && (
                    <div className="rounded-lg border border-line bg-elevated px-2 py-1 text-[10.5px] leading-relaxed text-muted">
                      {fHop?.count?.reason
                        || '这台机器的 kctl 没有 `--hop-count` 或 `server ports free`，'
                           + '只能用下面的「高级：手工指定区间」'}
                    </div>
                  )}
                  {hopPreview && (
                    <div className="rounded-lg border border-ok/30 bg-ok-soft px-2 py-1 text-[11px] leading-relaxed text-ok">
                      将使用 <span className="font-mono font-medium">{hopPreview.range}</span>
                      （已检测空闲：{hopPreview.count} 个连续端口，扫描 {hopPreview.scanned_ms ?? '?'} ms
                      {hopPreview.skipped_count > 0 ? `，跳过 ${hopPreview.skipped_count} 个含占用端口的候选` : ''}
                      {hopPreview.avoided_node_ranges.length > 0
                        ? `，并避开了 ${hopPreview.avoided_node_ranges.map((r) => r.node).join('/')} 的区间` : ''}）
                    </div>
                  )}
                  {!hopPreview && countOk && (
                    <div className="text-[10.5px] leading-relaxed text-faint">
                      还没挑选：点「自动挑选」让内核挑一段连续空闲端口（只读探测，不占端口）。
                      不点也能建，但区间由内核从端口起现挑，冲突会明确报回来
                    </div>
                  )}

                  {/* 高级：手工指定区间 */}
                  <div>
                    <button type="button"
                      className="flex items-center gap-1 text-[11px] text-muted hover:text-ink"
                      onClick={() => setAdvancedHop((v) => !v)}>
                      {advancedHop ? '▾' : '▸'} 高级：手工指定区间（给需要固定区间的人）
                    </button>
                    {advancedHop && (
                      <div className="mt-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <input className="input h-8 w-28 font-mono text-[12px]" value={form.hopStart}
                            inputMode="numeric" placeholder="起点"
                            title="跳跃起点必须等于监听端口（改端口会同时改这里）"
                            onChange={(e) => { set('hopStart', e.target.value); setHopPreview(null) }} />
                          <span className="text-faint">-</span>
                          <input className="input h-8 w-28 font-mono text-[12px]" value={form.hopEnd}
                            inputMode="numeric" placeholder="终点"
                            onChange={(e) => { set('hopEnd', e.target.value); setHopPreview(null) }} />
                          <button type="button" className="btn-ghost btn-sm"
                            onClick={() => setForm((f) => ({ ...f, hopStart: f.port, hopEnd: f.port }))}
                            title="起点必须等于端口（内核强制），点一下自动对齐">
                            起点=端口
                          </button>
                          <button type="button"
                            className={clsx('btn-sm rounded-md border px-2 py-1 text-[11.5px]',
                              form.hopMode === 'manual'
                                ? 'border-accent bg-accent-soft text-accent-ink'
                                : 'border-line bg-elevated text-muted')}
                            onClick={() => { set('hopMode', 'manual'); setHopPreview(null) }}>
                            {form.hopMode === 'manual' ? '已用手工区间' : '改用手工区间'}
                          </button>
                          {form.hopMode === 'count' && countOk && (
                            <span className="text-[10.5px] text-faint">
                              （现在提交会按「填个数」走 --hop-count；点左边按钮才改用手工 --hop）
                            </span>
                          )}
                        </div>
                        <div className="text-[10.5px] leading-relaxed text-faint">
                          格式「起点-终点」，要求 1024 ≤ 起点 ≤ 终点 ≤ 65535、跨度 ≤{' '}
                          {fHop.constraints?.span_max ?? 10000} 个端口（跨度越小，本机规则越少）
                        </div>
                      </div>
                    )}
                  </div>

                  {form.hopStart.trim() !== form.port.trim() && (
                    <div className="rounded-lg border border-warn/30 bg-warn-soft px-2 py-1 text-[10.5px] leading-relaxed text-warn">
                      起点（{form.hopStart || '空'}）和监听端口（{form.port || '空'}）不一致：
                      <b>起点必须等于端口（内核强制）</b>，不一致会被 exit 2 拒绝。
                      点「自动挑选」重选区间，或把端口改成 {form.hopStart || '起点'}。
                    </div>
                  )}
                </div>
              )}

              <DefaultLine>
                默认：{fHop.default}（面板建节点时的默认是「否」）；打开后默认「要 {fHop?.count?.default ?? 10} 个端口」，
                由内核在 {freeMin} 以上只读挑连续空闲区间。
                面板建议区间 <span className="font-mono">{fHop.constraints?.range_hint ?? d.hop_range}</span>；
                <b className="text-ink">起点必须等于端口</b>（内核硬要求）
              </DefaultLine>
            </Field>
          )}

          {/* ---------------- ECH（kctl --ech-mode off|own|public） */}
          {fEch?.supported && (
            <Field label="ECH（加密 SNI）"
              hint="把内层 SNI 加密，中间设备只看到外层幌子域名">
              <div className="flex flex-wrap items-center gap-1.5">
                <div className="flex items-center gap-1">
                  {(fEch?.modes?.length ? fEch.modes : ECH_MODES_FALLBACK).map((mode) => {
                    const on = ((form.echMode || 'off') === mode)
                    const label = mode === 'off' ? '关闭（off）'
                      : mode === 'own' ? '自有 ECH（own）'
                        : mode === 'public' ? '已发布（public）' : mode
                    return (
                      <button key={mode} type="button"
                        className={clsx('btn-sm rounded-md border px-2 py-1 text-[11.5px]',
                          on ? 'border-accent bg-accent-soft text-accent-ink'
                            : 'border-line bg-elevated text-muted')}
                        title={mode === 'own' ? '内核现生成密钥对（hysteria ech --public-name <幌子域名>）'
                          : mode === 'public' ? '自有密钥 + 校验发布域名 DNS 里的 ech= 就是本节点这把'
                            : '不写 ech 块（不开也能连）'}
                        onClick={() => {
                          setForm((f) => ({
                            ...f, echMode: mode,
                            // 打开 own 时幌子域名留空 → 下面 DefaultLine 说明会取伪装域名
                            echDomain: mode === 'public' ? f.echDomain : f.echDomain,
                          }))
                        }}>
                        {label}
                      </button>
                    )
                  })}
                </div>
                <CreateHelp field="ech" />
                {!fEch?.mode_supported && <Badge tone="neutral">这台 kctl 只有 on/off</Badge>}
              </div>

              {(form.echMode === 'own' || form.echMode === 'public' || form.echMode === 'on') && (
                <div className="mt-2 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="w-24 shrink-0 text-[11px] text-muted">幌子域名</span>
                    <input className="input h-8 w-52 font-mono text-[12px]" value={form.echPublicName}
                      placeholder={form.domain || 'bing.com'}
                      onChange={(e) => set('echPublicName', e.target.value)} />
                    <span className="text-[10.5px] text-faint">
                      外层明文的 public-name；留空＝用伪装域名（{form.domain || 'bing.com'}）
                    </span>
                  </div>
                  {form.echMode === 'public' && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="w-24 shrink-0 text-[11px] text-muted">发布域名</span>
                      <input className="input h-8 w-52 font-mono text-[12px]" value={form.echDomain}
                        placeholder="你实际连的域名"
                        onChange={(e) => set('echDomain', e.target.value.trim())} />
                      <span className="text-[10.5px] text-faint">
                        它的 HTTPS/SVCB 记录里必须有本节点 configList 的 ech=
                        （借用 Cloudflare 的公开 ECH 会被内核 exit 5 拒绝）
                      </span>
                    </div>
                  )}
                </div>
              )}

              <div className="mt-1 rounded-lg border border-line bg-elevated px-2 py-1.5 text-[10.5px] leading-relaxed text-muted">
                <div className="flex items-center gap-1 font-medium text-[11px]">
                  <Info size={10} /> ECH 怎么理解（三条就够）
                </div>
                <ul className="mt-0.5 space-y-0.5">
                  <li>· <b className="text-ink">不开 ECH 也能连</b>：服务端照样接受不开 ECH 的客户端，关掉不影响可用性。</li>
                  <li>· <b className="text-ink">自有 ECH 不改变 SNI 的用途</b>：内层 SNI 仍是真实证书域名，
                    仍然决定证书校验（写错照样 0x150），只是对中间设备不可见。</li>
                  <li>· 选了 own 会让内核现生成密钥（<span className="font-mono">hysteria ech --public-name</span>），
                    建完这里会给出<b className="text-ink">客户端要填的 configList</b>，可一键复制；
                    客户端必须是官方 hysteria 内核（mihomo/v2rayN 不认 ech）。</li>
                  {fEch?.mode_note && <li>· {fEch.mode_note}</li>}
                </ul>
                {!fEch?.mode_supported && fEch?.mode_reason && (
                  <div className="mt-1 text-warn">{fEch.mode_reason}</div>
                )}
              </div>

              <DefaultLine>
                默认：{fEch?.default_mode === 'own'
                  ? '自有 ECH（own）+ 幌子域名预填伪装域名（可改）'
                  : '关闭（off，内核/面板的默认）'}。
                要求内核 ≥ <span className="font-mono">
                  {fEch.constraints?.min_engine_version ?? '2.12.3'}</span>
                （低于它内核直接 exit 2 拒绝）；外层的「发布域名」只有 public 模式才需要
              </DefaultLine>
            </Field>
          )}

          {/* ---------------- 拥塞控制 + BBR profile（kctl --congestion / --bbr-profile） */}
          {fCong?.supported && (
            <Field label="拥塞控制（可选）"
              hint="只在该方向没有填带宽（没走 Brutal）时才起作用">
              <div className="flex flex-wrap items-center gap-1.5">
                <select className="input h-8 w-52 text-[11.5px]" value={form.congestion}
                  onChange={(e) => {
                    const v = e.target.value
                    // reno/不设置 时把 profile 清掉：内核只认 bbr+profile（否则 exit 2）
                    setForm((f) => ({
                      ...f, congestion: v,
                      bbrProfile: v === 'bbr' ? f.bbrProfile : '',
                    }))
                    setErrs([])
                  }}>
                  <option value="">不设置（内核默认/自动）</option>
                  {(fCong.values?.length ? fCong.values : CONGESTION_FALLBACK)
                    .map((v) => <option key={v} value={v}>{v}</option>)}
                </select>
                <CreateHelp field="congestion" />
              </div>
              <DefaultLine>
                默认：{fCong.default}（有带宽＝Brutal，没有＝BBR）。
                官方建议两端设成一致，只改一端效果打折
              </DefaultLine>
            </Field>
          )}

          {fBbr?.supported && (
            <Field label="BBR profile（可选）"
              hint="只在拥塞控制选了 bbr 时可填；选「稳妥/激进」影响 BBR 的调优风格">
              <div className="flex flex-wrap items-center gap-1.5">
                <select className="input h-8 w-52 text-[11.5px]" value={form.bbrProfile}
                  disabled={form.congestion !== 'bbr'}
                  onChange={(e) => set('bbrProfile', e.target.value)}>
                  <option value="">不设置（内核按 standard）</option>
                  {(fBbr.values?.length ? fBbr.values : BBR_PROFILE_FALLBACK)
                    .map((v) => <option key={v} value={v}>{v}</option>)}
                </select>
                <CreateHelp field="bbr" />
              </div>
              <DefaultLine>
                默认：{fBbr.default}（内核字段名是 bbrProfile，不是老的 profile）。
                必须先把上面的拥塞控制选成 <span className="font-mono">bbr</span>，
                否则内核会 exit 2 拒绝
              </DefaultLine>
            </Field>
          )}

          {/* ---------------- 这台机器的 kctl 不支持的项：如实展示，不假装能填
               （只有旧版 kctl 才会走到这里；新 kctl 的对应控件在上面） */}
          {extraUnsupported.length > 0 && (
            <div className="rounded-lg border border-line bg-elevated/60 px-2.5 py-2">
              <div className="mb-1 flex items-center gap-1.5 text-[11.5px] font-medium">
                <Lock size={11} className="text-muted" />
                这台机器上的 kctl 不支持这 {extraUnsupported.length} 项，所以只展示、不能填
              </div>
              <div className="space-y-1 text-[10.5px] leading-relaxed text-muted">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span>端口跳跃：</span>
                  <Badge tone="neutral">默认关闭</Badge>
                  <span className="font-mono">区间默认 {d.hop_range}</span>
                  {extraUnsupported.some(([k]) => k === 'port_hopping') && (
                    <Badge tone="neutral">不可设置</Badge>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span>ECH（加密 SNI）：</span>
                  <Badge tone="neutral">默认关闭</Badge>
                  {extraUnsupported.some(([k]) => k === 'ech') && (
                    <Badge tone="neutral">不可设置</Badge>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <span>拥塞控制：</span>
                  <Badge tone="neutral">
                    默认 {d.congestion === 'default' ? '默认/自动' : d.congestion}
                  </Badge>
                  <span className="font-mono">BBR profile 默认 {d.bbr_profile}</span>
                  {extraUnsupported.some(([k]) => k === 'congestion') && (
                    <Badge tone="neutral">不可设置</Badge>
                  )}
                </div>
                <ul className="space-y-0.5 border-t border-line pt-1 text-faint">
                  {extraUnsupported.map(([key, field, label]) => (
                    <li key={key} className="break-words">
                      · <b className="text-muted">{label}</b>：
                      {fields[field]?.reason
                        || `这台机器的 kctl.sh 没有这个开关（capabilities 里没声明），要填请先升级内核侧的 kctl.sh`}
                    </li>
                  ))}
                </ul>
                <div className="text-faint">
                  临时要开这几项：进内核原生菜单建节点（服务端 → 1 多节点管理 → 2 新增节点）。
                </div>
              </div>
            </div>
          )}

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
                <div>
                  端口跳跃：<span className="font-mono">{result.node.hop || '未开启（单端口）'}</span>
                  {result.node.hop_count ? `（填了 ${result.node.hop_count} 个）` : ''}
                  {result.node.hop_pick?.scanned_ms != null
                    ? ` · 探测 ${result.node.hop_pick.scanned_ms} ms` : ''}
                </div>
                <div>
                  ECH：{result.node.ech === 'on' || result.node.ech_mode === 'own'
                    || result.node.ech_mode === 'public'
                    ? `已开启（${result.node.ech_mode || 'on'}）` : '未开启'}
                  {result.node.ech_public_name
                    ? `（幌子域名 ${result.node.ech_public_name}）` : ''}
                </div>
                <div>
                  拥塞控制：<span className="font-mono">{result.node.congestion || '内核默认'}</span>
                  {' · '}BBR profile：<span className="font-mono">{result.node.bbr_profile || '内核默认'}</span>
                </div>
                <div>启动：{result.node.started ? '已启动' : '未启动（要手动启动）'}</div>
                <div>耗时：{result.kctl.duration_ms} ms</div>
              </div>

              {/* 「建完问一句」：节点已创建但**没有启动** —— 这是故意的（先看再动），
                  但用户实测的第一句话就是"创建成功了，但它是停止的状态，为什么？"
                  所以这里把原因和下一步（一键启动）直接摆在结果卡上。 */}
              {!result.node.started && (
                <div className="mt-1.5 rounded-lg border border-warn/30 bg-warn-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-warn">
                  <div className="flex flex-wrap items-center gap-1.5 font-medium">
                    <Info size={12} /> 节点已创建，但<b>没有启动</b>
                    <button type="button" className="btn-outline btn-sm ml-auto"
                      disabled={startBusy} onClick={() => void startCreated()}
                      title="kctl server node start --name N（与「节点」Tab 的启动按钮同一条路）">
                      {startBusy ? <Spinner className="h-3 w-3" /> : <Play size={11} />} 立即启动
                    </button>
                  </div>
                  <div className="mt-0.5 text-[10.5px] text-muted">
                    为什么是停止的：建节点只写配置、不碰服务（先看再动 —— 端口/证书/ECH 配错了
                    应该先看见再决定）。点「立即启动」等价于 <span className="font-mono">systemctl enable --now</span>
                     那个单元；启动成功会回 <span className="font-mono">final_state=active</span>，
                    失败则把内核 FATAL 原文贴在下面。
                  </div>
                </div>
              )}
              {startOutcome && (
                <div className="mt-1.5"><Hy2NodeActionOutcome outcome={startOutcome} /></div>
              )}
              {result.node.ech_config_list ? (
                <div className="mt-1 rounded-lg border border-accent/30 bg-accent-soft px-2 py-1.5 text-[10.5px] leading-relaxed text-accent-ink">
                  <div className="mb-0.5 flex items-center gap-1 font-medium text-[11px]">
                    <Lock size={10} /> 已自动生成 ECH 密钥；<b>客户端需要这个 configList</b>
                    <button type="button" className="ml-auto flex items-center gap-1 text-muted hover:text-ink"
                      title="复制 configList（填到客户端 tls.ech）"
                      onClick={() => void navigator.clipboard?.writeText(result.node.ech_config_list ?? '')}>
                      <Copy size={11} /> 复制
                    </button>
                  </div>
                  <code className="block max-h-24 overflow-auto break-all font-mono text-[10px] text-ink">
                    {result.node.ech_config_list}
                  </code>
                  <div className="mt-0.5 text-faint">
                    来自本节点 ECH 密钥 pem 的 <span className="font-mono">ECH CONFIGS</span> 块；
                    客户端填 <span className="font-mono">tls.ech</span>（官方 hysteria 才能用）。
                    内层 SNI 仍然是 {result.node.sni || '证书域名'}，不因 ECH 而改变
                  </div>
                </div>
              ) : null}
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

/* ------------------------------------------------------------------ 节点 */
/** 「节点」Tab：**数据源是磁盘真相**（`kctl server nodes`），不是 PCC 的数据库。
 *
 *  用户的三个问题就是这一页要回答的：
 *    1. "创建成功了，但它是停止的状态，为什么？" → 每行都有状态徽标 + 「说明」里讲清楚
 *       建节点**故意不启动**（先看再动）；「未启用」= 从没启动过，「已停止」= 曾经跑过。
 *    2. "节点里面没有，而是在『节点与中继』里有这个东西" → 那本来就是同一批节点，
 *       以前放在两个地方。现在这里一张表就是全部（含未启动的）。
 *    3. "期望建完能直接启动，并且一目了然" → 建完结果卡上直接给「立即启动」，
 *       启动结果按三态显示：成功（final_state）/ 失败（kernel_error 原文）/ 已回滚。
 *
 *  一条硬边界不变：PCC 不碰 systemd、不写 /etc/hysteria。每个按钮都是一次
 *  `kctl server node start|stop|restart|delete`（后端透传）。
 */
type NodeActionKey = 'start' | 'stop' | 'restart'

/** 内核「enabled + active」→ 三态徽标。**不编**：读不到 enabled 就标「未启用（未读到）」。 */
function nodeStateView(n: Hy2Node): { tone: 'ok' | 'warn' | 'neutral'; label: string; hint: string } {
  const enabled = (n.enabled || '').toLowerCase()
  if (n.active) {
    return { tone: 'ok', label: '运行中', hint: `单元 ${n.unit} 正在跑（is-active=active）` }
  }
  if (enabled === 'enabled' || enabled === 'enabled-runtime') {
    return {
      tone: 'warn', label: '已停止',
      hint: `单元停着但 **已启用**（enabled）：机器重启后它会自己起来。状态=${n.state}`,
    }
  }
  if (enabled === 'unknown' || !enabled) {
    return {
      tone: 'neutral', label: '未启用',
      hint: `没读到单元的开机自启状态（老 kctl 没有 enabled 字段）。状态=${n.state}`,
    }
  }
  return {
    tone: 'neutral', label: '未启用',
    hint: `单元从未启动过（enabled=${enabled}）：建节点不启服务，要跑起来点「启动」。状态=${n.state}`,
  }
}

/** 启停结果的三态卡：成功 / 失败（带内核原文）/ 已回滚。
 *  与「出站与分流」的应用结果卡同一套口吻 —— 失败绝不只说"失败了"，
 *  一定把 `kernel_error` 原文 + `final_state` + `log_tail` 摆出来。 */
export function Hy2NodeActionOutcome({ outcome, onClose }:
  { outcome: Hy2NodeActionResult; onClose?: () => void }) {
  const tone = outcome.state_tone === 'ok' ? 'ok' : outcome.state_tone === 'warn' ? 'warn' : 'bad'
  const box = tone === 'ok' ? 'border-ok/30 bg-ok-soft text-ok'
    : tone === 'warn' ? 'border-warn/30 bg-warn-soft text-warn'
      : 'border-danger/30 bg-danger-soft text-danger'
  const Icon = tone === 'ok' ? CheckCircle2 : tone === 'warn' ? AlertTriangle : XCircle
  return (
    <div className={`rounded-lg border px-2.5 py-2 text-[11.5px] leading-relaxed ${box}`}>
      <div className="mb-1 flex flex-wrap items-center gap-1.5 font-medium">
        <Icon size={12} />
        {outcome.node} · {outcome.action_label}：{outcome.state_label}
        <Badge tone={tone === 'ok' ? 'ok' : tone === 'warn' ? 'warn' : 'bad'}>
          {outcome.changed ? '已改变状态' : '未改动'}
        </Badge>
        {outcome.state === 'ROLLED_BACK' || outcome.state === 'ROLLBACK_FAILED'
          ? <Badge tone="warn">回滚分支</Badge> : null}
        {onClose ? (
          <button type="button" className="ml-auto text-[10.5px] text-muted hover:text-ink"
            onClick={onClose}>收起</button>
        ) : null}
      </div>
      <div className="grid gap-x-4 gap-y-0.5 sm:grid-cols-2">
        <div>单元：<span className="font-mono">{outcome.unit || '—'}</span></div>
        <div>最终状态：<span className="font-mono">{outcome.final_state || '—'}</span>
          {outcome.enabled ? <span className="text-[10.5px]"> （enabled={outcome.enabled}）</span> : null}
        </div>
        <div>之前状态：<span className="font-mono">{outcome.previous_state || '—'}</span></div>
        {outcome.kctl?.duration_ms != null
          ? <div>耗时：<span className="tabular-nums">{outcome.kctl.duration_ms}</span> ms</div> : null}
      </div>
      {outcome.kernel_error ? (
        <div className="mt-1 rounded-lg border border-danger/25 bg-danger-soft px-2 py-1 font-mono text-[10.5px] text-danger">
          内核原文：{outcome.kernel_error}
        </div>
      ) : null}
      {outcome.log_tail?.length ? (
        <details className="mt-1">
          <summary className="cursor-pointer text-[10.5px] text-muted">
            内核日志尾（{outcome.log_tail.length} 行，journalctl -u {outcome.unit} -n 20）
          </summary>
          <pre className="mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded border border-line bg-elevated p-1.5 font-mono text-[10px] text-muted">
            {outcome.log_tail.join('\n')}
          </pre>
        </details>
      ) : null}
      <div className="mt-1 text-[10.5px] text-muted">{outcome.message || outcome.state_what}</div>
    </div>
  )
}

/* ------------------------------------------------------------------ 放行端口 / 撤销放行 */
const FW_PROTOS = [
  { value: 'udp', label: 'UDP（Hysteria 走 QUIC，默认）' },
  { value: 'tcp', label: 'TCP' },
  { value: 'both', label: 'TCP + UDP' },
] as const

/** 节点的「首端口」：跳跃区间只放行起点（内核 PREROUTING 会把其它端口 REDIRECT 过来）。 */
export function nodeFirstPort(n: Hy2Node): number {
  if (n.hop?.first_port) return n.hop.first_port
  const m = /:(\d+)(?:-\d+)?$/.exec(n.listen || '')
  return m ? Number(m[1]) : 0
}

/** 这个节点区间里由 pcc-auto 标记的规则（撤销放行只删这些）。 */
export function nodeAutoRules(n: Hy2Node): Hy2AutoRule[] {
  const own = n.firewall?.auto_rules || []
  if (own.length) return own
  return []
}

/** 影响预览：**用后端给的模板**填真值（不是前端另编一套说法）。
 *  后端没给模板（老版本）时退化成一句人话，弹窗照样能开。 */
function firewallImpact(view: Hy2Overview, port: number, proto: string,
  action: 'allow' | 'deny') {
  const fw = view.firewall
  const templates = (action === 'allow' ? fw.impact_templates : fw.deny_templates) || {}
  const active = (fw.backends_active || []).filter((b) => templates[b])
  const backends = active.length ? active : (templates[fw.backend] ? [fw.backend] : [])
  const protos = proto === 'both' ? ['udp', 'tcp'] : [proto]
  const willDo = backends.flatMap((b) => protos.map((p) => ({
    backend: b, proto: p,
    command: String(templates[b]).replace(/\{port\}/g, String(port)).replace(/\{proto\}/g, p),
  })))
  return {
    backends, protos, willDo,
    wontTouch: fw.wont_touch || [],
    backendNotes: backends.map((b) => fw.backends?.[b]).filter(Boolean) as string[],
    rollback: action === 'allow'
      ? `kctl.sh server firewall deny --port ${port} --proto ${proto}`
      : `kctl.sh server firewall allow --port ${port} --proto ${proto}`,
  }
}

/** 三态结果卡：已放行并验证通过 / 部分后端成功 / 失败（内核原文）。 */
function Hy2FirewallOutcome({ result }: { result: Hy2FirewallResult }) {
  const tone = result.is_ok ? 'ok' : (result.is_partial || result.state_tone === 'warn') ? 'warn' : 'bad'
  const box = tone === 'ok' ? 'border-ok/30 bg-ok-soft text-ok'
    : tone === 'warn' ? 'border-warn/30 bg-warn-soft text-warn'
      : 'border-danger/30 bg-danger-soft text-danger'
  const Icon = tone === 'ok' ? CheckCircle2 : tone === 'warn' ? AlertTriangle : XCircle
  return (
    <div className={`rounded-lg border px-2.5 py-2 text-[11.5px] leading-relaxed ${box}`}>
      <div className="mb-1 flex flex-wrap items-center gap-1.5 font-medium">
        <Icon size={12} />
        {result.action_label} · 端口 {result.port}/{result.proto}：{result.state_label}
        <Badge tone={tone === 'ok' ? 'ok' : tone === 'warn' ? 'warn' : 'bad'}>
          {result.changed ? '已改动规则' : '未改动'}
        </Badge>
        {result.verified?.port_open ? <Badge tone="ok">复查到规则</Badge> : null}
        {result.backends_active?.length
          ? <span className="font-mono text-[10.5px]">后端 {result.backends_active.join(' + ')}</span> : null}
      </div>
      {result.applied?.length ? (
        <div className="mt-1">
          <div className="text-[10.5px] font-semibold">已成功（{result.applied.length}）</div>
          <ul className="mt-0.5 space-y-0.5">
            {result.applied.map((a, i) => (
              <li key={i} className="break-all font-mono text-[10.5px]">
                · {a.backend}/{a.proto}：{a.rule}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {result.skipped?.length ? (
        <div className="mt-1 text-[10.5px]">
          跳过：
          {result.skipped.map((s, i) => (
            <span key={i} className="font-mono">
              {i ? '；' : ''}{s.backend}/{s.proto} {s.skipped === 'already_present' ? '（已经加过，幂等）'
                : s.skipped === 'not_present' ? '（本来就没有）'
                  : s.skipped === 'already_allowed_by_others' ? '（你手加的规则已放行，没动它）'
                    : `（${s.skipped}）`}
            </span>
          ))}
        </div>
      ) : null}
      {result.failed?.length ? (
        <div className="mt-1">
          <div className="text-[10.5px] font-semibold">失败（{result.failed.length}）</div>
          <ul className="mt-0.5 space-y-0.5">
            {result.failed.map((f, i) => (
              <li key={i} className="break-all font-mono text-[10.5px]">· {f.backend}/{f.proto}：{f.error}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {result.kernel_error && !result.is_ok ? (
        <div className="mt-1 rounded-lg border border-danger/25 bg-danger-soft px-2 py-1 font-mono text-[10.5px] text-danger">
          内核原文：{result.kernel_error}
        </div>
      ) : null}
      {result.verified?.still_allowed_by_others && result.action === 'deny' ? (
        <div className="mt-1 text-[10.5px]">
          注意：这个端口还被<b>你自己手加的规则</b>放着（PCC 不删别人的规则）。
        </div>
      ) : null}
      {result.backup ? (
        <div className="mt-1 text-[10.5px]">改动前规则集快照：<span className="font-mono">{result.backup}</span></div>
      ) : null}
      {result.message ? <div className="mt-1 text-[10.5px]">{result.message}</div> : null}
      {result.notes?.length ? (
        <ul className="mt-1 space-y-0.5 text-[10.5px] text-muted">
          {result.notes.slice(0, 4).map((x, i) => <li key={i}>· {x}</li>)}
        </ul>
      ) : null}
    </div>
  )
}

/** 「放行端口 / 撤销放行」弹窗：**先看影响再动手**（与删除节点同一套"先看再动"）。
 *
 *  预览里必须回答三件事：会调哪个后端、加/删什么规则、**不会**动什么。
 *  （主机之外的网络策略不在这里讲：它不是本机操作，讲了只会让人以为"点这个按钮没用"。）
 */
function Hy2FirewallDialog({ view, node, action, onClose, onDone }: {
  view: Hy2Overview
  node: Hy2Node
  action: 'allow' | 'deny'
  onClose: () => void
  onDone: () => void
}) {
  const defaultPort = action === 'deny'
    ? (nodeAutoRules(node)[0]?.port || nodeFirstPort(node))
    : nodeFirstPort(node)
  const [port, setPort] = useState(String(defaultPort || ''))
  const [proto, setProto] = useState<'udp' | 'tcp' | 'both'>('udp')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [result, setResult] = useState<Hy2FirewallResult | null>(null)

  const fw = view.firewall
  const op = fw.ops?.ops?.[action]
  const supported = !!op?.supported
  const portNum = Number(port) || 0
  const impact = firewallImpact(view, portNum || defaultPort, proto, action)
  const isAllow = action === 'allow'

  const run = async () => {
    setBusy(true); setErr('')
    try {
      const r = await api.post<Hy2FirewallResult>(
        `/api/client/hysteria2/firewall/${action}`,
        { node: node.name, port: portNum || undefined, proto })
      setResult(r)
      onDone()
      // 放行/撤销改了防火墙：体检里的 firewall.* 结论与节点行首端口标记都会变
      reloadDoctorAfterWrite()
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      const d = (ae?.detail ?? {}) as Partial<Hy2FirewallResult>
      // 失败也按同一张卡呈现（三态现场都在 detail 里）
      setResult({
        ok: false,
        action, action_label: isAllow ? '放行端口' : '撤销放行',
        state: (d.state as string) ?? ae?.code ?? 'error',
        state_label: (d.state_label as string) ?? '失败',
        state_tone: (d.state_tone as 'ok' | 'warn' | 'bad') ?? 'bad',
        partial: !!d.partial,
        state_what: (d.state_what as string) ?? '',
        node: node.name,
        port: Number(d.port ?? portNum) || portNum,
        proto: (d.proto as string) ?? proto,
        protos: (d.protos as string[]) ?? [],
        marker: (d.marker as string) ?? '',
        backend: (d.backend as string) ?? '',
        backends_active: (d.backends_active as string[]) ?? [],
        applied: (d.applied as Hy2FirewallResult['applied']) ?? [],
        skipped: (d.skipped as Hy2FirewallResult['skipped']) ?? [],
        failed: (d.failed as Hy2FirewallResult['failed']) ?? [],
        verified: (d.verified as Hy2FirewallResult['verified']) ?? {},
        port_open: (d.port_open as boolean | null) ?? null,
        owned: (d.owned as boolean | null) ?? null,
        still_allowed_by_others: (d.still_allowed_by_others as boolean | null) ?? null,
        changed: !!d.changed,
        backup: (d.backup as string) ?? '',
        rollback_hint: (d.rollback_hint as string) ?? '',
        cloud_security_group: fw.cloud_security_group,
        notes: (d.notes as string[]) ?? [],
        scope: (d.scope as string) ?? '',
        kernel_error: (d.kernel_error as string) ?? '',
        message: ae?.message ?? (e instanceof Error ? e.message : String(e)),
        is_ok: false,
        is_partial: !!d.is_partial,
        is_failed: d.is_failed !== false,
        impact: d.impact,
      })
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open onClose={() => { if (!busy) onClose() }} width="lg"
      title={<span className="flex items-center gap-2">
        <Lock size={13} className="text-accent" />
        {isAllow ? `放行端口 · ${node.name}` : `撤销放行 · ${node.name}`}
      </span>}
      footer={<div className="flex w-full items-center justify-end gap-2">
        <button className="btn-outline btn-sm" disabled={busy} onClick={onClose}>
          {result ? '关闭' : '取消'}
        </button>
        {!result ? (
          <button className={isAllow ? 'btn-primary btn-sm' : 'btn-danger btn-sm'}
            disabled={busy || !supported || !portNum}
            title={!supported ? (op?.reason || '这台机器上的 kctl 没有这个能力')
              : !portNum ? '先填端口' : ''}
            onClick={() => void run()}>
            {busy ? <Spinner className="h-3 w-3" /> : <Lock size={12} />}
            {isAllow ? '确认放行' : '确认撤销'}
          </button>
        ) : null}
      </div>}>
      <div className="space-y-2.5 text-[12px] leading-relaxed">
        {!supported ? (
          <div className="rounded-lg border border-warn/30 bg-warn-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-warn">
            <div className="mb-1 flex items-center gap-1.5 font-medium"><Lock size={12} /> 这台机器不能这样做</div>
            <div>{op?.reason || fw.ops?.reason || 'kctl 缺 server.firewall.allow|deny'}</div>
          </div>
        ) : null}

        {!result ? (
          <>
            {/* ---- 前端校验：区间一律拒绝（宿主侧只需首端口） ---- */}
            <div className="grid gap-2 sm:grid-cols-2">
              <Field label="端口（只填一个）" hint="跳跃区间只放行首端口：内核在 PREROUTING 就把其它端口 REDIRECT 过来">
                <input className="input font-mono" value={port} inputMode="numeric"
                  onChange={(e) => setPort(e.target.value.replace(/[^0-9]/g, ''))} />
              </Field>
              <Field label="协议" hint="Hysteria 走 QUIC/UDP；TCP 只在你有 TCP 服务时要放">
                <select className="input" value={proto}
                  onChange={(e) => setProto(e.target.value as 'udp' | 'tcp' | 'both')}>
                  {FW_PROTOS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
              </Field>
            </div>

            {/* ---- 影响预览 ---- */}
            <div className="rounded-lg border border-line bg-elevated px-2.5 py-2">
              <div className="mb-1 text-[11px] font-semibold">会做什么（先看清楚再点）</div>
              <div className="text-[11px] text-muted">
                命中后端：<span className="font-mono">{(fw.backends_active || []).join(' + ') || fw.backend || '—'}</span>
                {impact.backends.length > 1 ? '（每个后端各做一次，逐后端报告）' : ''}
              </div>
              <ul className="mt-1 space-y-0.5">
                {(impact.willDo.length ? impact.willDo : [{ backend: '—', proto: proto, command: '（后端模板没读到）' }])
                  .map((w, i) => (
                    <li key={i} className="break-all font-mono text-[10.5px] text-ink">· {w.command}</li>
                  ))}
              </ul>
              {impact.willDo.length ? (
                <div className="mt-1 text-[10.5px] text-faint">
                  幂等：同端口重复{isAllow ? '放行' : '撤销'}不会再加/删第二条；命令返回码不算数，内核会再复查一遍。
                </div>
              ) : null}
            </div>

            <div className="rounded-lg border border-line bg-elevated px-2.5 py-2">
              <div className="mb-1 text-[11px] font-semibold text-ok">不会动什么</div>
              <ul className="space-y-0.5 text-[11px] text-muted">
                {impact.wontTouch.map((x, i) => <li key={i}>· {x}</li>)}
                {isAllow ? null : (
                  <li>· <b className="text-ink">只删带 {`pcc-auto-${portNum || defaultPort}`} 标记的规则</b>，
                    你自己手加的规则一条都不删</li>
                )}
              </ul>
              {impact.backendNotes.length ? (
                <div className="mt-1 space-y-0.5 text-[10.5px] text-faint">
                  {impact.backendNotes.map((x, i) => <div key={i}>· {x}</div>)}
                </div>
              ) : null}
            </div>

            <div className="rounded-lg border border-line bg-elevated px-2.5 py-2 text-[10.5px] leading-relaxed text-faint">
              这一步只改<b className="text-muted">本机</b>防火墙；主机之外那一层（服务器服务商控制台的
              入站规则、上游交换机 ACL）PCC 看不到也改不到。
            </div>

            <div className="text-[10.5px] text-faint">
              撤销方式：<span className="font-mono">{impact.rollback}</span>
              {fw.ops?.ops?.[action]?.root_required ? '（要 root）' : ''}
            </div>
            {err ? (
              <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] text-danger break-words">
                {err}
              </div>
            ) : null}
          </>
        ) : (
          <>
            <Hy2FirewallOutcome result={result} />
            <div className="text-[10.5px] text-faint">
              PCC 只透传 <span className="font-mono">kctl server firewall {action}</span>；
              实际执行：<span className="font-mono">{(result.command || []).join(' ') || `server firewall ${action}`}</span>
            </div>
          </>
        )}
      </div>
    </Modal>
  )
}

export function Hy2NodesTab() {
  const [view, setView] = useState<Hy2Overview | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  /** `${action}:${node}` —— 只锁住正在动的那一行，其它行仍可看 */
  const [busy, setBusy] = useState('')
  const [outcome, setOutcome] = useState<Hy2NodeActionResult | null>(null)
  const [delNode, setDelNode] = useState<Hy2Node | null>(null)
  const [delErr, setDelErr] = useState('')
  const [delBusy, setDelBusy] = useState(false)
  /** 「放行端口 / 撤销放行」弹窗：先看影响预览再动手 */
  const [fwTarget, setFwTarget] = useState<{ node: Hy2Node; action: 'allow' | 'deny' } | null>(null)
  /** 「分享」抽屉：单节点四类客户端片段 + 分享/订阅链接（内容全部由 kctl 导出） */
  const [shareNode, setShareNode] = useState('')
  /** 当前体检范围（节点行点名字 = 选中它；体检面板与行内健康灯都跟它走） */
  const { focus: doctorFocus } = useDoctor()

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const v = await api.get<Hy2Overview>('/api/client/hysteria2/overview')
      setView(v)
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])  // eslint-disable-line react-hooks/exhaustive-deps

  const runAction = useCallback(async (node: string, action: NodeActionKey) => {
    setBusy(`${action}:${node}`)
    setOutcome(null)
    try {
      const r = await api.post<Hy2NodeActionResult>('/api/client/hysteria2/node/action',
        { node, action })
      setOutcome(r)
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      const d = (ae?.detail ?? {}) as Partial<Hy2NodeActionResult>
      // 失败也要按同一张卡呈现（内核的 state/kernel_error/log_tail 都在 detail 里）
      setOutcome({
        ok: false, action, action_label: (d.action_label as string) ?? action,
        state: (d.state as string) ?? ae?.code ?? 'error',
        state_label: (d.state_label as string) ?? '失败',
        state_tone: (d.state_tone as 'ok' | 'warn' | 'bad') ?? 'bad',
        rollback: !!d.rollback, state_what: (d.state_what as string) ?? '',
        node, unit: (d.unit as string) ?? '', file: (d.file as string) ?? '',
        changed: !!d.changed,
        previous_state: (d.previous_state as string) ?? '',
        final_state: (d.final_state as string) ?? '',
        enabled: (d.enabled as string) ?? '',
        kernel_error: (d.kernel_error as string) ?? '',
        message: ae?.message ?? (e instanceof Error ? e.message : String(e)),
        log_tail: (d.log_tail as string[]) ?? [],
        is_ok: false, is_rolled_back: !!d.is_rolled_back,
        is_failed: d.is_failed !== false,
      })
    } finally {
      setBusy('')
      void load()
      // 启停改了单元状态：体检缓存必须作废并重拉，否则同一行会出现
      // 「运行中」+「体检：服务没在跑」两个互相打脸的徽标。
      reloadDoctorAfterWrite()
    }
  }, [load])

  const doDelete = useCallback(async () => {
    if (!delNode) return
    setDelBusy(true); setDelErr('')
    try {
      const r = await api.post<Hy2NodeDeleteResult>('/api/client/hysteria2/node/delete',
        { node: delNode.name, confirm: 'DELETE' })
      setDelNode(null)
      setOutcome({
        ok: true, action: 'delete', action_label: '删除', state: 'OK',
        state_label: r.removed ? '已删除' : '本来就不存在',
        state_tone: 'ok', rollback: false,
        state_what: '内核先备份再删（幂等：本来不存在也算成功）',
        node: delNode.name, unit: r.unit, file: '', changed: r.removed,
        previous_state: '', final_state: r.removed ? 'removed' : 'absent',
        enabled: '', kernel_error: '',
        message: r.removed
          ? `配置/证书/ECH 密钥已删；备份在 ${r.backup || r.backup_dir}`
          : '节点本来就不存在（幂等，没做任何改动）',
        log_tail: [], is_ok: true, is_rolled_back: false, is_failed: false,
      })
      void load()
      reloadDoctorAfterWrite()          // 删了节点：体检里那个节点/灯必须消失或重算
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      setDelErr(ae?.message ?? (e instanceof Error ? e.message : String(e)))
    } finally {
      setDelBusy(false)
    }
  }, [delNode, load])

  if (loading && !view) {
    return <div className="flex h-40 items-center justify-center gap-2 text-[12px] text-muted">
      <Spinner /> 正在通过 kctl 读磁盘上的真实节点…
    </div>
  }
  if (err && !view) {
    return <Card className="p-4">
      <div className="text-[12.5px] font-medium text-danger">读取失败</div>
      <div className="mt-1 text-[11.5px] leading-relaxed text-muted">{err}</div>
      <button className="btn-outline btn-sm mt-3" onClick={() => void load()}><RefreshCw size={12} /> 重试</button>
    </Card>
  }
  if (!view) return null
  if (!view.available) {
    return <Card>
      <EmptyState icon={<AlertTriangle size={18} />} title="这台机器上读不到 HY2 节点"
        hint={view.reason || 'kctl 不可用：节点列表来自 `kctl server nodes`，PCC 不自己去解析 /etc/hysteria。'}
        action={<button className="btn-outline btn-sm" onClick={() => void load()}>
          <RefreshCw size={12} /> 再试一次</button>} />
    </Card>
  }

  const ops = view.node_ops
  const fw = view.firewall
  const opOf = (a: string) => ops?.actions?.[a]
  const opsDisabled = (a: string) => !opOf(a)?.supported
  const opsReason = (a: string) => opOf(a)?.reason || '这台机器上不能做这个操作'
  // 「放行端口 / 撤销放行」能不能点（真源 = kctl capabilities 的 server.firewall.allow|deny）
  const fwAvail = view.firewall?.ops
  const fwOps = {
    ok: !!(fwAvail?.available && fwAvail?.ops?.allow?.supported),
    reason: fwAvail?.reason || fwAvail?.ops?.allow?.reason
      || '这台机器上的 kctl.sh 没有 server.firewall.allow（升级 hysteria2-core 后才有）',
  }

  return (
    <div className="space-y-3">
      {view.partial && (
        <div className="rounded-lg border border-warn/25 bg-warn-soft px-3 py-2 text-[11.5px] leading-relaxed text-warn">
          有字段没读到（PCC 不做推断，缺的显示为 —）：{view.partial_fields.slice(0, 6).join('；')}
          {view.partial_fields.length > 6 ? ` 等 ${view.partial_fields.length} 项` : ''}
        </div>
      )}

      {outcome && <Hy2NodeActionOutcome outcome={outcome} onClose={() => setOutcome(null)} />}

      <Card>
        <CardHeader title="节点" icon={<ListTree size={13} />} dense
          subtitle={`来自 kctl server nodes --json（磁盘真相，含未启动的）· ${view.counts.nodes} 个 · `
            + `${view.counts.nodes_active} 运行中 · ${view.counts.nodes_never_started ?? 0} 未启用`
            + ` · 点节点名 = 把顶部体检的范围设为该节点${doctorFocus ? `（当前：${doctorFocus}）` : ''}`}
          right={<div className="flex flex-wrap items-center gap-1.5">
            {view.create ? <Hy2CreateNode view={view} onCreated={() => void load()} /> : null}
            <Help name="节点状态：运行中 / 已停止 / 未启用（为什么建完是停止的）"
              what="「运行中」= 单元 is-active=active；「已停止」= 单元停着但 enabled（机器重启后还会自己起来）；「未启用」= 这个单元从没启动过（disabled），开机也不会起来。**建节点故意不启动**：先让你看清端口/证书/ECH 配得对不对，再手点启动 —— 一建就炸的节点比建完停着更糟。"
              when="别把「未启用」当成坏了：它就是等你点「启动」。真正的坏是「已停止」还起不来（点启动看内核原文）。"
              risk="启动会立刻占用配置里的 UDP 端口；端口被占/证书没权限时内核会 FATAL 退出，界面上会原样显示那段原文。"
              source="kctl server nodes 的 state/enabled + kctl server node start 的 final_state（hysteria2-core/docs/FEATURES.zh.md §3.17 / §3.22）" />
            <Help name="首端口放行（为什么需要放行首端口）"
              what="Hysteria 走 UDP。开了端口跳跃时，宿主机防火墙**只需放行区间首端口**（内核在 nat/PREROUTING 就把其它端口 REDIRECT 到首端口，nat 先于 filter）。这里显示的是 `kctl server firewall` 对首端口的真实判定，「放行端口」按钮会真的替你写规则（走 kctl，改前先备份规则集）。"
              when="「—」表示没读到（不是没放行）；看到 ✗ 就点「放行端口」，再点「启动」，否则客户端表现为 QUIC 握手超时。跳跃区间只传**首端口**（传整段会被内核拒绝）。"
              risk="放行只改**本机**防火墙；主机之外的网络策略（例如服务器服务商控制台上的入站规则）PCC 看不到也改不到，需要你自己确认。"
              source="kctl server firewall 的 first_port_open / notes（hysteria2-core/docs/FEATURES.zh.md §3.21 / §3.2.1）" />
            <Help name="放行端口会动什么（ufw / nftables / iptables 的区别）"
              what="点「放行端口」时，PCC 只透传 `kctl server firewall allow --port P`：内核先探测**本机生效的后端**，再按后端写一条带 `pcc-auto-<端口>` 标记的规则 —— ufw → `ufw allow 端口/协议 comment ...`；nftables → 只写 PCC 自己的**独立表** `inet pcc_auto`（绝不改别人的表/链）；iptables → `-I INPUT` 插一条带 comment 的 ACCEPT。写完会用 `ufw status` / `nft list` / `iptables -S` **复查**，复查不到就是「未通过」，不会假装成功。「撤销放行」只删带这个标记的规则，你手加的规则一条都不动。"
              when="三个后端一句话区别：**ufw** = 给人类看的 iptables 前端，规则落在 iptables 上、重启仍在；**nftables** = 新一代规则引擎、表链各自独立（但 nft 的 accept 不是终态：别的表有 policy drop 时独立表打不开端口，真正生效的是 ufw/iptables 那侧）；**iptables** = 老牌引擎、`-I INPUT` 插一条 ACCEPT 但默认不持久化，重启后要重新放行。"
              risk="**这个按钮只动本机**：主机之外那一层（服务器服务商控制台的入站规则、上游交换机 ACL）PCC 看不到也改不到；如果本机已放行但还是连不上，再去看那一层。"
              source="kctl server firewall allow|deny 的契约与 notes（hysteria2-core/docs/FEATURES.zh.md §3.23）" />
            <button className="btn-ghost btn-sm" onClick={() => void load()}>
              <RefreshCw size={12} /> 刷新
            </button>
          </div>} />

        {view.nodes.length === 0 ? (
          <EmptyState compact icon={<ListTree size={18} />} title="还没有节点"
            hint={view.reason || '点右上角「新建节点」直接在这建一个（走 kctl，PCC 不自己写配置）。'} />
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>名称</th>
                  <th>监听<span className="ml-1 text-[10px] font-normal text-faint">端口 / 跳跃区间</span></th>
                  <th>状态<span className="ml-1 text-[10px] font-normal text-faint">运行中·已停止·未启用</span></th>
                  <th>单元</th>
                  <th>证书模式<span className="ml-1 text-[10px] font-normal text-faint">copy/link</span></th>
                  <th>首端口<span className="ml-1 text-[10px] font-normal text-faint">本机放行？</span>
                    <Help name="为什么本机只需放行首端口"
                      what="Hysteria 走 UDP。开了端口跳跃时，宿主防火墙**只需放行区间首端口**：内核在 nat/PREROUTING 里把其它端口 REDIRECT 到首端口，而 nat 先于 filter/INPUT，所以包进不了会被 filter 丢的那一层。这里显示的是 `kctl server firewall` 对首端口的真实判定。"
                      when="看到「未放行」就点「放行端口」，再点「启动」，否则客户端表现为 QUIC 握手超时。跳跃区间只传**首端口**（传整段会被内核拒绝）。"
                      risk="「放行端口」只改**本机**防火墙（改前备份规则集、只删 pcc-auto 标记的规则）。"
                      source="kctl server firewall 的 first_port_open / notes（hysteria2-core/docs/FEATURES.zh.md §3.21 / §3.2.1）" />
                  </th>
                  <th className="text-right">操作</th>
                </tr>
              </thead>
              <tbody>
                {view.nodes.map((n) => {
                  const st = nodeStateView(n)
                  const startBusy = busy === `start:${n.name}`
                  const stopBusy = busy === `stop:${n.name}`
                  const restartBusy = busy === `restart:${n.name}`
                  return (
                    <tr key={n.name}
                      className={doctorFocus === n.name ? 'bg-accent-soft/20' : undefined}>
                      <td className="font-medium">
                        {/* 点名字 = 把它设为「当前体检范围」（体检结论必须针对一个明确的节点） */}
                        <button type="button"
                          className={clsx('text-left hover:underline',
                            doctorFocus === n.name ? 'text-accent-ink' : 'text-ink')}
                          title={doctorFocus === n.name
                            ? '当前体检范围就是这个节点'
                            : `把「当前体检范围」设为 ${n.name}（顶部体检会针对它重查）`}
                          onClick={() => setDoctorFocus(n.name)}>
                          {n.name}
                        </button>
                        {n.name === 'default'
                          ? <span className="ml-1 text-[10px] text-faint">（默认节点）</span> : null}
                        {doctorFocus === n.name
                          ? <Badge tone="accent">体检对象</Badge> : null}
                        {/* 体检健康灯：与工作区顶部「体检」用**同一份 level**（内核 nodes[].level），
                            不再由前端另算一套"绿/黄/红"，避免两处口径不一致。 */}
                        <DoctorNodeLamp name={n.name} />
                      </td>
                      <td className="font-mono text-[11px]">
                        {n.listen || '—'}
                        {n.hop?.enabled
                          ? <div className="text-[10px] text-faint">跳跃 {n.hop.range}（{n.hop.range_length} 个端口）</div>
                          : null}
                      </td>
                      <td>
                        <span title={st.hint}>
                          <Badge tone={st.tone === 'ok' ? 'ok' : st.tone === 'warn' ? 'warn' : 'neutral'} dot>
                            {st.label}
                          </Badge>
                        </span>
                        <div className="mt-0.5 text-[10px] text-faint" title={st.hint}>
                          {n.state}{n.enabled && n.enabled !== 'unknown' ? ` · ${n.enabled}` : ''}
                        </div>
                      </td>
                      <td className="max-w-[200px] truncate font-mono text-[10.5px] text-faint" title={n.unit}>
                        {n.unit || '—'}
                      </td>
                      <td className="text-[11px]">
                        {n.cert_mode
                          ? <span className="tag" title={n.cert_source
                            ? `${n.cert_mode}：${n.cert_source}${n.cert_stale ? '（副本已落后于源证书）' : ''}`
                            : n.cert_mode}>{n.cert_mode}</span>
                          : <span className="text-faint">—</span>}
                        {n.cert_stale
                          ? <div className="mt-0.5 text-[10px] text-warn">副本落后于源</div> : null}
                      </td>
                      <td>
                        <div className="flex flex-wrap items-center gap-1">
                          {/* 只讲**本机**这一层：首端口放行了吗。
                              区间是否全部放行属于主机之外的网络策略（服务商控制台/上游 ACL），
                              既不是本机可用性问题、也不是 PCC 能改的 → 界面上不并列显示、不标黄
                              （2026-12 用户原话："这个可以不显示，不然看起来不简洁"）。 */}
                          {n.first_port_open === true
                            ? <Badge tone="ok" dot>{`首端口 ${nodeFirstPort(n) || ''} 已放行`}</Badge>
                            : n.first_port_open === false
                              ? <Badge tone="bad" dot>{`首端口 ${nodeFirstPort(n) || ''} 未放行`}</Badge>
                              : <span className="text-faint" title={fw?.reason || '防火墙状态没读到（PCC 不猜）'}>—</span>}
                          {/* 未放行 → 直接给「放行端口」（不再只是一句静态提示）；
                              已放行但有 pcc-auto 规则 → 给「撤销放行」。缺能力时置灰 + 原因。 */}
                          {n.first_port_open === false ? (
                            <button className="btn-outline btn-sm"
                              disabled={!fwOps.ok}
                              title={fwOps.ok
                                ? `放行 ${nodeFirstPort(n)}/udp（先看影响预览，改前内核会备份规则集）`
                                : fwOps.reason}
                              onClick={() => setFwTarget({ node: n, action: 'allow' })}>
                              <Lock size={11} /> 放行端口
                            </button>
                          ) : null}
                          {nodeAutoRules(n).length ? (
                            <button className="btn-ghost btn-sm"
                              disabled={!fwOps.ok}
                              title={fwOps.ok
                                ? `撤销 PCC 自己加的规则（只删 pcc-auto-*，不动你手加的）`
                                : fwOps.reason}
                              onClick={() => setFwTarget({ node: n, action: 'deny' })}>
                              撤销放行
                            </button>
                          ) : null}
                        </div>
                        {n.hop?.enabled
                          ? <div className="mt-0.5 text-[10px] text-faint">跳跃由内核对其它端口做 REDIRECT（本机只看首端口）</div>
                          : null}
                      </td>
                      <td>
                        <div className="flex flex-wrap items-center justify-end gap-1">
                          <button className="btn-ghost btn-sm"
                            title={'分享这个节点：生成 mihomo / sing-box / xray 配置片段 + 分享链接/订阅链接'
                              + '（内容由内核 kctl server node export 生成）'}
                            onClick={() => setShareNode(n.name)}>
                            <Share2 size={11} /> 分享
                          </button>
                          <button className="btn-ghost btn-sm" disabled={startBusy || n.active || opsDisabled('start')}
                            title={opsDisabled('start') ? opsReason('start')
                              : n.active ? '已经在运行' : '启动这个节点（kctl server node start）'}
                            onClick={() => void runAction(n.name, 'start')}>
                            {startBusy ? <Spinner className="h-3 w-3" /> : <Play size={11} />} 启动
                          </button>
                          <button className="btn-ghost btn-sm" disabled={stopBusy || !n.active || opsDisabled('stop')}
                            title={opsDisabled('stop') ? opsReason('stop')
                              : !n.active ? '本来就没在运行' : '停止会断掉该节点上所有在线连接'}
                            onClick={() => void runAction(n.name, 'stop')}>
                            {stopBusy ? <Spinner className="h-3 w-3" /> : <Square size={11} />} 停止
                          </button>
                          <button className="btn-ghost btn-sm" disabled={restartBusy || opsDisabled('restart')}
                            title={opsDisabled('restart') ? opsReason('restart') : '重启（会断流几秒）'}
                            onClick={() => void runAction(n.name, 'restart')}>
                            {restartBusy ? <Spinner className="h-3 w-3" /> : <RotateCw size={11} />} 重启
                          </button>
                          {/* default 是内核模板节点：后端一定 400。按钮**不存在**比"点了才失败"好
                              —— 置灰 + 写明原因即可（后端护栏保留）。 */}
                          <button className="btn-ghost btn-sm text-danger"
                            disabled={n.name === 'default' || opsDisabled('delete')}
                            title={n.name === 'default'
                              ? 'default 是内核的模板节点（/etc/hysteria/config.yaml），内核不允许通过 PCC 删除'
                              : opsDisabled('delete') ? opsReason('delete')
                                : '删除节点（会删掉配置/证书/ECH 密钥，先备份）'}
                            onClick={() => { setDelErr(''); setDelNode(n) }}>
                            <Trash2 size={11} /> 删除
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}

        <div className="border-t border-line px-3 py-2 text-[10.5px] leading-relaxed text-faint">
          {ops?.available
            ? <>启停走 <span className="font-mono">kctl server node start|stop|restart --name N</span>：
                成功判据是内核轮询 <span className="font-mono">is-active</span>（还要稳得住），
                <b className="text-ink">不是</b> systemctl 的返回码。</>
            : <><Lock size={10} className="mr-1 inline align-[-1px]" />{ops?.reason || '启停能力不可用'}（按钮已置灰）</>}
          {fw?.available
            ? <> · 防火墙后端：<span className="font-mono">{fw.backend || '—'}</span>
                {fw.active === false ? '（未启用）' : ''} · 已放行条目 {fw.ports_open_count}
                {fw.auto_rules_count ? <> · PCC 加的规则 {fw.auto_rules_count} 条（可撤销）</> : null}</>
            : <> · 防火墙状态：<span className="font-mono">没读到</span>（{fw?.reason || '—'}）</>}
          {fwAvail?.available
            ? <> · 放行走 <span className="font-mono">kctl server firewall allow|deny</span>
                （改前备份规则集、只删 pcc-auto 标记的规则）</>
            : <> · <Lock size={10} className="mx-1 inline align-[-1px]" />放行能力不可用：{fwOps.reason}</>}
        </div>
        {fw?.notes?.length ? (
          <div className="border-t border-line px-3 py-2 text-[10.5px] leading-relaxed text-muted">
            {fw.notes.slice(0, 3).map((x, i) => <div key={i}>· {x}</div>)}
          </div>
        ) : null}
      </Card>

      {/* 分享抽屉：四类客户端片段 + 分享链接 + 订阅链接（只透传 kctl 导出结果） */}
      <Hy2ShareDrawer node={shareNode} open={!!shareNode} onClose={() => setShareNode('')} />

      {/* 删除：影响预览 + 风险标注（复用同一套「先看再动」） */}
      <Modal open={!!delNode} onClose={() => { if (!delBusy) setDelNode(null) }}
        title={<span className="flex items-center gap-2"><Trash2 size={13} className="text-danger" />
          删除节点 {delNode?.name}</span>}
        footer={<div className="flex w-full items-center justify-end gap-2">
          <button className="btn-outline btn-sm" disabled={delBusy} onClick={() => setDelNode(null)}>取消</button>
          <button className="btn-danger btn-sm" disabled={delBusy} onClick={() => void doDelete()}>
            {delBusy ? <Spinner className="h-3 w-3" /> : <Trash2 size={12} />} 确认删除
          </button>
        </div>}>
        <div className="space-y-2 text-[12px] leading-relaxed">
          <div className="flex items-center gap-2">
            <RiskBadge risk="critical" />
            <span className="text-[11.5px] text-muted">删除会删配置（不可逆；内核会先备份）</span>
          </div>
          <div className="rounded-lg border border-danger/25 bg-danger-soft px-2.5 py-2">
            <div className="mb-1 text-[11px] font-semibold text-danger">会删除</div>
            <ul className="space-y-0.5 text-[11.5px] text-muted">
              <li>· 节点配置 <span className="font-mono">{delNode?.file || `/etc/hysteria/${delNode?.name}.yaml`}</span></li>
              <li>· 该节点引用的证书/私钥副本与 ECH 密钥（若在本机 /etc/hysteria 下）</li>
              <li>· systemd 单元 <span className="font-mono">{delNode?.unit || '—'}</span> 会先停再 disable</li>
              <li>· 导出目录 <span className="font-mono">/root/catmi/hy2/nodes/{delNode?.name}</span></li>
            </ul>
          </div>
          <div className="rounded-lg border border-line bg-elevated px-2.5 py-2">
            <div className="mb-1 text-[11px] font-semibold text-ok">会保留</div>
            <ul className="space-y-0.5 text-[11.5px] text-muted">
              <li>· 其它节点的配置与服务不受影响</li>
              <li>· 删除前自动打包到 <span className="font-mono">/tmp/hy2-node-del-bak/</span>（实测路径会随结果返回）</li>
              <li>· 中继映射（relay.conf）不随节点删除，它属于客户端方向</li>
            </ul>
          </div>
          {delErr && (
            <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] text-danger">
              <div className="mb-1 flex items-center gap-1.5 font-medium"><XCircle size={12} /> 内核拒绝了这次删除</div>
              <div className="break-words">{delErr}</div>
            </div>
          )}
        </div>
      </Modal>

      {/* 放行 / 撤销：影响预览 + 三态（与删除同一个"先看再动"） */}
      {fwTarget ? (
        <Hy2FirewallDialog view={view} node={fwTarget.node} action={fwTarget.action}
          onClose={() => setFwTarget(null)}
          onDone={() => void load()} />
      ) : null}
    </div>
  )
}

/* ------------------------------------------------------------------ 中继与分流 */
/** 「中继与分流」：**只**讲中继（客户端 tcpForwarding/udpForwarding）与分流。
 *
 *  用户原话："中继这个功能我不知道怎么用，需要三台服务器吗？希望能在 Web 界面上直观使用。"
 *  以前这里是纯只读表格 + 一句"增删请进内核菜单"；现在换成**三步向导**
 *  （`Hy2RelayWizard`：1 中继服务端 → 2 映射表 → 3 应用），写动作全部只透传 kctl：
 *    * `GET/POST/DELETE /api/client/hysteria2/relay/mapping`
 *    * `POST /api/client/hysteria2/relay/apply`、`POST /api/client/hysteria2/relay/probe`
 *
 *  节点表已经搬到「节点」Tab（同一批磁盘节点，以前重复渲染两张表，用户直接问
 *  "这两个到底有什么区别"）。这里保留的是**客户端方向**的中继产物，与节点表无关。
 */
export function Hy2NodesRelayTab() {
  const [view, setView] = useState<Hy2Overview | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const v = await api.get<Hy2Overview>('/api/client/hysteria2/overview')
      setView(v)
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
      <Spinner /> 正在通过 kctl 只读读取中继 / 分流…
    </div>
  }
  if (err && !view) {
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
          <EmptyState icon={<AlertTriangle size={18} />} title="这台机器上没法读取 HY2 的结构"
            hint={view.reason || 'kctl 不可用。'}
            action={<button className="btn-outline btn-sm" onClick={() => void load()}>
              <RefreshCw size={12} /> 再试一次</button>} />
          <div className="border-t border-line px-4 py-3 text-[11px] leading-relaxed text-muted">
            为什么不去直接读配置：HY2 的中继产物分散在 <span className="font-mono">relay.conf</span>、
            <span className="font-mono"> client-relay.yaml</span> 和 systemd 单元里，
            PCC 自己去解析等于制造第二套真相。所以这里只认内核自己的
            <span className="kbd mx-1">kctl.sh</span> 命令
            <span className="font-mono"> server relay list</span> /
            <span className="font-mono"> server relay mapping list</span>。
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

      {/* 体检徽标：与工作区顶部面板同一份 level/摘要（点「去体检」跳到顶部展开） */}
      <Hy2DoctorChip />

      {/* 三步向导（拓扑图 + 1 服务端 → 2 映射表 → 3 应用） */}
      <Hy2RelayWizard view={view} onChanged={() => { void load(); reloadDoctorAfterWrite() }} />

      {/* 一行只读摘要：映射条数 + 单元状态（数据来自 kctl server relay list --json） */}
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-surface px-3 py-2 text-[11.5px]">
        <span className="text-muted">中继</span>
        {relay?.ready ? <Badge tone="ok" dot>就绪</Badge> : <Badge tone="warn" dot>未就绪</Badge>}
        <span className="text-faint">·</span>
        <span className="text-muted">映射 <b className="text-ink">{relay?.mappings.length ?? 0}</b> 条</span>
        {relay?.server.addr && (
          <span className="font-mono text-[10.5px] text-faint">{relay.server.addr}</span>
        )}
        {relay?.server.auth_set ? <Badge tone="neutral">认证已设置</Badge>
          : <Badge tone="warn">认证未设置</Badge>}
        {relay?.files.unit.active && (
          <Badge tone={relay.files.unit.active === 'active' ? 'ok' : 'warn'}>
            单元 {relay.files.unit.active}
          </Badge>
        )}
      </div>

      {/* 节点表已搬到「节点」Tab，这里只留一句指路，避免两张表各说各话 */}
      <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11px] leading-relaxed text-muted">
        <Info size={11} className="mr-1 inline align-[-1px] text-accent" />
        节点（含未启动的）与启停都在
        <b className="text-ink">「节点」Tab</b>
        ：那里是磁盘上的真实节点，每行能启动/停止/重启/删除。
        出站与 ACL 分流在
        <b className="text-ink">「出站与分流」Tab</b>
        {view.egress?.counts && (
          <span className="ml-1 text-faint">
            （当前 {view.egress.counts.outbounds} 个出站 · {view.egress.counts.rules} 条规则）
          </span>
        )}。
      </div>

      {view.notes.length > 0 && (
        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11px] leading-relaxed text-muted">
          {view.notes.map((n, i) => <div key={i}>· {n}</div>)}
        </div>
      )}
    </div>
  )
}

/** 出站（socks5 / http）与 ACL 分流：**看得见，也点得动**。
 *
 *  用户的原话有三层：
 *    1. "出口那一块，我们没有添加出口的东西。这个内核支持什么协议出口？"
 *    2. "我 gpt.com 想从指定节点出口出来，有没有方法？最好能直观看见。"
 *    3. "我不知道怎么去添加外部的节点…就是我给手动添加 SOCKS 和 HTTP 的节点。"
 *
 *  内核侧补齐了 `kctl server shunt outbound add / rule add / rule delete / apply`
 *  之后（真机实测），这一页从"只读"变成"能操作"，但三条边界没变：
 *    * **PCC 不写 yaml**：写、备份、静态校验、内核预检、重启、回滚全在内核那一份实现里
 *      （`kctl.sh` → `hy2-panel-b.sh shunt_*_core`，和原生菜单同一份代码）；
 *    * **写与应用分开**：写完只提示"已写入，尚未生效"，要生效必须**再点一次「应用」**
 *      （用户要能先看再应用）；
 *    * **口令不回显**：界面上只显示"有密码"，回显的 argv 里 `--pass` 是 `***`。
 *
 *  这一页做五件事：
 *    * 把出站清单摊开（名称 / 类型 / 地址 / 有没有账号密码 / 谁是默认出口）；
 *    * 把 ACL 规则渲染成「条件 → 出口」的表格，并让每行都能**删**；
 *    * 「加出站」「加规则」两个表单（tag 实时校验、匹配器带说明与例子）；
 *    * 每次写完给一条"已写入，尚未生效"的横幅 + 「应用」按钮；
 *    * 应用结果按内核的**三态**显示：成功 / 已回滚（带 kernel_error 原文）/
 *      回滚失败（带备份路径与手工命令）。
 */

/* ------------------------------------------------------------------ 分流表单的字段说明 */
/** 每一格的「说明」：口径同 `HY2_FEATURES`（转写自 `FEATURES.zh.md`），但按"这一格怎么填、
 *  填错会怎样"重写，并标出章节号。§3.16 = 分流（acl + outbounds），§3.17 = 多节点。 */
const SHUNT_HELP: Record<string, FieldHelp> = {
  tag: {
    name: '出站名（tag）',
    section: '§3.16',
    what: '出站名就是 outbounds 里的 name，也是 ACL 规则「出口(条件)」里的那个出口。'
      + '一个节点里名字必须唯一（内核按**忽略大小写**查重）。',
    when: '只允许 ASCII 字母 / 数字 / 下划线，1-32 位；不能叫 direct / reject / default'
      + '（这三个是内核内建出口）。',
    risk: '真机事故：hysteria 的 ACL 解析器只认 Go 的 \\w，名字里带连字符 - 会被内核拒成 '
      + 'invalid syntax，**节点直接起不来**。所以这一格是硬校验，不是友好提示。',
  },
  type: {
    name: '出站协议（type）',
    section: '§3.16',
    what: '这个内核的出站只有 socks5 与 http 两种（加上内置的 direct 直连）——'
      + '没有 VMess / VLESS / Trojan / Shadowsocks / Hysteria2 出站。',
    when: '要 UDP 就别选 http（官方明确 http 出站不支持 UDP）。'
      + '想"链下一跳 HY2"只能在下游机器开一个 socks5 再指过去。',
    risk: '选错类型不会报错，但该类型的流量会走不通（尤其 http 丢 UDP），'
      + '表现为"某些网站打得开、某些一直转圈"。',
  },
  addr: {
    name: '代理地址与端口',
    section: '§3.16',
    what: '填 socks5/http 代理的主机名或 IP，端口单独填。内核按 addr/port/user/pass '
      + '自己拼 URL，所以这里**不要**写 http:// 前缀。',
    when: '典型就是本机另跑的 hysteria 客户端：panel 预设是 127.0.0.1:33934；'
      + '别人的代理就填他的 IP 与端口。',
    risk: '地址写错不会在写入时报错，要等 apply 重启后由内核/连通性才暴露；'
      + '端口写错表现为"规则命中但连不上"。',
  },
  creds: {
    name: '出站账号密码（可选）',
    section: '§3.16',
    what: 'socks5 把用户名/密码写成 username/password 字段；http 写成 URL 里的 '
      + 'user:pass@host:port。两个都留空 = 无认证代理。',
    when: '代理要求认证时才填。注意口令会**明文**写进 /etc/hysteria/<节点>.yaml'
      + '（内核就是这么存的），面板与 PCC 只回"有没有密码"，不显示明文。',
    risk: '口令写错等于认证失败，分流规则照样命中但连接会被代理拒；'
      + '改口令必须重新写一遍出站（没有"改"接口，只有删了重加）。',
  },
  match: {
    name: '匹配方式（match）',
    section: '§3.16',
    what: 'kctl 的写命令只开放四种：domain（域名后缀）、keyword（包含这段字）、'
      + 'ip（IP/网段）、regexp（Go 正则）。内核还支持 suffix/geoip/geosite/all，'
      + '但那几种只在内核原生菜单里能填。',
    when: '「gpt.com 走指定出口」用 domain；「所有 openai 相关」用 keyword；'
      + '按目标 IP 分流用 ip。regexp 最灵活也最容易写错。',
    risk: '写错的正则或域名不会在写入时被拦（内核 load 时才炸）；geoip/geosite '
      + '首次使用还要联网下载 .dat，纯内网机器会失败。',
  },
  value: {
    name: '匹配值（value）',
    section: '§3.16',
    what: '这条规则要匹配什么。domain 填域名（gpt.com，子域也算），'
      + 'keyword 填一段字（openai），ip 填 1.2.3.4 或 10.0.0.0/8，regexp 填 Go 正则。',
    when: '别写空值；别在正则里堆复杂逻辑（比如带捕获组的整串匹配）——'
      + '内核报错只会说 invalid syntax，很难查。',
    risk: '值的语义按匹配方式变：同一个 gpt.com 在 domain 下是后缀、在 keyword 下是'
      + '"包含"，选错方式会命中多余或漏掉的流量。',
  },
  outbound: {
    name: '出口（outbound）',
    section: '§3.16',
    what: '命中的流量从哪个出口出去：可以是出站清单里的某个名字，也可以是内建的 '
      + 'direct（直连）/ reject（拒绝）。',
    when: '出口必须是出站清单里**已经存在**的名字，否则内核会回 NOT_FOUND（404）——'
      + '所以要先「加出站」再「加规则」。',
    risk: '规则**自上而下命中第一条**，一条都不命中时走 outbounds 的**第一项**（默认出口，'
      + '不是"默认直连"）。想把剩下的流量直连，最后要补一条 direct(all) 类似的兜底。',
  },
  apply: {
    name: '应用（让改动生效）',
    section: '§3.17',
    what: '写命令只改 yaml、**不重启**；apply 才会：静态校验 → 内核预检（候选副本真解析）→ '
      + '重启 hysteria-server@<节点> → 轮询 is-active 看到 active 才算成功。',
    when: '可以攒几处改动再一起应用（少断几次）。但改之前请确认规则顺序对：'
      + '顺序错了会立刻改变线上出口。',
    risk: '这一步会**断流几秒**。回滚是自动的：重启后没起来会用写前备份盖回去并再次确认 '
      + 'active；仍失败时页面会给备份路径与手工命令。',
  },
  del: {
    name: '删除规则',
    section: '§3.16',
    what: '按规则编号（表格第一列）删除一条 ACL 规则。删掉最后一条时内核会把 acl 段整体移除，'
      + '节点回到纯 direct。',
    when: '先把规则表看仔细再删：编号是**当前 yaml 里的顺序**，删一条之后后面的编号会前移。',
    risk: '删除同样只改 yaml、不重启——必须再点「应用」才生效；误删可以用 '
      + '/tmp/hy2-shunt-bak 里的写前备份手工恢复。',
  },
}

function ShuntHelp({ field }: { field: string }) {
  const h = SHUNT_HELP[field]
  if (!h) return null
  return <Help name={h.name} what={h.what} when={h.when} risk={h.risk}
    source={`FEATURES.zh.md ${h.section}`} />
}

/* ------------------------------------------------------------------ 表单初值 */
function emptyOutbound(): OutboundForm {
  // 默认值照抄面板 shunt_add_outbound 的预设（socks01 / 127.0.0.1 / 33934），
  // 用户反馈"终端里直接回车就有默认值，Web 里也要有"。名字留空，逼用户自己想一个。
  return { tag: '', type: 'socks5', addr: '127.0.0.1', port: '33934', user: '', pass: '' }
}

function pickRuleOutbound(names: string[]): string {
  // 默认选第一个"代理出站"（不是内建 direct/reject）：用户来加规则就是想走代理
  const proxy = names.find((n) => n !== 'direct' && n !== 'reject')
  return proxy ?? 'direct'
}

function emptyRule(names: string[]): RuleForm {
  return { match: 'domain', value: '', outbound: pickRuleOutbound(names) }
}

/* ------------------------------------------------------------------ 应用结果（三态） */
/** 应用结果：`state` 是内核 `shunt_apply_core` 的五态之一（OK / ROLLED_BACK /
 *  ROLLBACK_FAILED / VALIDATION_FAILED / PREFLIGHT_FAILED / RESTART_FAILED）。 */
interface ApplyOutcome {
  ok: boolean
  state: string
  state_label: string
  message: string
  unit?: string
  file?: string
  preflight?: string
  preflight_detail?: string
  restarted?: boolean
  rolled_back?: boolean
  rollback_backup?: string
  failed_config_backup?: string
  kernel_error?: string
  manual_command?: string
  errors?: string[]
  log_tail?: string[]
}

const APPLY_TONE: Record<string, 'ok' | 'warn' | 'bad'> = {
  OK: 'ok',
  ROLLED_BACK: 'warn',
  ROLLBACK_FAILED: 'bad',
  RESTART_FAILED: 'bad',
  VALIDATION_FAILED: 'bad',
  PREFLIGHT_FAILED: 'bad',
}

function ApplyOutcomeCard({ outcome }: { outcome: ApplyOutcome }) {
  const tone = outcome.ok ? 'ok' : (APPLY_TONE[outcome.state] ?? 'bad')
  const wrap = tone === 'ok'
    ? 'border-ok/30 bg-ok-soft text-ok'
    : tone === 'warn' ? 'border-warn/25 bg-warn-soft text-warn'
      : 'border-danger/30 bg-danger-soft text-danger'
  const Icon = tone === 'ok' ? CheckCircle2 : tone === 'warn' ? AlertTriangle : XCircle
  return (
    <div className={clsx('rounded-lg border px-2.5 py-2 text-[11.5px] leading-relaxed', wrap)}>
      <div className="mb-1 flex flex-wrap items-center gap-1.5 font-medium">
        <Icon size={12} />
        <span>{outcome.ok ? '应用成功：已生效' : `应用未成功：${outcome.state_label || outcome.state}`}</span>
        {outcome.unit && <span className="font-mono text-[10.5px] opacity-80">{outcome.unit}</span>}
        {outcome.preflight && (
          <span className="rounded border border-current/30 px-1 text-[10px] opacity-80">
            预检 {outcome.preflight}
          </span>
        )}
      </div>
      <div className="break-words">{outcome.message || '（内核没有给出 message）'}</div>
      {outcome.kernel_error && (
        <div className="mt-1">
          <div className="text-[10.5px] font-medium opacity-90">内核原文（不改写，方便你搜/贴出去问）：</div>
          <pre className="mt-0.5 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded border border-current/25 bg-surface/60 p-1.5 font-mono text-[10.5px]">
            {outcome.kernel_error}
          </pre>
        </div>
      )}
      {(outcome.rollback_backup || outcome.manual_command) && (
        <div className="mt-1 space-y-0.5 text-[10.5px] opacity-90">
          {outcome.rollback_backup && (
            <div>回滚备份：<span className="break-all font-mono">{outcome.rollback_backup}</span></div>
          )}
          {outcome.manual_command && (
            <div>
              手工恢复：
              <code className="break-all font-mono">{outcome.manual_command}</code>
            </div>
          )}
          {outcome.failed_config_backup && (
            <div>坏配置另存：<span className="break-all font-mono">{outcome.failed_config_backup}</span></div>
          )}
        </div>
      )}
      {(outcome.errors?.length ?? 0) > 0 && (
        <ul className="mt-1 space-y-0.5 text-[10.5px] opacity-90">
          {outcome.errors!.slice(0, 6).map((e, i) => <li key={i}>· {e}</li>)}
        </ul>
      )}
      {(outcome.log_tail?.length ?? 0) > 0 && (
        <details className="mt-1">
          <summary className="cursor-pointer text-[10.5px] opacity-80">看内核日志尾部（{outcome.log_tail!.length} 行）</summary>
          <pre className="mt-0.5 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded border border-current/25 bg-surface/60 p-1.5 font-mono text-[10px]">
            {outcome.log_tail!.join('\n')}
          </pre>
        </details>
      )}
      {!outcome.ok && outcome.state === 'ROLLED_BACK' && (
        <div className="mt-1 text-[10.5px] opacity-90">
          已自动回滚到写前备份并确认 active：线上跑的还是旧配置，节点没挂。
          想再试就改一改被内核拒绝的那条（上面的内核原文），或者去内核原生菜单里核对。
        </div>
      )}
    </div>
  )
}

/* ------------------------------------------------------------------ 加出站 */
function AddOutboundModal({ open, node, onClose, onDone }: {
  open: boolean; node: string; onClose: () => void
  onDone: (text: string) => void
}) {
  const [form, setForm] = useState<OutboundForm>(emptyOutbound)
  const [errs, setErrs] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<{ code: string; message: string; errors: string[] } | null>(null)

  useEffect(() => {
    if (open) { setForm(emptyOutbound()); setErrs([]); setFailure(null) }
  }, [open])

  function set<K extends keyof OutboundForm>(k: K, v: OutboundForm[K]) {
    setForm((f) => ({ ...f, [k]: v }))
    setErrs([])
    setFailure(null)
  }

  const tagCheck = checkTag(form.tag, { what: '出站名' })
  const tagErr = form.tag.trim() && !tagCheck.ok ? tagCheck.reason : ''
  const warnings = outboundWarnings(form)

  async function submit() {
    const found = checkOutboundForm(form)
    if (found.length) { setErrs(found); return }
    setBusy(true); setFailure(null)
    try {
      const r = await api.post<{ tag: string; type: string; addr: string; port: number; file: string }>(
        '/api/client/hysteria2/shunt/outbound', {
          node,
          tag: form.tag.trim(),
          type: form.type,
          addr: form.addr.trim(),
          port: Number(form.port.trim()),
          user: form.user.trim(),
          pass: form.pass,
        })
      onDone(`已写入出站「${r.tag}」（${r.type} ${r.addr}:${r.port}），尚未生效`)
      onClose()
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      const detail = (ae?.detail ?? {}) as { errors?: string[] }
      setFailure({
        code: ae?.code ?? 'error',
        message: ae?.message ?? (e instanceof Error ? e.message : String(e)),
        errors: detail.errors ?? [],
      })
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} width="lg"
      title={<span className="flex items-center gap-2"><Plus size={13} className="text-accent" />
        加一个出站（socks5 / http）· 节点 {node || '—'}</span>}
      footer={<div className="flex w-full items-center justify-between gap-2">
        <div className="text-[10.5px] text-faint">
          写入走 <span className="font-mono">kctl server shunt outbound add</span>，写完**不重启**
        </div>
        <div className="flex gap-2">
          <button className="btn-outline btn-sm" onClick={onClose}>取消</button>
          <button className="btn-primary btn-sm" onClick={() => void submit()} disabled={busy || !!tagErr}>
            {busy ? <Spinner className="h-3 w-3" /> : <Plus size={12} />} 写入（尚未生效）
          </button>
        </div>
      </div>}>
      <div className="space-y-3">
        <div className="rounded-lg border border-line bg-elevated px-2.5 py-1.5 text-[11px] leading-relaxed text-muted">
          <Info size={11} className="mr-1 inline align-[-1px] text-accent" />
          这一步只是把出站**写进**这个节点的 yaml（内核会先备份到
          <span className="font-mono"> /tmp/hy2-shunt-bak</span>）；
          要让线上生效，写完还要点一次<b className="text-ink">「应用」</b>。
        </div>

        <Field label="出站名（tag）" required
          hint={`只允许 ${'字母 A-Z a-z、数字 0-9、下划线 _'}，1-32 位；不能叫 direct/reject/default`}>
          <div className="flex items-center gap-1.5">
            <input className={clsx('input h-8 flex-1 font-mono text-[12px]',
              tagErr && 'border-danger')} value={form.tag}
              placeholder="例如 socks01 / pcc_s5_01"
              onChange={(e) => set('tag', e.target.value)} />
            <ShuntHelp field="tag" />
          </div>
          {tagErr ? (
            <div className="mt-1 rounded border border-danger/30 bg-danger-soft px-2 py-1 text-[10.5px] leading-relaxed text-danger">
              {tagErr}
            </div>
          ) : form.tag.trim() ? (
            <div className="mt-1 text-[10.5px] text-ok">✓ 这个名字内核能用（只含字母数字下划线）</div>
          ) : null}
        </Field>

        <Field label="出站协议" required hint="这个内核只有 socks5 和 http 两种代理出站">
          <div className="flex flex-wrap items-center gap-1.5">
            {(['socks5', 'http'] as const).map((t) => (
              <button key={t} type="button"
                className={clsx('btn-sm rounded-md border px-2.5 py-1 text-[11.5px]',
                  form.type === t ? 'border-accent bg-accent-soft text-accent-ink'
                    : 'border-line bg-elevated text-muted')}
                onClick={() => set('type', t)}>
                {t}
                <span className="ml-1 text-[10px] opacity-70">
                  {t === 'socks5' ? '（TCP+UDP）' : '（不支持 UDP）'}
                </span>
              </button>
            ))}
            <ShuntHelp field="type" />
          </div>
        </Field>

        <div className="grid gap-2 sm:grid-cols-3">
          <Field label="代理地址（addr）" required hint="主机名或 IP，不要带 http:// 前缀">
            <div className="flex items-center gap-1.5">
              <input className="input h-8 flex-1 font-mono text-[12px]" value={form.addr}
                placeholder="127.0.0.1"
                onChange={(e) => set('addr', e.target.value)} />
              <ShuntHelp field="addr" />
            </div>
          </Field>
          <Field label="端口" required hint="1-65535">
            <input className="input h-8 w-24 font-mono text-[12px]" value={form.port}
              inputMode="numeric" placeholder="33934"
              onChange={(e) => set('port', e.target.value)} />
          </Field>
          <Field label="类型说明" hint="">
            <div className="text-[10.5px] leading-relaxed text-faint">
              {form.type === 'socks5'
                ? 'socks5：账号密码写进 username/password 字段'
                : 'http：账号密码写进 URL 的 user:pass@ 里'}
            </div>
          </Field>
        </div>

        <div className="grid gap-2 sm:grid-cols-2">
          <Field label="用户名（可选）" hint="代理要求认证时才填">
            <div className="flex items-center gap-1.5">
              <input className="input h-8 flex-1 font-mono text-[12px]" value={form.user}
                autoComplete="off" placeholder="留空 = 无认证"
                onChange={(e) => set('user', e.target.value)} />
              <ShuntHelp field="creds" />
            </div>
          </Field>
          <Field label="密码（可选）" hint={'明文写进该节点的 yaml；页面只回显「有没有密码」'}>
            <input className="input h-8 w-full font-mono text-[12px]" value={form.pass}
              type="password" autoComplete="new-password" placeholder="留空 = 无认证"
              onChange={(e) => set('pass', e.target.value)} />
          </Field>
        </div>

        {warnings.length > 0 && (
          <div className="rounded-lg border border-line bg-elevated/60 px-2.5 py-1.5 text-[10.5px] leading-relaxed text-muted">
            <div className="mb-0.5 flex items-center gap-1 font-medium text-[11px]">
              <Info size={10} className="text-accent" /> 提交前看一眼
            </div>
            {warnings.map((w, i) => <div key={i}>· {w}</div>)}
          </div>
        )}

        {errs.length > 0 && (
          <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-danger">
            <div className="mb-1 flex items-center gap-1.5 font-medium">
              <AlertTriangle size={12} /> 有 {errs.length} 项要改（还没发请求）
            </div>
            <ul className="space-y-0.5">{errs.map((e, i) => <li key={i}>· {e}</li>)}</ul>
          </div>
        )}
        {failure && (
          <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-danger">
            <div className="mb-1 flex items-center gap-1.5 font-medium">
              <XCircle size={12} /> 内核拒绝了这次写入（{failure.code}）
            </div>
            <div className="break-words">{failure.message}</div>
            {failure.errors.length > 0 && (
              <ul className="mt-1 space-y-0.5">
                {failure.errors.map((e, i) => <li key={i}>· {e}</li>)}
              </ul>
            )}
            <div className="mt-1 text-[10.5px] opacity-80">
              上面是内核自己的原话（PCC 不改写）；对应的就是面板「2 添加 socks5 出站」那条校验。
            </div>
          </div>
        )}
      </div>
    </Modal>
  )
}

/* ------------------------------------------------------------------ 加规则 */
function AddRuleModal({ open, node, nodes, egress, onClose, onDone }: {
  open: boolean; node: string; nodes: string[]; egress: Hy2Egress
  onClose: () => void; onDone: (text: string, nodeName: string) => void
}) {
  const names = egress.outbounds.map((o) => o.name).filter(Boolean)
  const [form, setForm] = useState<RuleForm>(() => emptyRule(names))
  const [target, setTarget] = useState(node)
  const [errs, setErrs] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<{ code: string; message: string } | null>(null)

  useEffect(() => {
    if (!open) return
    setForm(emptyRule(names))
    setTarget(node)
    setErrs([])
    setFailure(null)
  }, [open])                       // eslint-disable-line react-hooks/exhaustive-deps

  function set<K extends keyof RuleForm>(k: K, v: RuleForm[K]) {
    setForm((f) => ({ ...f, [k]: v }))
    setErrs([])
    setFailure(null)
  }

  const help = matchHelp(form.match)
  const options = outboundOptions(names)
  const preview = buildRuleText(form)
  const obMissing = form.outbound !== 'direct' && form.outbound !== 'reject'
    && !names.includes(form.outbound)

  async function submit() {
    const found = checkRuleForm(form)
    if (found.length) { setErrs(found); return }
    setBusy(true); setFailure(null)
    try {
      const r = await api.post<{ rule: string; index: number; added: boolean }>(
        '/api/client/hysteria2/shunt/rule', {
          node: target, match: form.match, value: form.value.trim(), outbound: form.outbound,
        })
      onDone(r.added
        ? `已写入规则「${r.rule || preview}」，尚未生效`
        : `这条规则本来就在（内核按幂等处理，没有重复写入）：${r.rule || preview}`, target)
      onClose()
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      setFailure({
        code: ae?.code ?? 'error',
        message: ae?.message ?? (e instanceof Error ? e.message : String(e)),
      })
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} width="lg"
      title={<span className="flex items-center gap-2"><Route size={13} className="text-accent" />
        加一条分流规则（条件 → 出口）</span>}
      footer={<div className="flex w-full items-center justify-between gap-2">
        <div className="truncate text-[10.5px] text-faint">
          内核会写成一整行：<span className="font-mono">{preview || '<出口>(<匹配器>:<值>)'}</span>
        </div>
        <div className="flex gap-2">
          <button className="btn-outline btn-sm" onClick={onClose}>取消</button>
          <button className="btn-primary btn-sm" onClick={() => void submit()}
            disabled={busy || obMissing}>
            {busy ? <Spinner className="h-3 w-3" /> : <Plus size={12} />} 写入（尚未生效）
          </button>
        </div>
      </div>}>
      <div className="space-y-3">
        <div className="rounded-lg border border-line bg-elevated px-2.5 py-1.5 text-[11px] leading-relaxed text-muted">
          <Info size={11} className="mr-1 inline align-[-1px] text-accent" />
          规则是「出口(条件)」，**自上而下命中第一条**；一条都不命中时走 outbounds 的
          <b className="text-ink">第一项</b>（默认出口，不是"默认直连"）。
        </div>

        <div className="grid gap-2 sm:grid-cols-2">
          <Field label="写到哪个节点" required hint="分流是每节点独立的">
            <select className="input h-8 w-full text-[11.5px]" value={target}
              onChange={(e) => { setTarget(e.target.value); setErrs([]) }}>
              {(nodes.length ? nodes : [node]).filter(Boolean).map((n) => (
                <option key={n} value={n}>{n}</option>
              ))}
            </select>
          </Field>
          <Field label="匹配方式（match）" required hint={help.what}>
            <div className="flex items-center gap-1.5">
              <select className="input h-8 flex-1 text-[11.5px]" value={form.match}
                onChange={(e) => set('match', e.target.value)}>
                {RULE_MATCH_HELP.map((m) => (
                  <option key={m.value} value={m.value}>{m.label}</option>
                ))}
              </select>
              <ShuntHelp field="match" />
            </div>
          </Field>
        </div>

        <Field label="匹配值（value）" required
          hint={`例子：${help.example || '—'}`}>
          <div className="flex items-center gap-1.5">
            <input className="input h-8 flex-1 font-mono text-[12px]" value={form.value}
              placeholder={help.example || 'gpt.com'}
              onChange={(e) => set('value', e.target.value)} />
            <ShuntHelp field="value" />
          </div>
        </Field>

        <Field label="出口（outbound）" required
          hint="只能是出站清单里已有的名字，或内建的 direct / reject">
          <div className="flex items-center gap-1.5">
            <select className="input h-8 flex-1 font-mono text-[11.5px]" value={form.outbound}
              onChange={(e) => set('outbound', e.target.value)}>
              {options.map((n) => (
                <option key={n} value={n}>
                  {n}{n === 'direct' ? '（内建：直连）' : n === 'reject' ? '（内建：拒绝）' : ''}
                </option>
              ))}
            </select>
            <ShuntHelp field="outbound" />
          </div>
          {names.length === 0 && (
            <div className="mt-1 rounded border border-warn/25 bg-warn-soft px-2 py-1 text-[10.5px] leading-relaxed text-warn">
              这个节点还没有任何出站：现在只能选内建的 direct / reject。
              想让某个域名走代理，先点「加出站」。
            </div>
          )}
          {obMissing && (
            <div className="mt-1 rounded border border-danger/30 bg-danger-soft px-2 py-1 text-[10.5px] leading-relaxed text-danger">
              出站清单里没有「{form.outbound}」这个名字 → 内核会回 404（NOT_FOUND）。
              请先从下拉里选一个，或先去「加出站」。
            </div>
          )}
        </Field>

        {preview && (
          <div className="rounded-lg border border-line px-2.5 py-1.5">
            <div className="text-[10.5px] text-faint">将写入（内核的 legacy inline 语法）</div>
            <div className="break-all font-mono text-[11.5px]">{preview}</div>
          </div>
        )}

        {errs.length > 0 && (
          <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-danger">
            <div className="mb-1 flex items-center gap-1.5 font-medium">
              <AlertTriangle size={12} /> 有 {errs.length} 项要改（还没发请求）
            </div>
            <ul className="space-y-0.5">{errs.map((e, i) => <li key={i}>· {e}</li>)}</ul>
          </div>
        )}
        {failure && (
          <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-danger">
            <div className="mb-1 flex items-center gap-1.5 font-medium">
              <XCircle size={12} /> 内核拒绝了这条规则（{failure.code}）
            </div>
            <div className="break-words">{failure.message}</div>
          </div>
        )}
      </div>
    </Modal>
  )
}

/* ------------------------------------------------------------------ 删规则 */
function DeleteRuleModal({ rule, node, busy, canApply, onClose, onConfirm }: {
  rule: Hy2EgressRule | null; node: string; busy: boolean; canApply: boolean
  onClose: () => void; onConfirm: (applyAfter: boolean) => void
}) {
  return (
    <Modal open={!!rule} onClose={onClose} width="md"
      title={<span className="flex items-center gap-2"><XCircle size={13} className="text-danger" />
        删除规则 #{rule?.index ?? '—'}</span>}
      footer={<div className="flex flex-wrap justify-end gap-2">
        <button className="btn-outline btn-sm" onClick={onClose}>取消</button>
        <button className="btn-outline btn-sm text-danger" onClick={() => onConfirm(false)} disabled={busy}>
          {busy ? <Spinner className="h-3 w-3" /> : <XCircle size={12} />} 删除（尚未生效）
        </button>
        <button className="btn-danger btn-sm" onClick={() => onConfirm(true)} disabled={busy || !canApply}
          title={canApply ? '删除后立刻应用（会重启该节点，断几秒）' : '这台机器上暂时不能应用'}>
          <RefreshCw size={12} /> 删除并立即应用
        </button>
      </div>}>
      <div className="space-y-2 text-[11.5px] leading-relaxed">
        <div className="rounded-lg border border-line px-2.5 py-1.5">
          <div className="text-[10.5px] text-faint">节点 / 规则</div>
          <div className="font-mono text-[11.5px]">{node}</div>
          <div className="break-all font-mono text-[11.5px]">{rule?.raw || rule?.match || '—'}</div>
        </div>
        <div className="flex items-start gap-1.5 text-muted">
          <Info size={11} className="mt-0.5 shrink-0 text-accent" />
          <span>
            删除只改这个节点的 yaml（内核会先备份到
            <span className="font-mono"> /tmp/hy2-shunt-bak</span>），
            <b className="text-ink">要生效还得再点一次「应用」</b>。
            删掉最后一条规则时 acl 段整体移除，节点回到纯 direct。
          </span>
        </div>
        <div className="flex items-center gap-1.5">
          <ShuntHelp field="del" />
          <span className="text-[10.5px] text-faint">编号按当前 yaml 顺序，删一条后面的会前移</span>
        </div>
      </div>
    </Modal>
  )
}

/* ------------------------------------------------------------------ 主视图 */
export function Hy2ShuntTab() {
  const [view, setView] = useState<Hy2Overview | null>(null)
  const [node, setNode] = useState('')
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [probe, setProbe] = useState('gpt.com')
  // 写入成功但还没应用（横幅 + 应用按钮）
  const [pending, setPending] = useState<{ text: string } | null>(null)
  const [outcome, setOutcome] = useState<ApplyOutcome | null>(null)
  const [busy, setBusy] = useState(false)
  const [outboundOpen, setOutboundOpen] = useState(false)
  const [ruleOpen, setRuleOpen] = useState(false)
  const [delTarget, setDelTarget] = useState<Hy2EgressRule | null>(null)
  const [delErr, setDelErr] = useState('')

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

  const applyNow = useCallback(async () => {
    setBusy(true)
    setOutcome(null)
    try {
      const r = await api.post<ApplyOutcome>('/api/client/hysteria2/shunt/apply', { node })
      setOutcome({ ...r, ok: true })
      setPending(null)
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      const d = (ae?.detail ?? {}) as Partial<ApplyOutcome>
      setOutcome({
        ok: false,
        state: d.state ?? 'ERROR',
        state_label: d.state_label ?? '没有生效',
        message: ae?.message ?? (e instanceof Error ? e.message : String(e)),
        unit: d.unit ?? '',
        file: d.file ?? '',
        preflight: d.preflight ?? '',
        rolled_back: !!d.rolled_back,
        rollback_backup: d.rollback_backup ?? '',
        failed_config_backup: d.failed_config_backup ?? '',
        kernel_error: d.kernel_error ?? '',
        manual_command: d.manual_command ?? '',
        errors: d.errors ?? [],
        log_tail: d.log_tail ?? [],
      })
    } finally {
      setBusy(false)
      // 不管成功失败都重新读一次：回滚会把 yaml 盖回旧内容，表格必须跟着变
      void load(node)
      // apply 会重启节点：体检里的 service/port/cert 结论全部可能变，缓存必须失效重拉
      reloadDoctorAfterWrite()
    }
  }, [node, load])

  const confirmDelete = useCallback(async (applyAfter: boolean) => {
    if (!delTarget) return
    setBusy(true)
    setDelErr('')
    try {
      const r = await api.del<{ rule: string; index: number; remaining: number }>(
        '/api/client/hysteria2/shunt/rule',
        { node, index: delTarget.index })
      setPending({
        text: `已删除规则 #${delTarget.index}${r.rule ? `「${r.rule}」` : ''}，尚未生效`
          + `（这个节点还剩 ${r.remaining ?? '—'} 条规则）`,
      })
      setOutcome(null)
      setDelTarget(null)
      void load(node)
      // 「删除并立即应用」：先删再 apply **两次请求**，不是把写与应用合成一步
      // （apply 始终是它自己的端点；这里只是把两次点击连起来，中间仍是用户明确同意的）
      if (applyAfter) await applyNow()
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      setDelErr(ae?.message ?? (e instanceof Error ? e.message : String(e)))
    } finally {
      setBusy(false)
    }
  }, [delTarget, node, load, applyNow])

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
  const ops = eg.ops
  const writable = !!ops?.available
  const canAddOutbound = writable && !!ops?.ops?.outbound_add
  const canAddRule = writable && !!ops?.ops?.rule_add
  const canDelete = writable && !!ops?.ops?.rule_delete
  const canApply = writable && !!ops?.ops?.apply
  const select = (
    <div className="flex flex-wrap items-center gap-1.5">
      <span className="text-[11px] text-muted">节点</span>
      <select className="input h-7 w-40 text-[11.5px]" value={node}
        onChange={(e) => {
          setNode(e.target.value)
          setPending(null); setOutcome(null); setDelErr('')
          void load(e.target.value)
        }}>
        {view.nodes.length === 0 && <option value="">（无节点）</option>}
        {view.nodes.map((n) => <option key={n.name} value={n.name}>{n.name}</option>)}
      </select>
      <button className="btn-ghost btn-sm" onClick={() => void load(node)}>
        <RefreshCw size={12} /> 刷新
      </button>
      <Hy2Help featureKey="shunt" />
    </div>
  )

  const defaultName = eg.default_outbound || 'direct'

  return (
    <div className="space-y-3">
      {/* 体检徽标：与工作区顶部面板同一份 level/摘要 */}
      <Hy2DoctorChip />

      {/* ------------------------------ 一句话把规则讲清楚 */}
      <div className="rounded-xl border border-line bg-elevated/60 px-3.5 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <Route size={13} className="text-accent" />
          <span className="text-[12.5px] font-semibold">出站与分流怎么看 / 怎么加</span>
          <Badge tone={writable ? 'accent' : 'neutral'}>
            {writable ? '可加出站 · 可加规则' : '当前只能看'}
          </Badge>
          <Badge tone="neutral">出站只有 socks5 / http</Badge>
        </div>
        <ul className="mt-2 space-y-1 text-[11.5px] leading-relaxed text-muted">
          <li>
            每条 <span className="font-mono">acl</span> 规则写成「
            <b className="text-ink">出口(条件)</b>」，例如
            <span className="font-mono"> socks01(domain:gpt.com)</span>
            ：意思是"gpt.com 及其子域，都从 socks01 这个出口出去"。
          </li>
          <li>
            规则<b className="text-ink">自上而下，命中第一条就停</b>；一条都不命中时走
            <b className="text-ink">默认出口</b>——也就是出站列表的
            <b className="text-ink">第一项</b>（当前是
            <span className="font-mono"> {defaultName}</span>），<u>不是"默认直连"</u>。
            所以想让"只分流一部分、其余直连"，最后要补一条
            <span className="font-mono"> direct(all)</span>。
          </li>
          <li>
            做法就三步：<b className="text-ink">① 加出站</b>（填 socks5/http 的地址端口账号）
            → <b className="text-ink">② 加规则</b>（哪个域名走哪个出口）
            → <b className="text-ink">③ 应用</b>（重启这个节点，改动才生效）。
            写完不会自动生效，中间可以反复核对——这是刻意的。
          </li>
        </ul>
      </div>

      <Card>
        <CardHeader title="出站与分流" icon={<Route size={13} />} dense
          subtitle={eg.available
            ? `来自 kctl server shunt show --name ${eg.node || node || '—'} --json · 只读展示，写入走 kctl`
            : '这个节点的出站与分流读不到'}
          right={select} />

        {!eg.available ? (
          <EmptyState compact icon={<AlertTriangle size={18} />} title="读不到这个节点的出站与分流"
            hint={eg.unavailable_reason || 'kctl 没有返回这个节点的 shunt 结构。'} />
        ) : (
          <div className="space-y-3 p-3">
            {/* ---------------- 写入口（加出站 / 加规则 / 应用） */}
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-elevated/50 px-2.5 py-2">
              <button className={clsx('btn-primary btn-sm', !canAddOutbound && 'opacity-50')}
                disabled={!canAddOutbound}
                title={canAddOutbound ? '加一个 socks5 / http 出站（写完不重启，还要点应用）'
                  : (ops?.reason || '这台机器上暂时不能写')}
                onClick={() => setOutboundOpen(true)}>
                <Plus size={12} /> 加出站
              </button>
              <button className={clsx('btn-outline btn-sm', !canAddRule && 'opacity-50')}
                disabled={!canAddRule}
                title={canAddRule ? '加一条分流规则（写完不重启）'
                  : (ops?.reason || '这台机器上暂时不能写')}
                onClick={() => setRuleOpen(true)}>
                <Route size={12} /> 加规则
              </button>
              <div className="mx-1 h-4 w-px bg-line" />
              <button className={clsx('btn-outline btn-sm', !canApply && 'opacity-50')}
                disabled={!canApply || busy || !node}
                title={canApply ? `应用：重启 hysteria-server@${node} 让改动生效（会断几秒）`
                  : (ops?.reason || '这台机器上暂时不能应用')}
                onClick={() => void applyNow()}>
                {busy ? <Spinner className="h-3 w-3" /> : <RefreshCw size={12} />} 应用
              </button>
              <div className="flex flex-1 flex-wrap items-center justify-end gap-1.5 text-[10.5px] leading-relaxed text-faint">
                <ShuntHelp field="apply" />
                <span>
                  写只改 yaml（自动备份到 /tmp/hy2-shunt-bak），<b className="text-ink">应用才重启生效</b>
                </span>
              </div>
            </div>

            {!writable && (
              <div className="rounded-lg border border-line px-2.5 py-2">
                <div className="flex items-center gap-1.5 text-[11.5px] font-medium">
                  <Lock size={11} className="text-muted" />
                  为什么现在还不能写
                </div>
                <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
                  {ops?.reason || '读不到 kctl 的写能力清单'}
                </div>
              </div>
            )}

            {/* ---------------- 未生效横幅 + 应用结果 */}
            {pending && (
              <div className="flex flex-wrap items-center gap-2 rounded-lg border border-warn/25 bg-warn-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-warn">
                <AlertTriangle size={12} className="shrink-0" />
                <span className="min-w-0 flex-1">
                  <b>{pending.text}</b>——要让线上生效，点右边「应用」（会重启
                  <span className="font-mono"> hysteria-server@{node} </span>，断几秒）。
                </span>
                <button className="btn-outline btn-sm" disabled={!canApply || busy}
                  onClick={() => void applyNow()}>
                  {busy ? <Spinner className="h-3 w-3" /> : <RefreshCw size={12} />} 现在应用
                </button>
              </div>
            )}
            {outcome && <ApplyOutcomeCard outcome={outcome} />}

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
                hint={eg.empty_reason}
                action={canAddOutbound ? (
                  <button className="btn-primary btn-sm" onClick={() => setOutboundOpen(true)}>
                    <Plus size={12} /> 加第一个出站
                  </button>
                ) : undefined} />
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

            {/* ---------------- 规则：条件 → 出口（每行可删） */}
            {eg.rules.length > 0 && (
              <div className="overflow-x-auto rounded-lg border border-line">
                <table className="table">
                  <thead>
                    <tr>
                      <th className="w-10">#</th><th>条件（域名 / IP）</th>
                      <th>类别</th><th>→ 出口</th><th>这条规则的状态</th>
                      <th className="w-16">操作</th>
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
                        <td>
                          <button className={clsx('btn-ghost btn-sm text-danger',
                            !canDelete && 'opacity-40')}
                            disabled={!canDelete || busy}
                            title={canDelete ? '删除这条规则（删除后还要点应用才生效）'
                              : (ops?.reason || '这台机器上暂时不能删')}
                            onClick={() => { setDelErr(''); setDelTarget(r) }}>
                            <XCircle size={11} /> 删除
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {delErr && (
              <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-danger">
                <div className="mb-1 flex items-center gap-1.5 font-medium">
                  <XCircle size={12} /> 删除失败
                </div>
                <div className="break-words">{delErr}</div>
              </div>
            )}

            {/* ---------------- "我会怎么配"：3-6 行路径说明（Web 与原生菜单两条路） */}
            <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2.5">
              <div className="mb-1 flex flex-wrap items-center gap-1.5 text-[11.5px] font-medium">
                <Info size={11} className="text-accent" />
                我会怎么配（以 gpt.com 走指定出口为例）
                <ShuntHelp field="outbound" />
              </div>
              <ol className="ml-4 list-decimal space-y-0.5 text-[11px] leading-relaxed text-muted">
                <li>先确认有一个能用的 socks5 / http 代理（例如本机再跑一个 hysteria 客户端，它会开 socks5 端口）。</li>
                <li>
                  点上面「加出站」：出站名 <span className="font-mono">socks01</span>、类型 socks5、
                  地址 <span className="font-mono">127.0.0.1</span>、端口 <span className="font-mono">33934</span>
                  （要认证就再填账号密码）→ 写入后提示"尚未生效"。
                </li>
                <li>
                  点「加规则」：匹配方式 domain、值 <span className="font-mono">gpt.com</span>、
                  出口选 <span className="font-mono">socks01</span> →
                  内核会写成一整行 <span className="font-mono">socks01(domain:gpt.com)</span>。
                </li>
                <li>
                  想让其余流量仍走直连，最后再加一条 <span className="font-mono">direct(all)</span>
                  类似的兜底；顺序不能反（命中第一条就停）。
                </li>
                <li>
                  点「应用」：内核先静态校验、再用候选副本做内核预检，都过了才重启
                  <span className="font-mono"> hysteria-server@{node || '<节点>'} </span>
                  （断几秒）。失败会自动用写前备份回滚，并把内核原文显示出来。
                </li>
                <li>
                  不想用 Web 也行：原生菜单「1 服务端 → 5 分流管理 → 2/3 添加出站、4 添加规则」，
                  走的是同一批<span className="font-mono"> shunt_*_core </span>函数。
                </li>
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

            {/* ---------------- 协议能力 */}
            <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2.5">
              <div className="flex flex-wrap items-center gap-1.5 text-[11.5px] font-medium">
                <ShieldQuestion size={11} className="text-accent" />
                这个内核支持什么出口 / 能写什么
              </div>
              <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="text-muted">支持：</span>
                {eg.supported_types.map((t) => <span key={t} className="tag">{t}</span>)}
                <span className="ml-1 text-muted">Web 能加：</span>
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
              {writable && (
                <ul className="mt-1.5 space-y-0.5 text-[10.5px] leading-relaxed text-faint">
                  {(ops?.notes ?? []).map((n, i) => <li key={i}>· {n}</li>)}
                </ul>
              )}
            </div>

            <div className="text-[10.5px] leading-relaxed text-faint">
              {eg.note || 'ACL 规则自上而下命中第一条；都不命中时走 outbounds 第一项。'}
              出站只报"有没有账号/密码"，不回显明文（kctl 自己就把 http 出站的 url 脱敏成 ***@）。
              写入的内核实现只有一份（<span className="font-mono">shunt_*_core</span>），
              和原生菜单「服务端 → 5 分流管理」是同一批函数。
            </div>
          </div>
        )}
      </Card>

      <AddOutboundModal open={outboundOpen} node={node}
        onClose={() => setOutboundOpen(false)}
        onDone={(text) => { setPending({ text }); setOutcome(null) }} />

      <AddRuleModal open={ruleOpen} node={node} nodes={view.nodes.map((n) => n.name)}
        egress={eg} onClose={() => setRuleOpen(false)}
        onDone={(text, usedNode) => {
          setPending({ text })
          setOutcome(null)
          if (usedNode && usedNode !== node) { setNode(usedNode); void load(usedNode) }
          else void load(node)
        }} />

      <DeleteRuleModal rule={delTarget} node={node} busy={busy} canApply={canApply}
        onClose={() => setDelTarget(null)}
        onConfirm={(applyAfter) => void confirmDelete(applyAfter)} />
    </div>
  )
}
