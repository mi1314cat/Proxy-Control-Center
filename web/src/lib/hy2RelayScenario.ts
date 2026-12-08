/** 「用我的场景生成配置」的判定模型（中继向导第 2 步）。

 *  用户原话（真实场景，决定了这里的三个问题）：
 *  ```
 *  CC（客户端）──HY2 隧道──> RN（中继服务端）───> 目标服务器:某端口（该端口本身是一个 HY2 节点）
 *  ```
 *  "这里面有两套密码和认证，客户端这边怎么配置？"
 *
 *  两套认证（**事实，不是推理**）：
 *    1. **隧道认证** = CC 连 RN 的那一个 HY2 节点自己的 auth/obfs/ECH → 在「第 1 步 中继服务端」
 *       配一次（写 relay-server.conf，`kctl server relay server set --from-node`）。
 *    2. **目标认证** = 到达目标端口后，那个服务（如果它本身也是 HY2/socks）自己的账号密码。
 *  **关键结论**：中继（`tcpForwarding`/`udpForwarding`）只把 TCP/UDP 字节流搬到目标端口，
 *  它**不解析、也不使用**目标服务的认证。所以这两套彼此独立：客户端只在最外层配一次隧道认证，
 *  内层认证由最终使用这个本地端口的应用提供（浏览器/数据库客户端/代理客户端自己填）。
 *
 *  这个文件只做**纯函数判定**（不碰网络、不调接口），返回"CC 上到底填什么"：
 *  本地监听端口 + 远端地址（服务端视角）+ 两条"不用填什么"的说明。
 */

export type RelayReach = 'server-local' | 'server-lan' | 'public'
export type RelayProto = 'tcp' | 'udp'
export type RelayTargetAuth = 'none' | 'own'

export const RELAY_REACH_OPTIONS: { id: RelayReach; label: string; hint: string }[] = [
  { id: 'server-local', label: '就在 Hysteria2 服务端这台机器上', hint: '目标只监听/只允许本机访问 → 远端填 127.0.0.1' },
  { id: 'server-lan', label: '在服务端的内网里（另一台机器）', hint: '填那台机器的内网 IP（服务端能直连的）' },
  { id: 'public', label: '在公网（服务端能直接连到）', hint: '填服务端能解析/连到的公网地址；不要填你自己的地址' },
]

export interface RelayScenarioInput {
  reach: RelayReach
  proto: RelayProto
  auth: RelayTargetAuth
  /** 目标端口（用户输入，字符串：来自 <input>，不替用户猜） */
  targetPort: string
  /** reach=server-lan 时：目标在服务端内网里的地址 */
  lanHost?: string
  /** reach=public 时：目标公网地址（域名或 IP） */
  publicHost?: string
}

export interface RelayScenarioPlan {
  ok: boolean
  reach: RelayReach
  proto: RelayProto
  /** 服务端视角的远端地址：`host:port`（就是 relay.conf 里那一列） */
  remoteAddr: string
  /** 建议的本机监听端口（CC 上） */
  localPort: number
  /** 建议的本机监听地址：`127.0.0.1:<localPort>`（只给本机用；要共享才改 0.0.0.0） */
  localAddr: string
  /** 还缺哪些输入（ok=false 时非空，直接显示给用户） */
  missing: string[]
  /** 需要提醒的坑（不阻断） */
  warnings: string[]
  /** 目标自己的认证要不要填（固定是"不用填"，这里把"为什么"说清楚） */
  authNote: string
  /** 协议说明（tcp 真连接；udp 只能证明去程 + 成功率取决于链路） */
  protoNote: string
  /** 三行"照着做"的步骤 */
  steps: string[]
}

const HOST_RE = /^[A-Za-z0-9._\-[\]:]+$/

function parsePort(raw: string): number {
  const n = Number((raw || '').trim())
  if (!Number.isInteger(n) || n < 1 || n > 65535) return 0
  return n
}

/** 低位端口不可用时给一个稳定建议值：目标端口 >= 1024 就同号（最好记），否则 +10000。 */
export function suggestLocalPort(targetPort: number): number {
  if (!targetPort) return 0
  if (targetPort >= 1024) return targetPort
  const shifted = 10000 + targetPort
  return shifted > 65535 ? 0 : shifted
}

/** 三个问题 + 两个输入 → 「CC 上到底填什么」。 */
export function planRelayScenario(input: RelayScenarioInput): RelayScenarioPlan {
  const missing: string[] = []
  const warnings: string[] = []
  const port = parsePort(input.targetPort)
  if (!port) missing.push('目标端口（1-65535）')

  let host = ''
  if (input.reach === 'server-local') {
    host = '127.0.0.1'
  } else {
    const raw = (input.reach === 'server-lan' ? input.lanHost : input.publicHost) || ''
    host = raw.trim()
    if (!host) {
      missing.push(input.reach === 'server-lan' ? '目标在服务端内网里的 IP' : '目标的公网地址')
    } else if (!HOST_RE.test(host)) {
      missing.push('目标地址里只能有字母/数字/点/短横线/冒号（不要带 http:// 或路径）')
      host = ''
    } else if (input.reach === 'server-lan' && /^127\./.test(host)) {
      warnings.push('127.x 是服务端**自己**的回环，不是内网里另一台机器；内网目标请填它的内网 IP')
    }
  }

  const localPort = suggestLocalPort(port)
  if (port && !localPort) warnings.push('这个端口没法给出建议的本地端口，请手工填一个 10000 以上的')
  if (port && port < 1024) {
    warnings.push(`目标端口 ${port} 是低位端口：本地建议用 ${localPort}（客户端上低位端口通常要 root）`)
  }

  const authNote = input.auth === 'none'
    ? '目标服务自己不要认证：中继只把字节流搬过去，**这里没有第二套密码要填**。'
    : '目标服务自己要认证（例如它本身也是个 Hysteria2/socks 代理）：那套账号密码**不要填在这里**。'
      + '中继只是把字节流原样送到目标端口，不解析也不使用它的认证 —— '
      + '等你用这个本地端口时，由你的应用（客户端/浏览器）自己填目标的那套账号密码。'
      + 'PCC 上只需要第 1 步那一次隧道认证（auth/obfs/ECH）。'

  const protoNote = input.proto === 'udp'
    ? 'UDP 走 udpForwarding：UDP 无连接，探测只能证明"去程包已发出"，'
      + '**需要目标侧配合，成功率取决于链路**（内核会话超时 20s）。'
    : 'TCP 走 tcpForwarding：内核会建真实 TCP 连接，"探测可达性"返回 tcp_connect_ok 才算通。'

  const remoteAddr = host && port ? `${host}:${port}` : ''
  const ok = !missing.length && !!remoteAddr && !!localPort

  const steps = [
    localPort ? `本地监听填 ${localPort}（= 你电脑上的 127.0.0.1:${localPort}）` : '本地监听：先填目标端口',
    remoteAddr ? `远端地址填 ${remoteAddr}（**服务端视角**，不是你的地址）` : '远端地址：先补齐上面缺的项',
    input.proto === 'udp'
      ? '协议选 udp；应用完先用「探测可达性」看，再连本地端口'
      : '协议选 tcp；应用完先点「探测可达性」，通了再从本机连这个端口',
  ]

  return {
    ok, reach: input.reach, proto: input.proto, remoteAddr, localPort,
    localAddr: localPort ? `127.0.0.1:${localPort}` : '',
    missing, warnings, authNote, protoNote, steps,
  }
}

/** 一行摘要（给 result 卡片的标题用）：`tcp 127.0.0.1:8080 → 10.0.0.6:80`。 */
export function scenarioSummary(plan: RelayScenarioPlan): string {
  if (!plan.ok) return '还不能生成：' + (plan.missing[0] || '缺参数')
  return `${plan.proto} ${plan.localAddr} → ${plan.remoteAddr}`
}

/* ------------------------------------------------------------------ ② 要访问的地址
 *  用户原话（决定了这里的两个输入口）：
 *    "我在我的感觉中，就是选一个节点，然后再选择一个 IP 和端口；或者我直接丢给你一个节点
 *     （把另一个服务器的节点信息放进去），你也可以帮我。"
 *
 *  所以「② 要访问的地址」收两种东西：
 *    1. 直接写 `host:port`（服务端视角的目标）；
 *    2. 直接粘贴一个**节点链接**：`hysteria2://auth@host:port/?…` 或
 *       `socks5://user:pass@host:port` —— 自动取出 `host:port`。
 *  链接里的 auth / SNI / obfs / path / query 全部忽略（中继只搬字节流，不解析对面的认证）。
 *  解析不出来时**给明确原因**，绝不猜一个地址出来。
 */
export type RelayTargetParse = {
  ok: boolean
  /** 解析出的 `host:port`（ok=false 时为空） */
  target: string
  host: string
  port: number
  /** 链接协议（`hysteria2` / `socks5` …；空 = 直接填的 host:port） */
  scheme: string
  parsedFrom: 'uri' | 'host:port' | ''
  /** ok=false 时给用户看的一句话 */
  reason: string
  /** ok=true 时的补充说明（链接里的 auth/sni 为什么用不到） */
  note: string
}

/** 能直接粘贴的节点链接协议（其余 scheme 一律明确拒绝，不猜） */
const TARGET_URI_SCHEMES = ['hysteria2', 'hy2', 'socks5', 'socks5h', 'socks']
const HOST_CHARS_RE = /^[A-Za-z0-9._:-]+$/

function emptyTarget(reason = ''): RelayTargetParse {
  return { ok: false, target: '', host: '', port: 0, scheme: '', parsedFrom: '',
    reason, note: '' }
}

/** 拆 `host:port`（支持 `[::1]:443`）；host 已拆出来但缺端口时也返回 host。 */
function splitHostPort(raw: string): { host: string; port: number; why: string } {
  const text = (raw || '').trim()
  if (!text) return { host: '', port: 0, why: '链接里没有主机名' }
  let host = ''
  let portRaw = ''
  if (text.startsWith('[')) {
    const end = text.indexOf(']')
    if (end < 0) return { host: '', port: 0, why: 'IPv6 地址少了右方括号（形如 `[::1]:443`）' }
    host = text.slice(1, end)
    const rest = text.slice(end + 1)
    if (rest.startsWith(':')) portRaw = rest.slice(1)
    else if (rest) return { host: '', port: 0, why: 'IPv6 地址后面要是 `:端口`（形如 `[::1]:443`）' }
  } else {
    const at = text.lastIndexOf(':')
    if (at >= 0) { host = text.slice(0, at); portRaw = text.slice(at + 1) } else host = text
  }
  host = host.trim()
  portRaw = portRaw.trim()
  if (!host) return { host: '', port: 0, why: '地址里没有主机名（要 `host:port`）' }
  if (!HOST_CHARS_RE.test(host)) {
    return { host: '', port: 0, why: '主机名/地址里只能有字母、数字、点、短横线、冒号（不要带 http:// 或路径）' }
  }
  if (!portRaw) return { host, port: 0, why: '地址里没有端口号（要 `host:port`，例如 127.0.0.1:22）' }
  if (!/^\d+$/.test(portRaw)) return { host: '', port: 0, why: `端口必须是数字（收到 ${portRaw}）` }
  const port = Number(portRaw)
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    return { host: '', port: 0, why: `端口要 1-65535（收到 ${portRaw}）` }
  }
  return { host, port, why: '' }
}

/** 解析「② 要访问的地址」：`host:port` 或粘贴的节点链接（纯函数，不碰网络）。 */
export function parseRelayTarget(raw: string): RelayTargetParse {
  const text = (raw || '').trim()
  if (!text) {
    return emptyTarget('先填一个要访问的地址：`host:port`（例如 127.0.0.1:22），'
      + '或直接粘贴一个节点链接（hysteria2://… / socks5://…）')
  }
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):\/\//.exec(text)
  if (m) {
    const scheme = m[1].toLowerCase()
    if (!TARGET_URI_SCHEMES.includes(scheme)) {
      return emptyTarget(`只认 \`hysteria2://\` 或 \`socks5://\` 链接（收到 \`${scheme}://\`）：`
        + '这里要的是中继**要访问的目标地址**，不是网页地址')
    }
    const rest = text.slice(m[0].length)
    let cut = rest.length
    for (const ch of ['/', '?', '#']) {
      const i = rest.indexOf(ch)
      if (i >= 0) cut = Math.min(cut, i)
    }
    let authority = rest.slice(0, cut)
    if (authority.includes('@')) {
      authority = authority.slice(authority.lastIndexOf('@') + 1)
    }
    const parsed = splitHostPort(authority)
    let { host, port } = parsed
    let why = parsed.why
    if (!port && (scheme === 'hysteria2' || scheme === 'hy2')) {
      // 端口跳跃链接常把端口写在 `mport=59860-59875` 里（取区间第一个）
      const mm = /[?&]mport=(\d{1,5})/.exec(rest)
      if (mm && host) { port = Number(mm[1]); why = '' }
    }
    if (why) {
      return emptyTarget(why.includes('没有端口')
        ? '这个链接里没有端口号（应该是 `hysteria2://…@主机:端口`）：没有端口就没法确定要转发到哪'
        : why)
    }
    const target = host.includes(':') ? `[${host}]:${port}` : `${host}:${port}`
    return {
      ok: true, target, host, port, scheme, parsedFrom: 'uri', reason: '',
      note: `已从 \`${scheme}://\` 链接里解析出目标 \`${target}\`——链接自带的 auth / SNI / obfs`
        + ' 用不到：中继只把字节流搬到这个端口，不解析对面的认证。',
    }
  }
  const parsed = splitHostPort(text)
  if (parsed.why) {
    return emptyTarget('地址要写成 `host:port`（例如 127.0.0.1:22），'
      + `不要带 http:// 或路径：${parsed.why}`)
  }
  const target = parsed.host.includes(':')
    ? `[${parsed.host}]:${parsed.port}` : `${parsed.host}:${parsed.port}`
  return { ok: true, target, host: parsed.host, port: parsed.port, scheme: '',
    parsedFrom: 'host:port', reason: '', note: '' }
}

