import React, { useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle, CheckCircle2, CircleSlash, Gauge, Globe2, HardDriveDownload,
  History, Laptop, Network, Plug, RefreshCw, RotateCcw, ShieldAlert, ShieldCheck, Wifi,
  XCircle,
} from 'lucide-react'
import clsx from 'clsx'
import { api, ApiError } from '../lib/api'
import {
  Badge, Card, CardHeader, CopyButton, ProjectMark, Spinner, Toggle, useToast,
} from '../components/ui'

/* ------------------------------------------------------------------ 类型 */
interface ProbeOne {
  ok: boolean
  stage: string
  detail: string
  latency_ms: number
  code?: number
  target?: string
  url?: string
  passed?: number
  total?: number
  results?: ProbeOne[]
}
interface Candidate {
  kernel: string
  host: string
  port: number
  scheme: string
  source: string
  note: string
  url: string
}
interface LastApply {
  ts?: number
  action?: string
  url?: string
  applied?: boolean
  rolled_back?: boolean
  stage?: string
  detail?: string
  self_test?: string
  env_file?: string
  profile_file?: string
}
interface HistItem {
  ts?: number
  action?: string
  from?: string
  to?: string
  stage?: string
  detail?: string
  removed?: string[]
}
interface EgressState {
  scope: 'pcc' | 'system'
  choice: string
  candidate: any
  verified_at: number | null
  verified_ok: boolean
  detail: string
  last_apply?: LastApply | null
  history?: HistItem[]
}
interface SystemInfo {
  enabled: boolean
  url: string
  env_file: string
  profile_file: string
  env_file_exists: boolean
  profile_file_exists: boolean
  healthy: boolean
  problems: string[]
  env_file_has_export: boolean
  profile_ok: boolean
  systemd_env_present: boolean
  git_proxy?: string
  root?: string
}
interface LanInbound {
  scheme: string
  bind_host: string
  bind_port: number
  listen: string
  scope: 'loopback' | 'wildcard' | 'lan' | 'unknown'
  source: string
  note: string
}
interface LanAction {
  available: boolean
  capability: string
  supported_by_kernel: boolean
  needs_kernel_support: boolean
  reason: string
  suggested_commands: string[]
  manual_steps: string[]
  kernel_side_todo?: string
  already_open?: boolean
}
/** TUN = **虚拟网卡**，不是端口：没有可复制的代理 URL（后端也恒不给 copy_url）。 */
interface LanTunEntry {
  kind: 'tun'
  origin: 'config' | 'distribution'
  type: string
  tag: string
  label: string
  what: string
  affects: string
  address: string[]
  auto_route?: boolean | null
  strict_route?: boolean | null
  stack?: string
  mtu?: number | null
  source: string
  copyable: false
  copy_url: ''
  note: string
  url_masked?: string
}
interface LanTun {
  present: boolean
  label: string
  what: string
  affects: string
  /** 恒为空数组：TUN 没有"填进代理设置"的地址 */
  copy_urls: string[]
  entries: LanTunEntry[]
  note: string
}
/** 非代理口（redirect / tproxy / dns / api…）：只作说明，不是给设备填的入口。 */
interface LanControlEntry {
  kind: 'control'
  type: string
  tag: string
  listen: string
  bind_port: number
  source: string
  label: string
  copyable: false
  note: string
}
/** 内核自带的 LAN 配置分发（sing-box 有）：两条链接，一条不带入站、一条带 TUN。 */
interface LanDistribution {
  kernel: string
  kind: 'subscription'
  unit: string
  present: boolean
  listening: boolean
  port: number
  path: string
  tun_path: string
  token_masked: string
  token_present: boolean
  proxy_url_masked: string
  tun_url_masked: string
  tun_variant: boolean
  tun_inbound?: Record<string, unknown> | null
  script: string
  note: string
}
interface LanEntry {
  kernel: string
  label: string
  installed: boolean
  installed_evidence: { dir: string; unit: any; binary: boolean }
  config: string
  service: { unit: string; present: boolean; enabled: string }
  inbounds: LanInbound[]
  /** 三分类（后端给出，页面不猜）：代理入口 / TUN / 控制口 */
  proxy_inbounds?: LanInbound[]
  tun?: LanTun
  has_tun?: boolean
  control_entries?: LanControlEntry[]
  lan_distributions?: LanDistribution[]
  entries_by_kind?: { proxy: number; tun: number; control: number }
  lan_open: boolean
  lan_urls: string[]
  lan_reachable: Record<string, boolean>
  loopback_urls: string[]
  lan_ips: string[]
  action: LanAction
  notes: string[]
  warning: string
}
interface LanView {
  lan_ips: string[]
  entries: LanEntry[]
  hysteria2: LanEntry | null
  kernel_side_gaps: { kernel: string; capability: string; needs_kernel_support: boolean }[]
}
interface EgressResp {
  state: EgressState
  system: SystemInfo
  lan?: LanView
  choices: string[]
  candidates: Candidate[]
  excluded: Candidate[]
  applied?: boolean
  rolled_back?: boolean
  reason?: string
}
interface DoctorCheck { id: string; level: 'ok' | 'warn' | 'bad'; title: string; detail: string }

const LABEL: Record<string, string> = {
  direct: '直连', xray: 'Xray', mihomo: 'Mihomo', 'sing-box': 'Sing-box', hysteria2: 'Hysteria2',
}
const STAGE_LABEL: Record<string, string> = {
  dns: 'DNS 解析', tcp: 'TCP 连接', proxy: '代理握手', tls: 'TLS 握手',
  http: 'HTTP 响应', scheme: '协议不支持', url: '地址格式', format: '文件格式',
  selftest: '写入后自检', write: '写文件',
}

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e))
const stageOf = (e: unknown): string => {
  if (e instanceof ApiError && e.detail && typeof e.detail === 'object') {
    const d = e.detail as any
    if (d.stage) return STAGE_LABEL[d.stage] ?? d.stage
  }
  return ''
}

/* ------------------------------------------------------------------ 页面 */
export default function Egress() {
  const { push } = useToast()
  const [data, setData] = useState<EgressResp | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)
  const [testOne, setTestOne] = useState<Record<string, ProbeOne>>({})
  const [testAll, setTestAll] = useState<{ results: (Candidate & { test?: ProbeOne })[]; ok_count: number; total: number } | null>(null)
  const [doctor, setDoctor] = useState<{ checks: DoctorCheck[]; ok: boolean } | null>(null)
  const [lanMsg, setLanMsg] = useState<{ kernel: string; text: string; cmds: string[]; todo?: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.get<EgressResp>('/api/client/egress')
      setData(r)
    } catch (e) {
      push('err', errText(e))
    } finally {
      setLoading(false)
    }
  }, [push])

  useEffect(() => { void load() }, [load])

  const st = data?.state
  const sys = data?.system
  const lanView = data?.lan
  const scope = st?.scope ?? 'pcc'

  /* ---- 动作 ---- */
  const applyChoice = async (body: Record<string, unknown>, label: string, okMsg?: string) => {
    setBusy(label)
    try {
      const r = await api.post<EgressResp>('/api/client/egress', body)
      setData(r)
      if (r.rolled_back) {
        push('err', `写入后自检失败，已自动回滚：${r.reason ?? ''}`)
      } else if (okMsg) {
        push('ok', okMsg)
      } else if (body.scope === 'system') {
        push('ok', '整机代理已写入并通过自检')
      } else if (body.choice === 'direct') {
        push('ok', '已恢复直连')
      } else {
        push('ok', `出口已切换为 ${LABEL[String(body.choice)] ?? body.choice}`)
      }
    } catch (e) {
      const stage = stageOf(e)
      const detail = e instanceof ApiError && e.detail && typeof e.detail === 'object'
        ? (e.detail as any).detail ?? e.message
        : errText(e)
      push('err', `${detail}${stage ? `（卡在${stage}）` : ''}`)
      await load()
    } finally {
      setBusy(null)
    }
  }

  const enableSystem = async () => {
    const choice = st?.choice ?? 'direct'
    if (choice === 'direct') {
      push('err', '先把上面的出口选成某个内核的 HTTP 端口，再开整机代理')
      return
    }
    const cand = st?.candidate
    const yes = window.confirm(
      `整机代理会把 ${cand ? `${cand.host}:${cand.port}` : '当前代理'} 写入\n` +
      `${sys?.env_file ?? '/etc/environment.d/90-pcc-proxy.conf'}\n` +
      `${sys?.profile_file ?? '/etc/profile.d/90-pcc-proxy.sh'}\n\n` +
      '写入前会先经它真连 github.com 验证；\n' +
      '写入后会按文件内容自检，失败自动回滚。\n\n' +
      '影响范围：本机之后新启动、且读取环境变量的程序（已运行的需重启）。\n' +
      'protections：不碰 sshd / /etc/hosts / 默认路由 / DNS 解析器 / 防火墙。\n\n' +
      '确认开启整机出网？')
    if (!yes) return
    await applyChoice({
      choice, scope: 'system', consent: true,
      kernel: cand?.kernel, host: cand?.host, port: cand?.port, scheme: cand?.scheme,
    }, 'system-on')
  }

  const disableSystem = async () => {
    // 只关"整机"，PCC 自身出口保持不变（要连 PCC 一起回直连用顶部那个按钮）
    await applyChoice({ choice: st?.choice ?? 'direct', scope: 'pcc' }, 'system-off',
      '已关闭整机代理（PCC 自身出口不变）')
    setDoctor(null)
  }

  const rescue = async () => {
    setBusy('rescue')
    try {
      const r = await api.post<EgressResp>('/api/client/egress/off', {})
      setData(r)
      push('ok', '已恢复直连：系统代理文件已删除，systemd 环境已清理')
    } catch (e) {
      push('err', errText(e))
    } finally {
      setBusy(null)
    }
  }

  /** 表格里点「选为出口」：整机作用域下必须再确认一次（和开关同一道闸）。 */
  const chooseCandidate = async (c: Candidate) => {
    if ((st?.scope ?? 'pcc') === 'system') {
      const yes = window.confirm(
        `当前是整机作用域。切到 ${c.host}:${c.port} 会重写系统代理文件：\n` +
        '先经它真连 GitHub 验证，写入后再自检，失败自动回滚。\n\n确认切换？')
      if (!yes) return
    }
    await applyChoice({
      choice: c.kernel, kernel: c.kernel, host: c.host, port: c.port,
      scheme: c.scheme, scope, consent: scope === 'system',
    }, 'choose-' + c.port)
  }

  const testCandidate = async (c: Candidate) => {
    setBusy('test' + c.port)
    try {
      const r = await api.post<ProbeOne>('/api/client/egress/test',
        { host: c.host, port: c.port, scheme: c.scheme, kernel: c.kernel })
      setTestOne((v) => ({ ...v, [c.port]: r }))
    } catch (e) {
      push('err', errText(e))
    } finally {
      setBusy(null)
    }
  }

  const runTestAll = async () => {
    setBusy('test-all')
    try {
      const r = await api.post<{ results: (Candidate & { test?: ProbeOne })[]; ok_count: number; total: number }>(
        '/api/client/egress/test-all', { timeout: 6 })
      setTestAll(r)
      push(r.ok_count ? 'ok' : 'err', `${r.ok_count}/${r.total} 个端口真能上 GitHub`)
    } catch (e) {
      push('err', errText(e))
    } finally {
      setBusy(null)
    }
  }

  const runDoctor = async () => {
    setBusy('doctor')
    try {
      const r = await api.post<{ checks: DoctorCheck[]; ok: boolean }>('/api/client/egress/doctor',
        { online: true })
      setDoctor(r)
      push(r.ok ? 'ok' : 'err', r.ok ? '体检通过' : '体检发现问题，见下方清单')
    } catch (e) {
      push('err', errText(e))
    } finally {
      setBusy(null)
    }
  }

  const openLan = async (kernel: string) => {
    setBusy('lan-' + kernel)
    try {
      const r = await api.post<any>('/api/client/lan/open', { kernel })
      if (r.ok) {
        push('ok', r.already_open ? '该内核已经监听局域网地址' : '已通过内核能力开放到局域网')
        setLanMsg(null)
        await load()
      } else if (r.unsupported || r.needs_kernel_support) {
        setLanMsg({
          kernel, text: r.reason ?? '内核没有开放局域网的能力',
          cmds: r.suggested_commands ?? [], todo: r.kernel_side_todo,
        })
        push('info', '这一步需要内核侧补能力，已给出建议命令')
      } else {
        push('err', r.reason ?? '开放失败')
      }
    } catch (e) {
      push('err', errText(e))
    } finally {
      setBusy(null)
    }
  }

  if (loading) {
    return <div className="flex h-32 items-center justify-center"><Spinner /></div>
  }

  const rollbacks = (st?.history ?? []).filter((h) => h.action === 'rollback' || h.action === 'refused')
  const last = st?.last_apply ?? null

  return (
    <div className="space-y-4">
      {/* ------------------------------------------------ 顶部：红线 + 救命通道 */}
      <div className="tone-warn tone-panel flex flex-wrap items-start gap-2 rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
        <AlertTriangle size={14} className="mt-0.5 shrink-0" />
        <span className="min-w-0 flex-1">
          安全红线：整机出网只写 <code className="font-mono">environment.d</code> /
          <code className="font-mono">profile.d</code>；<b>绝不碰</b> sshd、/etc/hosts、默认路由、
          DNS 解析器、防火墙。切换前先经它真连 GitHub，写入后再自检，失败立即自动回滚。
          Web 打不开时，SSH 执行 <code className="font-mono">proxyctl egress off</code> 即可恢复直连。
        </span>
        <button className="btn-outline btn-sm shrink-0" disabled={!!busy} onClick={() => void rescue()}>
          {busy === 'rescue' ? <Spinner /> : <RotateCcw size={13} />} 一键恢复直连
        </button>
      </div>

      {/* ------------------------------------------------ ① 系统出网 */}
      <Card>
        <CardHeader title="系统出网（整机代理）" icon={<Globe2 size={14} />}
          subtitle="写入系统代理文件，让本机新启动的服务也能出网；带验证、自检与自动回滚"
          right={
            <div className="flex items-center gap-2 text-[11px] text-muted">
              <span>{scope === 'system' ? '已开启' : '未开启'}</span>
              <Toggle checked={scope === 'system'} label="整机代理开关"
                onChange={(v) => { v ? void enableSystem() : void disableSystem() }} />
            </div>
          } />
        <div className="space-y-3 p-4">
          <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
            <span className="text-muted">当前出口：</span>
            <Badge tone={st?.choice === 'direct' ? 'neutral' : st?.verified_ok ? 'ok' : 'bad'}>
              {LABEL[st?.choice ?? 'direct'] ?? st?.choice}
            </Badge>
            {st?.candidate && (
              <span className="font-mono text-[11px] text-muted">
                {st.candidate.host}:{st.candidate.port}
              </span>
            )}
            {sys?.url && <span className="tone-ok font-mono text-[11px]">{sys.url}</span>}
            {sys && (
              sys.healthy
                ? <Badge tone="ok" dot>文件格式正常</Badge>
                : <Badge tone="bad" dot>文件有问题</Badge>
            )}
            {sys?.env_file_has_export && <Badge tone="bad">environment.d 带了 export</Badge>}
          </div>

          <div className="grid gap-2 text-[11px] text-muted sm:grid-cols-2">
            <div className="rounded-lg border border-line p-2">
              <div className="mb-1 flex items-center gap-1.5 text-[11.5px] text-fg">
                <HardDriveDownload size={12} /> 写入文件（只允许这两个）
              </div>
              <div className="font-mono text-[10.5px] leading-relaxed">
                {sys?.env_file ?? '/etc/environment.d/90-pcc-proxy.conf'}
                <span className="ml-1 text-faint">（无 export）</span><br />
                {sys?.profile_file ?? '/etc/profile.d/90-pcc-proxy.sh'}
                <span className="ml-1 text-faint">（必须 export）</span>
              </div>
            </div>
            <div className="rounded-lg border border-line p-2">
              <div className="mb-1 flex items-center gap-1.5 text-[11.5px] text-fg">
                <ShieldCheck size={12} /> 绝不触碰
              </div>
              <div className="leading-relaxed">
                sshd / /etc/hosts / 默认路由 / DNS 解析器 / 防火墙。
                不做 TUN、不做透明代理、不改路由表。
              </div>
            </div>
          </div>

          {(sys?.problems ?? []).length > 0 && (
            <ul className="tone-danger tone-panel space-y-1 rounded-lg border p-2 text-[11px]">
              {(sys?.problems ?? []).map((p) => (
                <li key={p} className="flex items-start gap-1.5"><XCircle size={12} className="mt-0.5 shrink-0" />{p}</li>
              ))}
            </ul>
          )}

          {/* 最近一次应用 + 自检 */}
          {last && (
            <div className={clsx('rounded-lg border p-2 text-[11px]',
              last.rolled_back ? 'tone-danger tone-panel' : 'border-line')}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-muted">最近一次：</span>
                <Badge tone={last.rolled_back ? 'bad' : last.applied ? 'ok' : 'warn'}>
                  {last.rolled_back ? '已自动回滚' : last.applied ? '已应用' : last.action ?? '无'}
                </Badge>
                {last.action && <span className="font-mono text-[10.5px] text-faint">{last.action}</span>}
                {last.stage && <span className="text-[10.5px] text-faint">卡在 {STAGE_LABEL[last.stage] ?? last.stage}</span>}
                {last.ts && <span className="text-[10.5px] text-faint">{new Date(last.ts * 1000).toLocaleString()}</span>}
              </div>
              {last.detail && <div className="mt-1 leading-relaxed text-muted">{last.detail}</div>}
              {last.self_test && <div className="mt-0.5 text-[10.5px] text-faint">自检：{last.self_test}</div>}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <button className="btn-outline btn-sm" disabled={!!busy} onClick={() => void runDoctor()}>
              {busy === 'doctor' ? <Spinner /> : <Gauge size={13} />} 体检
            </button>
            <button className="btn-ghost btn-sm" disabled={!!busy} onClick={() => void load()}>
              <RefreshCw size={13} /> 刷新状态
            </button>
            <span className="text-[10.5px] text-faint">
              开启前会先测 github.com 与 raw.githubusercontent.com，两个都通才写
            </span>
          </div>

          {doctor && (
            <div className="space-y-1 rounded-lg border border-line p-2">
              {doctor.checks.map((c) => (
                <div key={c.id} className="flex items-start gap-1.5 text-[11px]">
                  <span className={clsx('mt-1 h-1.5 w-1.5 shrink-0 rounded-full',
                    c.level === 'ok' ? 'bg-ok' : c.level === 'warn' ? 'bg-warn' : 'bg-danger')} />
                  <span className="w-28 shrink-0 text-muted">{c.title}</span>
                  <span className="min-w-0 flex-1 break-words text-fg">{c.detail}</span>
                </div>
              ))}
            </div>
          )}

          {/* 回滚记录 */}
          <div>
            <div className="mb-1 flex items-center gap-1.5 text-[11.5px] text-muted">
              <History size={12} /> 回滚 / 拒绝记录
              <span className="text-faint">（验证不过就不切，记录会留在这里）</span>
            </div>
            {rollbacks.length === 0 ? (
              <div className="text-[11px] text-faint">还没有回滚记录</div>
            ) : (
              <div className="space-y-1">
                {rollbacks.slice(-8).reverse().map((h, i) => (
                  <div key={`${h.ts}-${i}`} className="flex flex-wrap items-center gap-2 text-[11px]">
                    <Badge tone={h.action === 'rollback' ? 'bad' : 'warn'}>
                      {h.action === 'rollback' ? '自检失败已回滚' : '验证不过已拒绝'}
                    </Badge>
                    {h.to && <span className="font-mono text-[10.5px] text-muted">{h.to}</span>}
                    {h.stage && <span className="text-[10.5px] text-faint">{STAGE_LABEL[h.stage] ?? h.stage}</span>}
                    {h.ts && <span className="text-[10.5px] text-faint">{new Date(h.ts * 1000).toLocaleString()}</span>}
                    {h.detail && <span className="min-w-0 flex-1 truncate text-muted">{h.detail}</span>}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </Card>

      {/* ------------------------------------------------ ② 局域网接入（含 HY2） */}
      <Card>
        <CardHeader title="局域网接入" icon={<Wifi size={14} />}
          subtitle="给手机 / 电视 / 另一台电脑用的 SOCKS5 / HTTP 入口——这不是 PCC 自己的出网"
          right={<button className="btn-ghost btn-sm" disabled={!!busy} onClick={() => void load()}>
            <RefreshCw size={13} /> 刷新
          </button>} />

        <div className="space-y-2 p-4">
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
            <Laptop size={12} />
            <span>本机局域网地址：</span>
            {(lanView?.lan_ips ?? []).length === 0
              ? <Badge tone="warn">没检测到局域网地址</Badge>
              : (lanView?.lan_ips ?? []).map((ip) => (
                <code key={ip} className="rounded bg-elevated px-1.5 py-0.5 font-mono text-[10.5px]">{ip}</code>
              ))}
            <span className="text-faint">·</span>
            <span className="tone-warn">公网不要暴露（别把端口映射到公网）</span>
          </div>
          <div className="text-[10.5px] text-faint">
            局域网设备填 <code className="font-mono">socks5://&lt;本机 LAN IP&gt;:&lt;端口&gt;</code>
            （混合端口也可填 <code className="font-mono">http://&lt;本机 LAN IP&gt;:&lt;端口&gt;</code>）；
            这是给别的设备用的入口，不是 PCC 自己的出网。
          </div>

          {(lanView?.entries ?? []).map((e) => (
            <LanCard key={e.kernel} e={e} busy={busy} onOpen={() => void openLan(e.kernel)} />
          ))}

          {lanMsg && (
            <div className="tone-warn tone-panel rounded-lg border p-2 text-[11px]">
              <div className="mb-1 flex items-center gap-1.5 font-medium">
                <ShieldAlert size={12} /> {LABEL[lanMsg.kernel] ?? lanMsg.kernel}：{lanMsg.text}
              </div>
              <div className="space-y-1">
                {lanMsg.cmds.map((c) => (
                  <div key={c} className="flex items-center gap-1.5">
                    <code className="min-w-0 flex-1 truncate rounded bg-black/30 px-1.5 py-0.5 font-mono text-[10.5px]">{c}</code>
                    <CopyButton text={c} label="复制" />
                  </div>
                ))}
              </div>
              {lanMsg.todo && <div className="tone-warn mt-1 text-[10.5px]">{lanMsg.todo}</div>}
            </div>
          )}

          {(lanView?.hysteria2?.installed === false) && (
            <div className="rounded-lg border border-line p-2 text-[11px] leading-relaxed text-muted">
              <b className="text-fg">HY2 客户端本机还没装</b>：没有 <code className="font-mono">/root/catmi/hy2_client/current.yaml</code>，
              也没有 <code className="font-mono">hysteria-client.service</code>。
              PCC 不会替你装内核；装好后这里会自动出现 SOCKS5 监听与局域网 URL。
            </div>
          )}
        </div>
      </Card>

      {/* ------------------------------------------------ ③ 真连测试 */}
      <Card>
        <CardHeader title="真连测试（proxy-panel 式）" icon={<Plug size={14} />}
          subtitle="端口在监听 ≠ 代理能用：逐个经它请求 GitHub，拿到 2xx/3xx 才算通"
          right={<button className="btn-outline btn-sm" disabled={!!busy} onClick={() => void runTestAll()}>
            {busy === 'test-all' ? <Spinner /> : <Gauge size={13} />} 全部测一遍
          </button>} />

        <div className="overflow-x-auto p-4">
          {(data?.candidates ?? []).length === 0 ? (
            <div className="text-[11.5px] text-muted">
              没有发现代理入站。确认本机客户端已运行并监听混合 / HTTP / SOCKS5 端口。
            </div>
          ) : (
            <table className="w-full text-[11.5px]">
              <thead>
                <tr className="text-left text-[10.5px] text-faint">
                  <th className="pb-1 font-normal">内核</th>
                  <th className="pb-1 font-normal">地址</th>
                  <th className="pb-1 font-normal">协议</th>
                  <th className="pb-1 font-normal">GitHub</th>
                  <th className="pb-1 font-normal">延迟</th>
                  <th className="pb-1 font-normal">状态</th>
                  <th className="pb-1 font-normal"></th>
                </tr>
              </thead>
              <tbody>
                {(data?.candidates ?? []).map((c) => {
                  const all = testAll?.results.find((r) => r.kernel === c.kernel && r.port === c.port)
                  const res = testOne[c.port] ?? all?.test
                  const selected = st?.candidate?.port === c.port && st?.choice === c.kernel
                  return (
                    <tr key={`${c.kernel}-${c.port}`} className="border-t border-line/60">
                      <td className="py-1.5">
                        <span className="flex items-center gap-1.5">
                          <ProjectMark projectId={c.kernel} name={LABEL[c.kernel]} size="sm" />
                          {LABEL[c.kernel] ?? c.kernel}
                          {selected && <Badge tone="accent">出口</Badge>}
                        </span>
                      </td>
                      <td className="py-1.5 font-mono text-[10.5px] text-muted">{c.host}:{c.port}</td>
                      <td className="py-1.5"><Badge>{c.scheme}</Badge></td>
                      <td className="py-1.5">
                        {res
                          ? (res.ok
                            ? <span className="tone-ok flex items-center gap-1"><CheckCircle2 size={11} />通</span>
                            : <span className="tone-danger flex items-center gap-1"><XCircle size={11} />不通</span>)
                          : <span className="text-faint">未测</span>}
                      </td>
                      <td className="py-1.5 text-muted">{res?.ok ? `${res.latency_ms} ms` : '—'}</td>
                      <td className="py-1.5 min-w-0 max-w-[280px]">
                        <span className={clsx('line-clamp-2 text-[10.5px]',
                          res && !res.ok ? 'tone-danger' : 'text-muted')}>
                          {res ? (res.ok ? `${res.passed ?? 2}/${res.total ?? 2} 个目标通过` : `${STAGE_LABEL[res.stage] ?? res.stage}：${res.detail}`) : c.source}
                        </span>
                      </td>
                      <td className="py-1.5">
                        <span className="flex items-center gap-1">
                          <button className="btn-ghost btn-sm" disabled={!!busy}
                            onClick={() => void testCandidate(c)}>
                            {busy === 'test' + c.port ? <Spinner /> : null} 测试
                          </button>
                          <button className="btn-primary btn-sm"
                            disabled={!!busy || c.scheme !== 'http'}
                            title={c.scheme !== 'http'
                              ? 'SOCKS5 不能写进 http_proxy；它只用于局域网设备接入'
                              : '选为出口（整机作用域会先验证再写）'}
                            onClick={() => void chooseCandidate(c)}>
                            {busy === 'choose-' + c.port ? <Spinner /> : null} 选为出口
                          </button>
                        </span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}

          {testAll && (
            <div className="mt-2 text-[11px] text-muted">
              本轮实测：<b className={testAll.ok_count ? 'tone-ok' : 'tone-danger'}>
                {testAll.ok_count}/{testAll.total}
              </b> 个端口能真正上 GitHub。
            </div>
          )}
        </div>
      </Card>

      {/* ------------------------------------------------ 被排除的端口 */}
      <Card>
        <CardHeader title="被排除的端口" icon={<ShieldAlert size={14} />}
          subtitle="控制 API / gRPC 不是代理出口，永远不会出现在可选项里" />
        <div className="space-y-1 p-4">
          {(data?.excluded ?? []).length === 0 ? (
            <div className="text-[11.5px] text-muted">未发现控制类端口</div>
          ) : (data?.excluded ?? []).map((c) => (
            <div key={`${c.kernel}-${c.port}-${c.scheme}`} className="flex items-center gap-2 text-[11.5px] text-muted">
              <CircleSlash size={12} />
              <span>{LABEL[c.kernel] ?? c.kernel}</span>
              <span className="font-mono">{c.host}:{c.port}</span>
              <span className="truncate">{c.note || c.source}</span>
            </div>
          ))}
        </div>
      </Card>
    </div>
  )
}

/* ------------------------------------------------------------------ 局域网卡片 */
function LanCard({ e, busy, onOpen }: { e: LanEntry; busy: string | null; onOpen: () => void }) {
  // 四内核**同一套模板**（用户："HY2 的样式和其它内核不一致"）：卡片边框、标题行、
  // 两栏布局、说明文字一律相同；内核之间的差异只走"语义徽标 + 数据"，
  // 不再按 `kernel === 'hysteria2'` 换配色或加独占的一句话。
  const tun = e.tun ?? null
  const distributions = e.lan_distributions ?? []
  const controls = e.control_entries ?? []
  const proxyInbounds = e.proxy_inbounds ?? e.inbounds
  return (
    <div className="rounded-lg border border-line p-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <ProjectMark projectId={e.kernel} name={e.label} size="sm" />
        <span className="text-[12.5px] font-medium">{e.label}</span>
        {!e.installed
          ? <Badge tone="neutral">未安装</Badge>
          : e.lan_open
            ? <Badge tone="ok" dot>已对局域网开放</Badge>
            : <Badge tone="warn" dot>仅本机</Badge>}
        {tun?.present && <Badge tone="info">TUN 模式</Badge>}
        {e.installed && e.service?.present && (
          <span className="text-[10.5px] text-faint">{e.service.unit}</span>
        )}
      </div>

      {/* ---------------------------------------------- ① 局域网代理入口（有 URL） */}
      <div className="mt-2 flex items-center gap-1.5 text-[10.5px] font-medium text-muted">
        <Wifi size={11} /> 局域网代理入口
        <span className="font-normal text-faint">（socks5 / http，能填进设备的代理设置）</span>
      </div>
      <div className="mt-1 grid gap-1.5 text-[11px] sm:grid-cols-2">
        <div>
          <div className="text-[10.5px] text-faint">当前监听</div>
          {proxyInbounds.length === 0 ? (
            <div className="text-muted">没有代理端口（配置里没写 socks5 / http / mixed）</div>
          ) : proxyInbounds.map((i) => (
            <div key={`${i.scheme}-${i.listen}`} className="flex flex-wrap items-center gap-1.5">
              <Badge>{i.scheme}</Badge>
              <code className="font-mono text-[10.5px]">{i.listen}</code>
              <Badge tone={i.scope === 'loopback' ? 'neutral' : 'ok'}>
                {i.scope === 'loopback' ? '仅本机' : i.scope === 'wildcard' ? '全部网卡' : '局域网地址'}
              </Badge>
              {i.note && <span className="truncate text-[10px] text-faint">{i.note}</span>}
            </div>
          ))}
        </div>
        <div>
          <div className="text-[10.5px] text-faint">局域网设备填这个</div>
          {e.lan_urls.length === 0 ? (
            <div className="text-muted">还没对局域网开放
              {e.loopback_urls[0] && <span className="text-faint">（本机是 {e.loopback_urls[0]}）</span>}
            </div>
          ) : e.lan_urls.map((u) => (
            <div key={u} className="flex items-center gap-1.5">
              <code className="min-w-0 flex-1 truncate rounded bg-elevated px-1.5 py-0.5 font-mono text-[10.5px]">{u}</code>
              <Badge tone={e.lan_reachable[u] ? 'ok' : 'warn'}>
                {e.lan_reachable[u] ? '实测可连' : '未应答'}
              </Badge>
              <CopyButton text={u} label="复制" />
            </div>
          ))}
        </div>
      </div>

      {controls.length > 0 && (
        <div className="mt-1.5 text-[10.5px] text-faint">
          另有 {controls.length} 个非代理口（{Array.from(new Set(controls.map((c) => c.type))).join(' / ')}）：
          内核自己的透明代理/控制口，<b className="text-muted">不是</b>给设备填的入口。
        </div>
      )}

      {/* ---------------------------------------------- ② TUN / 透明代理（没有 URL） */}
      {tun?.present && (
        <div className="mt-2 rounded-md border border-line bg-elevated p-2">
          <div className="flex flex-wrap items-center gap-1.5 text-[10.5px] font-medium text-muted">
            <Network size={11} /> TUN / 透明代理
            <Badge tone="neutral">不是端口</Badge>
            <span className="font-normal text-faint">{tun.label}</span>
          </div>
          <div className="mt-1 space-y-0.5 text-[10.5px] leading-relaxed text-muted">
            <div>{tun.what}</div>
            <div>{tun.affects}</div>
            <div className="text-faint">{tun.note}</div>
          </div>
          <div className="mt-1 space-y-0.5">
            {tun.entries.map((t) => (
              <div key={`${t.origin}-${t.tag}-${t.source}`} className="flex flex-wrap items-center gap-1.5 text-[10px]">
                <Badge tone="neutral">TUN</Badge>
                {t.tag && <code className="font-mono text-[10px]">{t.tag}</code>}
                {t.address.length > 0 && (
                  <code className="font-mono text-[10px] text-faint">{t.address.join(', ')}</code>
                )}
                {t.auto_route != null && (
                  <span className="text-faint">auto_route={String(t.auto_route)}</span>
                )}
                {t.strict_route != null && (
                  <span className="text-faint">strict_route={String(t.strict_route)}</span>
                )}
                {t.mtu != null && <span className="text-faint">mtu={String(t.mtu)}</span>}
                <span className="truncate text-faint" title={t.source}>
                  {t.origin === 'distribution' ? '来自配置分发' : '来自内核配置'}：{t.source}
                </span>
              </div>
            ))}
          </div>
          {distributions.length > 0 && (
            <div className="mt-1.5 border-t border-line pt-1.5 text-[10px] leading-relaxed text-faint">
              <div>
                配置分发（{distributions[0].unit || '分发服务'} · 端口 {distributions[0].port || '?'}）有
                <b className="text-muted">两条链接</b>：
              </div>
              <div className="font-mono">{distributions[0].path} —— 节点+DNS+路由，不带入站</div>
              <div className="font-mono">{distributions[0].tun_path} —— 同上 + TUN 入站（手机/Windows 用这个）</div>
              <div>上面这两条是<b className="text-muted">配置链接</b>，不是代理地址，所以这里不给复制按钮（token 也只显示掩码）。</div>
            </div>
          )}
        </div>
      )}

      {e.notes.length > 0 && (
        <div className="mt-1 text-[10.5px] text-faint">{e.notes.join('；')}</div>
      )}

      {e.installed && !e.lan_open && (
        <div className="mt-1.5 flex flex-wrap items-center gap-2">
          <button className="btn-outline btn-sm" disabled={!!busy} onClick={onOpen}>
            {busy === 'lan-' + e.kernel ? <Spinner /> : <Wifi size={12} />} 开放到局域网
          </button>
          {e.action.needs_kernel_support && (
            <span className="tone-warn text-[10.5px]">
              需要内核侧补 <code className="font-mono">{e.action.capability}</code> 能力
            </span>
          )}
        </div>
      )}

      {e.lan_open && (
        <div className="tone-warn mt-1 text-[10px]">{e.warning}</div>
      )}
    </div>
  )
}
