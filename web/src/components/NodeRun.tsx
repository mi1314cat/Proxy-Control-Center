import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle, CheckCircle2, CircleSlash, Layers, Play, RefreshCw, SlidersHorizontal, XCircle,
} from 'lucide-react'
import { api, KERNEL_LABEL, kernelFullName } from '../lib/api'
import { notifyNodesChanged } from '../lib/nodesChanged'
import { protocolsOf, type NodeSchemaDoc } from '../lib/nodeSchema'
import { useStore } from '../lib/store'
import {
  buildProtocolChoices, groupProtocolChoices, pickDefaultProtocol, protocolOptionLabel,
  protocolsToProbe,
} from '../lib/protocolChoices'
import { useProtocolSupport } from '../lib/protocolAvailability'
import { Badge, Card, CardHeader, Field, Help, Spinner, useToast } from './ui'
import { NodeSchemaForm, type NodeCreateResult } from './NodeSchemaForm'

/** 四核「一键建节点」：填一张有默认值的表 → 逐核创建 → 只看「已完成」。
 *
 *  表单字段与默认值全部来自后端 `GET /api/nodes/run/defaults`（前端不发明默认值，
 *  也不自己维护一份协议白名单）；预览来自 `POST /api/nodes/run/plan`（纯计算）。
 *
 *  文案口径：界面上只写**这一项是什么**；"为什么这么设计"这类解释一律放进标题旁
 *  的「?」里，不常驻。
 */

interface CertOption {
  domain: string
  sans: string[]
  cn?: string
  issuer: string
  days_left: number | null
  not_after?: string
  trusted_ca: boolean
  self_signed: boolean
  cert_path: string
  usable: boolean
}
interface BlockedCert { domain: string; cert_path: string; reason: string }

interface KernelMeta {
  label: string
  /** 左栏「预设」卡的**派发模式**枚举（`default` = 原生入口整组创建，不是协议 id）。
   *  只给预设卡与 `resolve_protocol` 用；右栏「自定义」不许拿它当协议清单。 */
  protocols: string[]
  /** 右栏「自定义」那张卡的**真协议 id 清单**（后端三级回落到内核
   *  capabilities / 动作清单 `node.create.machine`，都是既有真源，PCC 不另编）。 */
  node_protocols: string[]
  /** 默认组合（内核原生入口一次建出来的那一组） */
  combo: string[]
  entry: string
  why_default_only: string
}

interface Defaults {
  kernels: string[]
  prefix: string
  port_mode: 'auto' | 'fixed'
  fixed_port: number | null
  cert_mode: 'existing' | 'self'
  protocol: string
  certs: CertOption[]
  certs_blocked?: BlockedCert[]
  cert_domain?: string
  kernels_meta: Record<string, KernelMeta>
  port_modes: string[]
  cert_modes: string[]
  note: string
}

interface PlanKernel {
  kernel: string
  label?: string
  ok: boolean
  available?: boolean
  reason?: string
  protocol?: string
  node_name?: string
  port_start?: number | null
  port_end?: number | null
  entry?: string
  combo?: string[]
  notes?: string[]
}
interface Plan {
  ok: boolean
  reason?: string
  base_port?: number
  cert_domain?: string
  cert_cn?: string
  cert_mode?: string
  notes?: string[]
  warnings?: string[]
  kernels: PlanKernel[]
}

interface NextStep {
  id: string
  label: string
  hint?: string
  method?: string
  path?: string
  body?: Record<string, unknown>
  /** true = 没有可调接口，只是个「待办」提示（不画成按钮） */
  manual?: boolean
}

interface RunKernel {
  kernel: string
  label?: string
  ok: boolean
  available?: boolean
  reason?: string
  code?: string
  protocol: string
  node_name: string
  port_start?: number | null
  port_end?: number | null
  entry?: string
  combo?: string[]
  notes?: string[]
  state: 'pending' | 'running' | 'succeeded' | 'degraded' | 'failed' | 'skipped'
  progress: number
  message: string
  duration: number
  exit_code: number | null
  stdout_tail?: string
  validation?: { cmd?: string; ok?: boolean | null; detail?: string }
  nodes?: { name: string; protocol: string; port?: number | null }[]
  new_nodes?: { name: string; protocol: string; port?: number | null }[]
  node?: { name?: string; port?: number | null; unit?: string } | null
  next_steps?: NextStep[]
  log_lines?: number
}

interface NodeRun {
  run_id: string
  state: string
  summary: { ok: number; failed: number; skipped: number; degraded?: number;
    total: number; text: string }
  kernels: RunKernel[]
  notes?: string[]
  base_port?: number
}

const FALLBACK_META: KernelMeta = {
  label: '', protocols: ['default'], node_protocols: [], combo: [], entry: '',
  why_default_only: '',
}

/** 证书下拉里的一行：域名 · 到期 · CA 是否可信。 */
function certLine(c: CertOption): string {
  const days = c.days_left == null ? '到期未知' : (c.days_left < 0 ? '已过期' : `剩 ${c.days_left} 天`)
  return `${c.domain} · ${days} · ${c.trusted_ca ? 'CA 可信' : 'CA 未知'}`
}

export function NodeRunPanel() {
  const { push } = useToast()
  const { role, projects } = useStore()
  const currentRole: 'server' | 'client' = role === 'client' ? 'client' : 'server'
  const [def, setDef] = useState<Defaults | null>(null)
  const [loading, setLoading] = useState(true)
  const [kernels, setKernels] = useState<string[]>([])
  const [prefix, setPrefix] = useState('pcc')
  const [portMode, setPortMode] = useState<'auto' | 'fixed'>('auto')
  const [fixedPort, setFixedPort] = useState('')
  const [certMode, setCertMode] = useState<'existing' | 'self'>('self')
  const [certDomain, setCertDomain] = useState('')
  const [certHost, setCertHost] = useState('')
  const [certCn, setCertCn] = useState('')
  const [protocol, setProtocol] = useState('default')
  const [busy, setBusy] = useState(false)
  const [preview, setPreview] = useState<Plan | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [runId, setRunId] = useState('')
  const [run, setRun] = useState<NodeRun | null>(null)
  const [logs, setLogs] = useState<Record<string, string>>({})
  const [openLog, setOpenLog] = useState<Set<string>>(new Set())
  const [stepBusy, setStepBusy] = useState('')
  const finishedRef = useRef('')
  // 自定义建节点（单个节点）：字段表由内核自己报，PCC 不编字段
  const [customProject, setCustomProject] = useState('')
  const [customProto, setCustomProto] = useState('')
  const [customSchema, setCustomSchema] = useState<NodeSchemaDoc | null>(null)
  const [schemaBusy, setSchemaBusy] = useState(false)
  const [schemaError, setSchemaError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get<{ defaults: Defaults }>('/api/nodes/run/defaults')
      const d = r.defaults
      setDef(d)
      setKernels(d.kernels)
      setPrefix(d.prefix)
      setPortMode(d.port_mode)
      setFixedPort(d.fixed_port ? String(d.fixed_port) : '')
      setCertMode(d.cert_mode)
      const first = d.certs?.[0]
      setCertDomain(first?.domain ?? '')
      setCertHost(first?.domain ?? '')
      setCertCn('')
      setProtocol(d.protocol)
      setPreview(null)
    } catch (e) {
      push('err', `读取建节点默认值失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setLoading(false)
    }
  }, [push])

  useEffect(() => { void load() }, [load])

  /** 轮询进度：只更新本页状态。 */
  useEffect(() => {
    if (!runId || finishedRef.current === runId) return
    let stopped = false
    let timer: ReturnType<typeof setInterval> | null = null
    const tick = async () => {
      try {
        const s = await api.get<NodeRun>(`/api/nodes/run/${runId}`)
        if (stopped) return
        setRun(s)
        if (s.state !== 'running') {
          stopped = true
          finishedRef.current = runId
          if (timer) clearInterval(timer)
          push(s.summary.failed ? 'err' : 'ok', s.summary.text)
          // 一轮批量建节点 = 节点表变了：清点完成后再广播，让「① 装内核」卡上的
          // 「N 节点」与节点表同步（复验 §6.2，P3）。失败也广播，只是数字可能旧一点。
          void api.post('/api/hosts/local/scan')
            .catch(() => { /* 清点失败不影响本次结果 */ })
            .finally(() => notifyNodesChanged())
        }
      } catch { /* 瞬时错误继续轮询 */ }
    }
    void tick()
    timer = setInterval(() => { void tick() }, 1500)
    return () => { stopped = true; if (timer) clearInterval(timer) }
  }, [runId, push])

  // 自定义区的默认值：内核取第一个，协议取该内核声明列表里的第一个
  useEffect(() => {
    if (!def) return
    setCustomProject((prev) => prev || def.kernels[0] || '')
  }, [def])

  /** 自定义区真正在用的内核：state 为空时**渲染时**也回落到第一个内核。
   *
   *  为什么要有这一个：`<select value="">` 没有空选项时，浏览器会把第一项
   *  （Xray）画成"已选中"，而 state 还是 `''` → 协议变成空文本框、
   *  「读取字段表」灰着且没有原因（用户视角走查 P1-3：看着选了 Xray，其实没选）。
   *  取值与显示必须同一个真源，所以下拉、字段表、请求全部用 `activeProject`。 */
  const activeProject = customProject || def?.kernels[0] || ''

  const customFromKernel = useMemo(() => protocolsOf(customSchema), [customSchema])
  const customBase = useMemo(() => {
    // 读了字段表就以内核的协议清单为准（`proto` 字段的 values / 顶层 protocols）；
    // 还没读时用后端 `node_protocols`（真协议 id 清单，三级回落到内核 capabilities / 动作清单）。
    // ⚠ 别用 `protocols`：那是左栏「预设」卡的**派发模式**（default = 整组创建），
    //   过滤掉 'default' 后一定为空 → 下拉被清空 → 掉回手输协议 id（2026-12-14 P0）。
    const base = customFromKernel.length
      ? customFromKernel
      : (def?.kernels_meta[activeProject]?.node_protocols ?? [])
    return base.filter((p) => p !== 'default')
  }, [def, activeProject, customFromKernel])
  const probeProtos = useMemo(
    () => protocolsToProbe(
      projects.find((p) => p.id === activeProject)?.roles?.[currentRole]?.protocols ?? [],
      [...customBase, ...customFromKernel]),
    [projects, activeProject, currentRole, customBase, customFromKernel])
  const customProtoSupport = useProtocolSupport(activeProject, probeProtos, Boolean(def))
  // 协议下拉 = 项目清单 + 内核字段表 + 动作枚举（项目清单补齐 Sing-box 的 11 个协议）。
  const customProtoChoices = useMemo(() => buildProtocolChoices({
    projectProtocols: projects.find((p) => p.id === activeProject)?.roles?.[currentRole]?.protocols ?? [],
    actionValues: customBase,
    schemaProtocols: customFromKernel,
    explicit: customProto,
    support: customProtoSupport,
  }), [projects, activeProject, currentRole, customBase, customFromKernel, customProto,
    customProtoSupport])
  const customProtoGroups = useMemo(
    () => groupProtocolChoices(customProtoChoices), [customProtoChoices])
  const customProtoOptions = useMemo(
    () => customProtoChoices.map((c) => c.value), [customProtoChoices])

  useEffect(() => {
    setCustomProto((prev) => {
      const current = customProtoChoices.find((c) => c.value === prev)
      if (current && current.supported !== false) return prev
      return pickDefaultProtocol(customProtoChoices, prev) || prev
    })
  }, [customProtoChoices])

  // 换内核/换协议：上一份字段表立刻作废（不能拿 A 协议的字段去建 B 协议的节点）
  useEffect(() => {
    setCustomSchema(null)
    setSchemaError('')
  }, [activeProject, customProto])

  const loadSchema = async () => {
    if (!activeProject) {
      setSchemaError('先选一个内核，再读字段表')
      return
    }
    const proto = customProto.trim()
    if (!proto) {
      // 只有"内核一条协议清单都没登记"时才会走到这里（正常情况上面就是下拉）；
      // 不"无故灰掉"：点得动，并当场说清为什么、能怎么办。
      const label = KERNEL_LABEL[activeProject] ?? activeProject
      setSchemaError(`还没填协议 id：「${label}」既没报 capabilities 协议、`
        + `动作清单里也没有它的协议枚举；填一个（例如 vless）再读字段表。`)
      return
    }
    setSchemaBusy(true)
    setSchemaError('')
    try {
      // 手动点「读取字段表」就强制重探：装完/升级完 kctl 立刻能看到真实字段表
      const doc = await api.get<NodeSchemaDoc>(
        `/api/node-schema?project=${encodeURIComponent(activeProject)}`
        + `&proto=${encodeURIComponent(proto)}&refresh=1`)
      setCustomSchema(doc)
    } catch (e) {
      setCustomSchema(null)
      const msg = e instanceof Error ? e.message : String(e)
      setSchemaError(msg)
      push('err', `读取字段表失败：${msg}`)
    } finally {
      setSchemaBusy(false)
    }
  }

  const toggleKernel = (k: string) => {
    setKernels((v) => (v.includes(k) ? v.filter((x) => x !== k) : [...v, k]))
  }

  /** 提交给后端的那一份参数（预览与创建共用，避免两处不一致）。 */
  const body = useMemo(() => ({
    kernels,
    prefix: prefix.trim() || 'pcc',
    port_mode: portMode,
    fixed_port: portMode === 'fixed' ? Number(fixedPort) || 0 : null,
    cert_mode: certMode,
    cert_domain: certMode === 'existing' ? (certHost || certDomain) : '',
    cert_cn: certMode === 'self' ? certCn.trim() : '',
    protocol,
  }), [kernels, prefix, portMode, fixedPort, certMode, certHost, certDomain, certCn, protocol])

  const selectedCert = (def?.certs ?? []).find((c) => c.domain === certDomain) ?? null
  const hosts = selectedCert?.sans?.length ? selectedCert.sans : (selectedCert ? [selectedCert.domain] : [])

  const doPreview = async () => {
    setPreviewing(true)
    try {
      const r = await api.post<{ plan: Plan }>('/api/nodes/run/plan', body)
      setPreview(r.plan)
    } catch (e) {
      push('err', `预览失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setPreviewing(false)
    }
  }

  const start = async () => {
    if (!kernels.length) { push('err', '至少选一个内核'); return }
    if (certMode === 'existing' && !certDomain) {
      push('err', '选了「用已有证书」，就要选具体是哪一张证书'); return
    }
    setBusy(true)
    setRun(null)
    setLogs({})
    setOpenLog(new Set())
    finishedRef.current = ''
    try {
      const r = await api.post<{ run_id: string; run: NodeRun }>('/api/nodes/run', body)
      setRunId(r.run_id)
      setRun(r.run)
    } catch (e) {
      push('err', `启动失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  const retry = async (kernel: string) => {
    setBusy(true)
    try {
      const r = await api.post<{ run_id: string; run: NodeRun }>(
        '/api/nodes/run', { ...body, kernels: [kernel] })
      setRunId(r.run_id)
      setRun(r.run)
      finishedRef.current = ''
    } catch (e) {
      push('err', `重试失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  const toggleLog = async (kernel: string) => {
    const next = new Set(openLog)
    if (next.has(kernel)) next.delete(kernel)
    else {
      next.add(kernel)
      if (!logs[kernel] && runId) {
        try {
          const r = await api.get<{ log: string }>(
            `/api/nodes/run/${runId}/log?kernel=${encodeURIComponent(kernel)}`)
          setLogs((prev) => ({ ...prev, [kernel]: r.log || '（没有输出）' }))
        } catch (e) {
          setLogs((prev) => ({ ...prev, [kernel]:
            `读取日志失败：${e instanceof Error ? e.message : String(e)}` }))
        }
      }
    }
    setOpenLog(next)
  }

  /** 下一步（启动 / 放行端口）：由后端给出 method/path/body，前端不拼内核命令。 */
  const doStep = async (key: string, s: NextStep) => {
    if (s.manual || !s.path) return
    setStepBusy(key)
    try {
      await api.post<Record<string, unknown>>(s.path, s.body ?? {})
      push('ok', `${s.label}：完成`)
    } catch (e) {
      push('err', `${s.label}失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setStepBusy('')
    }
  }

  if (loading || !def) {
    return (
      <Card>
        <CardHeader title="一键建节点" subtitle="读取默认值…" />
        <div className="flex h-20 items-center justify-center gap-2 text-[12.5px] text-muted">
          <Spinner /> 读取表单默认值…
        </div>
      </Card>
    )
  }

  const meta = (k: string): KernelMeta => def.kernels_meta[k] ?? FALLBACK_META
  /** 协议下拉：只显示**所选内核都接受**的协议（默认组合永远在） */
  const protoOptions = (() => {
    const sets = kernels.map((k) => new Set(meta(k).protocols))
    const common = (def.kernels_meta[def.kernels[0]]?.protocols ?? ['default'])
      .filter((p) => sets.every((s) => s.has(p)))
    const out = new Set<string>(['default', ...common])
    return Array.from(out)
  })()
  const singleKernel = kernels.length === 1 ? kernels[0] : ''
  const blocked = def.certs_blocked ?? []
  /** 预览里每核的可执行状态：勾选时就地显示「不可用 + 原因」 */
  const planOf = (k: string) => preview?.kernels.find((x) => x.kernel === k) ?? null
  const running = run?.state === 'running'

  return (
    <div className="space-y-3">
      {/* 建节点有两条路，一左一右分开摆，标题先把区别写死：
          左「预设」= 一次建一组（每个勾选的内核各一套默认组合）；
          右「自定义」= 按内核自报的字段表建一个。 */}
      <div className="grid items-start gap-3 xl:grid-cols-2">
        <Card className="flex h-full flex-col">
          <CardHeader
            title="预设（一键）：一次建一组"
            subtitle="勾几个内核，就各建一套默认组合"
            icon={<Layers size={13} />}
            help={{
              name: '预设建节点',
              what: '按下面这张表的参数，为每个勾选的内核各创建一套默认协议节点；逐个执行，每个内核一行结果，成功会给出节点名与端口。',
              when: '只想给一个内核建一个特殊配置的节点，用右边的「自定义」。',
              risk: '会写入内核自己的配置文件；建完不会自动启动，也不会自动放行端口。',
            }}
            right={
              <button className="btn-ghost btn-sm" onClick={() => void load()} disabled={busy}>
                <RefreshCw size={12} /> 重置默认值
              </button>
            }
          />

          {/* 表单：每项都有默认值，不改也能跑 */}
          <div className="space-y-3 px-4 py-3">
          <Field label={<>为哪些内核建节点
            <Help name="内核选择" what="勾选的内核这次各建一套默认节点；未勾选的不动。四个内核全选就是四套。" /></>}>
            <div className="flex flex-wrap gap-x-4 gap-y-1.5">
              {def.kernels.map((k) => {
                const p = planOf(k)
                const blockedHere = p && (p.available === false || (!p.ok && p.reason))
                return (
                  <label key={k} className="flex cursor-pointer items-center gap-1.5 text-[12.5px]">
                    <input type="checkbox" checked={kernels.includes(k)}
                      onChange={() => toggleKernel(k)} />
                    <span title={k === 'hysteria2' ? kernelFullName(k) : KERNEL_LABEL[k]}>
                      {KERNEL_LABEL[k] ?? k}
                    </span>
                    {blockedHere && (
                      <span className="text-[11px] text-warn" title={p?.reason || ''}>不可用</span>
                    )}
                  </label>
                )
              })}
            </div>
          </Field>

          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={<>节点名前缀
              <Help name="节点名前缀" what="节点名的前缀，用来区分不同机器上的节点；后缀由各内核按自己的命名规则拼接。" /></>}>
              <input className="input" value={prefix} maxLength={32}
                onChange={(e) => setPrefix(e.target.value)} placeholder="pcc" />
            </Field>

            <Field label={<>端口
              <Help name="端口" what="自动：由各内核挑空闲端口；指定：从填的这个端口开始向下规划。" /></>}>
              <div className="flex flex-wrap items-center gap-3">
                <label className="flex items-center gap-1.5 text-[12.5px]">
                  <input type="radio" name="nr-port" checked={portMode === 'auto'}
                    onChange={() => setPortMode('auto')} /> 自动挑空闲
                </label>
                <label className="flex items-center gap-1.5 text-[12.5px]">
                  <input type="radio" name="nr-port" checked={portMode === 'fixed'}
                    onChange={() => setPortMode('fixed')} /> 指定
                </label>
                {portMode === 'fixed' && (
                  <input className="input w-24" value={fixedPort} inputMode="numeric"
                    placeholder="30000"
                    onChange={(e) => setFixedPort(e.target.value.replace(/\D/g, ''))} />
                )}
              </div>
            </Field>

            <Field label={<>证书来源
              <Help name="证书来源"
                what="已有证书：复用本机扫描到的可信证书，不修改原件；自签：由内核自己签发。"
                when="对外提供 TLS 类协议时不要用自签，客户端会校验失败。" /></>}>
              <div className="flex flex-wrap items-center gap-3">
                <label className="flex items-center gap-1.5 text-[12.5px]">
                  <input type="radio" name="nr-cert" checked={certMode === 'existing'}
                    onChange={() => setCertMode('existing')} /> 已有证书
                  {def.certs.length === 0 && <span className="text-faint">（本机没有可用证书）</span>}
                </label>
                <label className="flex items-center gap-1.5 text-[12.5px]">
                  <input type="radio" name="nr-cert" checked={certMode === 'self'}
                    onChange={() => setCertMode('self')} /> 自签
                </label>
              </div>
            </Field>

            <Field label={<>协议
              <Help name="协议" what="默认组合 = 内核原生入口一次建出来的那一组协议；只有 Hysteria2 能选单一协议。"
                when="其它三个内核的原生入口不接受协议参数，选了也会被忽略。" /></>}>
              <select className="input" value={protocol}
                onChange={(e) => setProtocol(e.target.value)}>
                {protoOptions.map((p) => (
                  <option key={p} value={p}>
                    {p === 'default' ? '默认组合（推荐）' : p}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          {/* 证书：先选证书，再选用哪个域名（多 SAN 时可换） */}
          {certMode === 'existing' ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={<>证书
                <Help name="证书" what="下拉里是本机扫描到、且 PCC 有权限读取的证书；每行给出域名、剩余天数与 CA 是否可信。"
                  when="标灰的证书本机存在但 PCC 读不到（属主/权限），要在服务器上调整权限后才能用。" /></>}>
                <select className="input" value={certDomain}
                  onChange={(e) => {
                    const d = e.target.value
                    setCertDomain(d)
                    const c = def.certs.find((x) => x.domain === d)
                    setCertHost(c?.sans?.[0] ?? d)
                  }}>
                  <option value="">— 选择证书 —</option>
                  {def.certs.map((c) => (
                    <option key={c.domain} value={c.domain}>{certLine(c)}</option>
                  ))}
                  {blocked.map((b) => (
                    <option key={`b:${b.domain}:${b.cert_path}`} value="" disabled>
                      {b.domain || b.cert_path} · 不可用：{b.reason}
                    </option>
                  ))}
                </select>
              </Field>

              <Field label={<>对外域名
                <Help name="对外域名" what="这张证书覆盖的域名。多 SAN 证书可以选其中任意一个作为本节点对外使用的域名（SNI）。" /></>}>
                <select className="input" value={certHost} disabled={!hosts.length}
                  onChange={(e) => setCertHost(e.target.value)}>
                  {!hosts.length && <option value="">先选上面的证书</option>}
                  {hosts.map((h) => <option key={h} value={h}>{h}</option>)}
                </select>
              </Field>
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={<>自签域名 / CN
                <Help name="自签域名 / CN" what="自签证书里的域名。留空则由内核用它自己的默认伪装域名。"
                  when="只有 Hysteria2 的自签接受外部域名；其它三个内核自签时用它们各自的默认值。" /></>}>
                <input className="input" value={certCn} maxLength={253}
                  placeholder="留空用内核默认（如 bing.com）"
                  onChange={(e) => setCertCn(e.target.value.trim())} />
              </Field>
            </div>
          )}

          {singleKernel && (
            <div className="text-[11px] leading-relaxed text-muted">
              <b className="text-ink">{KERNEL_LABEL[singleKernel] ?? singleKernel}</b>
              {' '}默认组合：{meta(singleKernel).combo.join('、') || '—'}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <button className="btn-primary btn-sm" onClick={() => void start()}
              disabled={busy || !kernels.length || running}>
              {busy || running ? <Spinner /> : <Play size={13} />}
              {running ? ' 创建中…' : ' 一键创建'}
            </button>
            <button className="btn-outline btn-sm" onClick={() => void doPreview()}
              disabled={previewing || !kernels.length}>
              {previewing ? <Spinner /> : null} 预览（不改任何东西）
            </button>
          </div>
          {/* data-keep：这是"点下去到底会做什么"的关键告知，必须当场看见，不能收进「?」 */}
          <div data-keep className="text-[11px] leading-relaxed text-faint">
            这一步会**建节点**；Hysteria2 建完由 PCC 调用内核自己的启动命令并设为开机自启，
            随后回读实例的真实状态（启动失败会在结果里写明原因）。其余三个内核跑的是各自的
            原生全协议入口，启动与端口放行以内核输出为准；本机没有主机防火墙时只做如实说明，
            不会假装执行放行。
          </div>

          {/* 预览：端口 / 节点名 / 协议 / 每核入口 */}
          {preview && (
            <div className="rounded-lg border border-line">
              <div className="flex flex-wrap items-center gap-2 border-b border-line px-3 py-2 text-[11.5px]">
                <b className="text-ink">预览</b>
                <span className="text-muted">
                  基础端口 {preview.base_port ?? '—'}
                  {' · '}证书 {preview.cert_domain || preview.cert_cn || '自签（内核默认域名）'}
                </span>
                <button className="btn-ghost btn-sm ml-auto" onClick={() => setPreview(null)}>收起</button>
              </div>
              <div className="overflow-x-auto px-3 py-2">
                <table className="table text-[11.5px]">
                  <thead>
                    <tr><th>内核</th><th>协议</th><th>节点名</th><th>端口</th><th>结论</th></tr>
                  </thead>
                  <tbody>
                    {preview.kernels.map((k) => (
                      <tr key={k.kernel}>
                        <td>{KERNEL_LABEL[k.kernel] ?? k.kernel}</td>
                        <td className="font-mono">{k.protocol || '—'}</td>
                        <td className="font-mono">{k.node_name || '—'}</td>
                        <td className="tabular-nums">{k.port_start
                          ? (k.port_end && k.port_end !== k.port_start
                            ? `${k.port_start}-${k.port_end}` : k.port_start)
                          : '—'}</td>
                        <td className={clsx(k.ok ? 'text-ok' : 'text-warn')}>
                          {k.ok ? '可执行' : (k.reason || '不可执行')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {!!(preview.warnings ?? []).length && (
                <div className="space-y-0.5 border-t border-line px-3 py-2">
                  {(preview.warnings ?? []).map((w, i) => (
                    <div key={i} className="text-[10.5px] leading-relaxed text-warn">· {w}</div>
                  ))}
                </div>
              )}
            </div>
          )}
          </div>
        </Card>

        {/* 自定义建节点：按内核自报的字段表建**一个**节点（左边那栏管"一组"）。 */}
        <Card className="flex h-full flex-col">
          <CardHeader
            title="自定义：按字段建一个"
            subtitle="字段表由内核自报，逐项填一个节点"
            icon={<SlidersHorizontal size={13} />}
            help={{
              name: '自定义建节点',
              what: '选内核与协议，按内核自己报出来的字段表填一张表，只建一个节点。字段、枚举与默认值全部来自内核。',
              when: '要一次给多个内核各建一套默认组合，用左边的「预设」。',
            }}
          />
          <div className="space-y-3 px-4 py-3">
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="内核">
                <select className="input" value={activeProject}
                  onChange={(e) => setCustomProject(e.target.value)}>
                  {def.kernels.map((k) => (
                    <option key={k} value={k}>{KERNEL_LABEL[k] ?? k}</option>
                  ))}
                </select>
              </Field>
              <Field label={<>协议
                <Help name="协议"
                  what="协议 id 由内核的建节点入口定义（例如 vless / trojan / vless-ws）；下面只列内核声明的几个。"
                  when="字段表、枚举与默认值全部来自内核；内核没实现字段表时这里会如实显示原因，而不是画一张空表。" /></>}>
                {customProtoChoices.length > 0 ? (
                  <select className="input" value={customProto}
                    onChange={(e) => setCustomProto(e.target.value)}>
                    {customProtoGroups.map((g) => (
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
                  <input className="input" value={customProto} placeholder="输入协议 id（例如 vless）"
                    onChange={(e) => setCustomProto(e.target.value.trim())} />
                )}
              </Field>
            </div>

            {customProtoOptions.length === 0 && (
              <div className="text-[10.5px] leading-relaxed text-faint">
                {KERNEL_LABEL[activeProject] ?? activeProject} 没有登记协议清单
                （内核 capabilities 与动作清单里都没有）：这里只能手填协议 id，
                内核会原样接收，填错它会拒绝并说明原因。
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2">
              <button className="btn-outline btn-sm" onClick={() => void loadSchema()}
                disabled={schemaBusy}>
                {schemaBusy ? <Spinner /> : null} 读取字段表
              </button>
            </div>

            {schemaError && (
              <div className="flex items-start gap-1.5 rounded-lg border border-line tone-danger px-3 py-2 text-[11.5px] leading-relaxed">
                <AlertTriangle size={12} className="mt-0.5 shrink-0" />
                <span>{schemaError}</span>
              </div>
            )}

            {customSchema && customSchema.supported && (
              <NodeSchemaForm project={activeProject} proto={customProto}
                schema={customSchema}
                onCreated={(res: NodeCreateResult) => {
                  push('ok', `已创建 ${res.node || '节点'}${res.port ? ` · 端口 ${res.port}` : ''}`)
                }} />
            )}

            {customSchema && !customSchema.supported && (
              <div className="flex items-start gap-1.5 rounded-lg border border-line px-3 py-2 text-[11.5px] leading-relaxed text-muted">
                <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
                <span>
                  {KERNEL_LABEL[activeProject] ?? activeProject} 的 kctl 没有给出
                  {' '}{customProto} 的字段表，所以这里不能自定义：{customSchema.reason || '内核没有说明原因'}
                </span>
              </div>
            )}
          </div>
        </Card>
      </div>

      {/* 汇总 + 每核一行：两条路写的是同一批内核配置，结果统一在底部一行一行给 */}
      {run && (
        <Card className="overflow-hidden">
          <div className={clsx('flex flex-wrap items-center gap-2 border-b border-line px-4 py-2.5',
            run.state === 'running' ? 'bg-accent-soft/20'
              : run.summary.failed ? 'bg-danger-soft/20'
                : run.summary.degraded ? 'bg-warn-soft/20' : 'bg-ok-soft/30')}>
            {run.state === 'running' ? <Spinner />
              : run.summary.failed ? <XCircle size={14} className="text-danger" />
                : run.summary.degraded ? <AlertTriangle size={14} className="text-warn" />
                  : <CheckCircle2 size={14} className="text-ok" />}
            <b className="text-ink">{run.summary.text}</b>
            {run.base_port ? (
              <span className="ml-auto text-[11px] text-muted">基础端口 {run.base_port}</span>
            ) : null}
          </div>
          {!!(run.notes ?? []).length && (
            <div className="space-y-0.5 border-b border-line px-4 py-2">
              {(run.notes ?? []).map((n, i) => (
                <div key={i} className="text-[10.5px] leading-relaxed text-muted">· {n}</div>
              ))}
            </div>
          )}
          <div className="divide-y divide-line">
            {run.kernels.map((k) => {
              const st = k.state
              const runningOne = st === 'running' || st === 'pending'
              return (
                <div key={k.kernel} className="px-4 py-2.5">
                  <div className="flex flex-wrap items-center gap-2 text-[12px]">
                    <span className="font-medium">{KERNEL_LABEL[k.kernel] ?? k.kernel}</span>
                    {st === 'pending' && <Badge tone="neutral">未开始</Badge>}
                    {st === 'running' && (
                      <span className="inline-flex items-center gap-1 text-accent">
                        <Spinner /> 创建中
                      </span>
                    )}
                    {st === 'succeeded' && (
                      <span className="inline-flex items-center gap-1 tone-ok">
                        <CheckCircle2 size={12} /> 成功
                      </span>
                    )}
                    {st === 'degraded' && (
                      <span className="inline-flex items-center gap-1 tone-warn">
                        <AlertTriangle size={12} /> 降级（0 新增）
                      </span>
                    )}
                    {st === 'failed' && (
                      <span className="inline-flex items-center gap-1 tone-danger">
                        <XCircle size={12} /> 失败
                      </span>
                    )}
                    {st === 'skipped' && (
                      <span className="inline-flex items-center gap-1 text-muted">
                        <CircleSlash size={12} /> 跳过
                      </span>
                    )}
                    {k.duration > 0 && <span className="text-faint">· {k.duration}s</span>}
                    <span className="min-w-0 flex-1 truncate text-muted" title={k.message}>
                      {k.message}
                    </span>
                  </div>

                  {/* 成功：节点名 + 端口 + 协议（内核自己报的，PCC 不猜） */}
                  {st === 'succeeded' && (k.new_nodes?.length ?? 0) > 0 && (
                    <div className="mt-1 flex flex-wrap gap-1.5">
                      {(k.new_nodes ?? []).slice(0, 8).map((n, i) => (
                        <span key={i}
                          className="rounded border border-line px-1.5 py-0.5 font-mono text-[10.5px]">
                          {n.name} · {n.port ?? '?'} · {n.protocol || '—'}
                        </span>
                      ))}
                      {(k.new_nodes?.length ?? 0) > 8 && (
                        <span className="text-[10.5px] text-faint">
                          +{(k.new_nodes?.length ?? 0) - 8} 个
                        </span>
                      )}
                    </div>
                  )}

                  {runningOne && (
                    <div className="mt-1 flex items-center gap-2">
                      <div className="h-1.5 w-32 overflow-hidden rounded-full bg-line">
                        <div className="h-full bg-accent transition-all"
                          style={{ width: `${Math.max(3, k.progress)}%` }} />
                      </div>
                      <span className="text-[10px] text-faint">{k.progress}%</span>
                    </div>
                  )}

                  {!!(k.notes ?? []).length && (
                    <div className="mt-1 space-y-0.5">
                      {(k.notes ?? []).map((n, i) => (
                        <div key={i} className="text-[10.5px] leading-relaxed text-muted">· {n}</div>
                      ))}
                    </div>
                  )}

                  {/* 下一步：启动 / 待放行（不自动做） */}
                  {st === 'succeeded' && !!(k.next_steps ?? []).length && (
                    <div className="mt-1.5 flex flex-wrap items-center gap-2">
                      <span className="text-[10.5px] text-muted">下一步：</span>
                      {(k.next_steps ?? []).map((s) => (
                        s.manual ? (
                          <span key={s.id} className="text-[10.5px] text-muted"
                            title={s.hint}>◇ {s.label}</span>
                        ) : (
                          <button key={s.id} className="btn-ghost btn-sm" title={s.hint}
                            disabled={!!stepBusy}
                            onClick={() => void doStep(`${k.kernel}:${s.id}`, s)}>
                            {stepBusy === `${k.kernel}:${s.id}` ? <Spinner /> : <Play size={11} />}
                            {s.label}
                          </button>
                        )
                      ))}
                    </div>
                  )}

                  {(st === 'failed' || st === 'skipped') && (
                    <div className="mt-1 flex flex-wrap items-center gap-1.5">
                      <button className="btn-ghost btn-sm" disabled={busy}
                        onClick={() => void retry(k.kernel)}>
                        <RefreshCw size={11} /> 重试
                      </button>
                      <button className="btn-ghost btn-sm" onClick={() => void toggleLog(k.kernel)}>
                        {openLog.has(k.kernel) ? '收起日志' : '展开日志'}
                      </button>
                    </div>
                  )}
                  {st === 'succeeded' && (
                    <button className="btn-ghost btn-sm mt-1" onClick={() => void toggleLog(k.kernel)}>
                      {openLog.has(k.kernel) ? '收起日志' : '展开日志'}
                    </button>
                  )}
                  {openLog.has(k.kernel) && (
                    <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-line bg-elevated/40 p-2 font-mono text-[10px] leading-relaxed text-muted">
                      {logs[k.kernel] ?? '读取中…'}
                    </pre>
                  )}
                  {k.validation?.cmd && (
                    <div className="mt-1 truncate font-mono text-[10px] text-muted">
                      校验：{k.validation.cmd} → {String(k.validation.ok)}
                    </div>
                  )}
                  {runningOne && k.stdout_tail && (
                    <pre className="mt-1 max-h-24 overflow-auto whitespace-pre-wrap break-all rounded code-block p-2 font-mono text-[10px] text-muted">
                      {k.stdout_tail}
                    </pre>
                  )}
                </div>
              )
            })}
          </div>
        </Card>
      )}

      {!run && (
        <div className="flex items-start gap-1.5 rounded-xl border border-line px-4 py-2.5 text-[10.5px] leading-relaxed text-faint">
          <AlertTriangle size={11} className="mt-0.5 shrink-0" />
          建节点调用各内核自己的入口脚本，PCC 不生成配置文件、不改证书、不开端口、不启服务。
        </div>
      )}
    </div>
  )
}

export default NodeRunPanel
