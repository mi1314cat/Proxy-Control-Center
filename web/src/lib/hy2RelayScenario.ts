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
  { id: 'server-local', label: '就在 HY2 服务端这台机器上', hint: '目标只监听/只允许本机访问 → 远端填 127.0.0.1' },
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
    warnings.push(`目标端口 ${port} 是低位端口：本地建议用 ${localPort}（CC 上低位端口通常要 root）`)
  }

  const authNote = input.auth === 'none'
    ? '目标服务自己不要认证：中继只把字节流搬过去，**这里没有第二套密码要填**。'
    : '目标服务自己要认证（例如它本身也是个 HY2/socks 代理）：那套账号密码**不要填在这里**。'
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
