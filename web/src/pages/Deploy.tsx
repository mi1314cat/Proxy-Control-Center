import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle, CheckCircle2, CircleSlash, Play, ShieldAlert, XCircle, RefreshCw,
} from 'lucide-react'
import clsx from 'clsx'
import { api, KERNELS, KERNEL_LABEL } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, Field, ProjectMark, Spinner, useToast } from '../components/ui'
import { KernelInstallPanel } from '../components/KernelInstall'
import { NodeRunPanel } from '../components/NodeRun'

/** 原生入口门控：后端判定「能不能点 + 为什么」，前端**只照着渲染**。
 *  以前这里只有一个灰按钮（`disabled={!k.available}`），用户看不到原因。 */
interface Gate {
  code: string
  label: string
  severity: 'ok' | 'warn' | 'block' | string
  clickable: boolean
  reason: string
  fix: string
}
interface KernelAvail {
  kernel: string
  available: boolean
  state?: string
  reason: string
  script: string
  install_dir: string
  source: string
  notes: string[]
  gate?: Gate
}
interface CertOpt {
  domain: string
  cert_path: string
  key_path: string
  issuer: string
  days_left: number | null
  sans: string[]
  usable: boolean
}
interface StatusResp {
  kernels: KernelAvail[]
  certs: CertOpt[]
  last_scan_at: number | null
  confirm_token: string
  role_gate?: Gate | null
}
interface Alloc { kernel: string; slot: string; port: number; proto: string }
interface PlanKernel {
  kernel: string; available: boolean; reason: string; script: string
  install_dir: string; port_start: number | null; port_end: number | null
  cert_mode: string; cert_path: string; cert_domain: string; notes: string[]
  node_name?: string
}
interface Plan {
  base_port: number; ok: boolean; reason: string
  cert: CertOpt | null; allocations: Alloc[]; warnings: string[]
  kernels: PlanKernel[]
}
/** HY2 建出来的默认节点（kctl server node create 的 payload 收敛后） */
interface RunNode {
  name: string; port: number | null; file: string; cert: string; key: string
  sni: string; cert_mode: string; cert_source: string; unit: string
  obfs: boolean; ech: boolean; hop: string; started: boolean; client_yaml: string
}
/** 下一步动作：后端给 method/path/body，前端只负责画按钮与发请求 */
interface NextStep {
  id: string; label: string; hint?: string
  method: 'POST' | 'GET'; path: string; body: Record<string, unknown>
}
interface RunResult {
  kernel: string; ok: boolean; stage: string; message: string
  exit_code: number | null; validation: { cmd?: string; ok?: boolean; detail?: string }
  duration: number; stdout_tail: string
  node?: RunNode | null
  next_steps?: NextStep[]
}

export default function Deploy() {
  const { role } = useStore()
  const { push } = useToast()
  const [status, setStatus] = useState<StatusResp | null>(null)
  const [loading, setLoading] = useState(true)
  const [basePort, setBasePort] = useState('31000')
  const [serverName, setServerName] = useState('')
  const [certDomain, setCertDomain] = useState('')
  const [kernels, setKernels] = useState<string[]>([...KERNELS])
  const [plan, setPlan] = useState<Plan | null>(null)
  const [planning, setPlanning] = useState(false)
  const [running, setRunning] = useState(false)
  const [results, setResults] = useState<RunResult[] | null>(null)
  /** 下一步动作的执行状态（每条按钮独立置灰，避免重复点） */
  const [stepBusy, setStepBusy] = useState<string>('')

  const load = useCallback(async () => {
    try {
      const s = await api.get<StatusResp>('/api/deploy/status')
      setStatus(s)
      const firstUsable = s.certs.find((c) => c.usable)
      if (firstUsable && !certDomain) setCertDomain(firstUsable.domain)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [push, certDomain])

  useEffect(() => { void load() }, [load])

  const isServer = role === 'server'
  /** 能点 = 后端说 clickable（缺省退回 available）；灰的时候一定有原因可显示。 */
  const canPick = useCallback((k: KernelAvail) => (k.gate ? k.gate.clickable : k.available),
    [])
  const available = useMemo(
    () => new Set((status?.kernels ?? []).filter((k) => canPick(k)).map((k) => k.kernel)),
    [status, canPick],
  )

  const doPlan = async () => {
    setPlanning(true)
    setResults(null)
    try {
      const r = await api.post<{ plan: Plan }>('/api/deploy/plan', {
        base_port: Number(basePort) || 0,
        server_name: serverName.trim(),
        kernels,
        cert_domain: certDomain || '',
        span: 400,
      })
      setPlan(r.plan)
      if (!r.plan.ok) push('err', r.plan.reason || '没有可执行的内核')
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setPlanning(false)
    }
  }

  const doRun = async () => {
    if (!plan) return
    const ok = confirm(
      `即将按计划调用 ${plan.kernels.filter((k) => k.available).length} 个原生全协议脚本，` +
      `会真实修改本机代理配置。\n\n基础端口：${plan.base_port}\n证书：${certDomain || '未选择'}\n\n` +
      `确认继续？`)
    if (!ok) return
    setRunning(true)
    try {
      const r = await api.post<{ results: RunResult[]; summary: any; used_certificates: any }>(
        '/api/deploy/run',
        {
          base_port: Number(basePort) || 0,
          server_name: serverName.trim(),
          kernels,
          cert_domain: certDomain || '',
          span: 400,
          confirm: status?.confirm_token ?? 'DEPLOY',
        })
      setResults(r.results)
      push(r.summary?.failed ? 'err' : 'ok',
        `执行完成：成功 ${r.summary?.ok ?? 0} / 跳过 ${r.summary?.skipped ?? 0} / 失败 ${r.summary?.failed ?? 0}`)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally {
      setRunning(false)
    }
  }

  /** 执行某个"下一步"动作（启动节点 / 放行端口）。
   *  method/path/body 全部由后端在 next_steps 里给出——前端不拼内核命令，
   *  这样"启动"永远是 kctl server node start，"放行"永远是 kctl firewall allow。 */
  const doStep = async (key: string, s: NextStep) => {
    setStepBusy(key)
    try {
      const r = await api.post<Record<string, unknown>>(s.path, s.body)
      const changed = (r as { changed?: boolean }).changed
      push('ok', `${s.label}：完成${changed === false ? '（本来就是这个状态）' : ''}`)
    } catch (e) {
      push('err', `${s.label}失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setStepBusy('')
    }
  }

  if (!isServer) {
    // 角色门控也要**写明原因**（不是一句"仅服务端可用"就完了）：
    // 后端在 /api/deploy/status 里给 role_gate，这里直接展示它的文案。
    const rg = status?.role_gate
    return (
      <Card>
        <CardHeader title="一键全协议部署" subtitle="仅服务端角色可用"
          icon={<ShieldAlert size={14} />} />
        <div className="space-y-1 p-4 text-[12.5px] leading-relaxed">
          <div className="text-muted">
            当前是客户端实例。一键部署与一键建节点都只在 Server（服务端角色）上执行。
          </div>
          {rg && (
            <div className="tone-warn tone-panel rounded-lg border px-2.5 py-1.5 text-[11.5px]">
              为什么点不了：{rg.reason}
              {rg.fix && <span className="text-faint"> · 怎么修：{rg.fix}</span>}
            </div>
          )}
        </div>
      </Card>
    )
  }

  if (loading) {
    return <div className="flex h-40 items-center justify-center gap-3 text-sm text-muted"><Spinner /> 检测原生入口…</div>
  }

  return (
    <div className="space-y-4">
      {/* 前置：内核与服务安装（缺内核时先在这里装） */}
      <KernelInstallPanel compact />

      {/* 一键建节点：填表 → 后台逐核建 → 只看"已完成"（不跳终端、不跳 /console） */}
      <NodeRunPanel />

      {/* 入口可用性 */}
      <Card>
        <CardHeader title="原生入口探测" subtitle="只调用各项目自己的全协议脚本，PCC 不生成配置"
          icon={<ShieldAlert size={14} />}
          right={<button className="btn-ghost btn-sm" onClick={() => void load()}>
            <RefreshCw size={13} /> 重新检测
          </button>} />
        <div className="grid gap-2 p-4 sm:grid-cols-2">
          {(status?.kernels ?? []).map((k) => {
            const gate = k.gate
            const pickable = canPick(k)
            const warn = gate?.severity === 'warn'
            return (
              <label key={k.kernel} className={clsx(
                'flex items-start gap-2.5 rounded-lg border p-2.5',
                pickable ? 'border-line cursor-pointer' : 'border-line/60',
                !pickable && 'bg-elevated/20')}
              title={pickable
                ? (warn ? `可探测，但有提醒：${gate?.reason ?? ''}` : '可探测')
                : `不能探测：${gate?.reason || k.reason}`}>
                <input type="checkbox" className="mt-1" disabled={!pickable}
                  checked={kernels.includes(k.kernel)}
                  onChange={() => setKernels((v) =>
                    v.includes(k.kernel) ? v.filter((x) => x !== k.kernel) : [...v, k.kernel])} />
                <ProjectMark projectId={k.kernel} name={KERNEL_LABEL[k.kernel]} size="sm" />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[12.5px] font-medium">{KERNEL_LABEL[k.kernel]}</span>
                    {/* 徽标直接说结论：可探测 / 可探测但有提醒 / 不能探测 + 具体原因 */}
                    {pickable
                      ? (warn
                        ? <Badge tone="warn">{gate?.label ?? '可探测（有提醒）'}</Badge>
                        : <Badge tone="ok">{gate?.label ?? '入口就绪'}</Badge>)
                      : <Badge tone="bad">{gate?.label ?? (k.state === 'not_installed'
                        ? '该内核未安装' : '入口缺失')}</Badge>}
                    {k.source === 'cache' && <Badge>源码缓存</Badge>}
                  </div>
                  <div className="mt-0.5 truncate font-mono text-[10px] text-muted">
                    {k.script || k.install_dir || '—'}
                  </div>
                  {/* 不能点的**具体**原因 + 怎么修（不再只是一个灰按钮） */}
                  {!pickable && (
                    <div className="tone-warn mt-1 space-y-0.5 text-[10.5px] leading-relaxed">
                      <div>为什么点不了：{gate?.reason || k.reason}</div>
                      {gate?.fix && <div className="text-faint">怎么修：{gate.fix}</div>}
                    </div>
                  )}
                  {pickable && warn && (
                    <div className="tone-warn mt-1 space-y-0.5 text-[10.5px] leading-relaxed">
                      <div>可以点，但要知道：{gate?.reason}</div>
                      {gate?.fix && <div className="text-faint">{gate.fix}</div>}
                    </div>
                  )}
                  {pickable && k.source === 'cache' && !warn && (
                    <div className="mt-1 text-[10.5px] leading-relaxed text-muted">
                      用源码缓存里的脚本（内核仓库不把入口脚本装进安装目录）
                    </div>
                  )}
                </div>
              </label>
            )
          })}
        </div>
      </Card>

      {/* 参数 */}
      <Card>
        <CardHeader title="部署参数" subtitle="只需一个基础端口 + 一张已有证书" />
        <div className="grid gap-3 p-4 sm:grid-cols-2">
          <Field label="基础端口" hint="其余端口由 PCC 自动规划（TCP/UDP 分别校验）">
            <input className="input" value={basePort} onChange={(e) => setBasePort(e.target.value)} />
          </Field>
          <Field label="服务器标识（节点名前缀）"
            hint="多台服务器用同一套脚本时，靠它区分节点名，避免同名互相覆盖。留空则用脚本默认值">
            <input className="input" value={serverName} placeholder="例如 hk1 / rn-us"
              onChange={(e) => setServerName(e.target.value)} maxLength={32} />
          </Field>
          <Field label="证书" hint="只列出扫描到的可用证书。不选证书时：HY2 用内核自签（每节点一张），其它内核跳过 TLS 类协议；PCC 自己不申请也不生成证书">
            <select className="input" value={certDomain} onChange={(e) => setCertDomain(e.target.value)}>
              <option value="">不使用已有证书（HY2 走内核自签）</option>
              {(status?.certs ?? []).filter((c) => c.usable).map((c) => (
                <option key={c.domain} value={c.domain}>
                  {c.domain} · {c.issuer?.slice(0, 24)} · 剩 {c.days_left ?? '?'} 天
                </option>
              ))}
            </select>
          </Field>
        </div>
        <div className="flex items-center gap-2 px-4 pb-4">
          <button className="btn-primary btn-sm" onClick={() => void doPlan()} disabled={planning || !kernels.length}>
            {planning ? <Spinner /> : <Play size={14} />} 生成部署计划（dry-run）
          </button>
          <span className="text-[11px] text-muted">dry-run 只计算端口与命令，不修改任何配置</span>
        </div>
      </Card>

      {/* 计划 */}
      {plan && (
        <Card>
          <CardHeader title="部署计划" subtitle={`基础端口 ${plan.base_port} · 可执行 ${plan.kernels.filter((k) => k.available).length} 个内核`} />
          <div className="space-y-3 p-4">
            {plan.warnings.length > 0 && (
              <div className="space-y-1">
                {plan.warnings.map((w, i) => (
                  <div key={i} className="tone-warn tone-panel flex items-start gap-1.5 rounded-lg border px-2.5 py-1.5 text-[11.5px]">
                    <AlertTriangle size={12} className="mt-0.5 shrink-0" /> {w}
                  </div>
                ))}
              </div>
            )}

            <div className="overflow-x-auto">
              <table className="table">
                <thead>
                  <tr><th>内核</th><th>槽位</th><th>端口</th><th>协议层</th></tr>
                </thead>
                <tbody>
                  {plan.allocations.map((a, i) => (
                    <tr key={i}>
                      <td>{KERNEL_LABEL[a.kernel] ?? a.kernel}</td>
                      <td className="font-mono text-[11px]">{a.slot}</td>
                      <td className="tabular-nums">{a.port}</td>
                      <td className="text-muted">{a.proto}</td>
                    </tr>
                  ))}
                  {plan.allocations.length === 0 && (
                    <tr><td colSpan={4} className="text-center text-muted">没有分配端口</td></tr>
                  )}
                </tbody>
              </table>
            </div>

            <div className="space-y-1.5">
              {plan.kernels.map((k) => (
                <div key={k.kernel} className="rounded-lg border border-line px-3 py-2">
                  <div className="flex items-center gap-2">
                    <span className="text-[12.5px] font-medium">{KERNEL_LABEL[k.kernel] ?? k.kernel}</span>
                    {k.available ? <Badge tone="ok">将执行</Badge> : <Badge tone="warn">跳过</Badge>}
                    {k.port_start && <span className="text-[10.5px] text-muted">端口 {k.port_start}-{k.port_end}</span>}
                    {k.node_name && <span className="text-[10.5px] text-muted">默认节点 {k.node_name}</span>}
                  </div>
                  <div className="mt-1 truncate font-mono text-[10px] text-muted">{k.script || k.reason}</div>
                  {k.notes.map((n, i) => (
                    <div key={i} className="mt-1 text-[10.5px] leading-relaxed text-muted">· {n}</div>
                  ))}
                </div>
              ))}
            </div>

            <div className="flex items-center gap-2">
              <button className="btn-primary btn-sm" onClick={() => void doRun()} disabled={running || !plan.ok}>
                {running ? <Spinner /> : <Play size={14} />} 确认执行
              </button>
              <span className="tone-warn text-[11px]">
                会真实修改本机代理配置；默认不覆盖已有节点
              </span>
            </div>
          </div>
        </Card>
      )}

      {/* 结果 */}
      {results && (
        <Card>
          <CardHeader title="执行结果" subtitle="逐内核独立记录，失败不影响已成功的内核" />
          <div className="space-y-1.5 p-4">
            {results.map((r) => (
              <div key={r.kernel} className={clsx(
                'rounded-lg border px-3 py-2',
                r.ok ? 'tone-ok tone-panel'
                  : r.stage === 'skipped' ? 'border-line'
                    : 'tone-danger tone-panel')}>
                <div className="flex items-center gap-2">
                  {r.ok ? <CheckCircle2 size={13} className="tone-ok" />
                    : r.stage === 'skipped' ? <CircleSlash size={13} className="text-muted" />
                      : <XCircle size={13} className="tone-danger" />}
                  <span className="text-[12.5px] font-medium">{KERNEL_LABEL[r.kernel] ?? r.kernel}</span>
                  <Badge tone={r.ok ? 'ok' : r.stage === 'skipped' ? 'neutral' : 'bad'}>{r.stage}</Badge>
                  <span className="ml-auto text-[10.5px] text-muted">{r.duration}s</span>
                </div>
                <div className="mt-0.5 text-[11.5px] text-muted">{r.message}</div>
                {r.node && (
                  <div className="mt-1.5 rounded-md border border-line/70 px-2 py-1.5">
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]">
                      <span className="font-mono">{r.node.name}</span>
                      <span className="text-muted">端口 {r.node.port ?? '?'}</span>
                      <span className="text-muted">证书 {r.node.cert_mode || '—'}</span>
                      {r.node.unit && <span className="font-mono text-[10px] text-muted">{r.node.unit}</span>}
                      <Badge tone={r.node.started ? 'ok' : 'neutral'}>
                        {r.node.started ? '已启动' : '未启动'}
                      </Badge>
                      {!r.node.ech && <Badge>无 ECH</Badge>}
                      {!r.node.obfs && <Badge>无混淆</Badge>}
                      {!r.node.hop && <Badge>无跳跃</Badge>}
                    </div>
                    <div className="mt-1 truncate font-mono text-[10px] text-muted">
                      {r.node.file || '—'}
                    </div>
                    {!!(r.next_steps ?? []).length && (
                      <div className="mt-1.5 flex flex-wrap items-center gap-2">
                        <span className="text-[10.5px] text-muted">下一步：</span>
                        {(r.next_steps ?? []).map((s) => (
                          <button key={s.id} className="btn-ghost btn-sm"
                            title={s.hint}
                            disabled={!!stepBusy}
                            onClick={() => void doStep(`${r.kernel}:${s.id}`, s)}>
                            {stepBusy === `${r.kernel}:${s.id}` ? <Spinner /> : <Play size={12} />}
                            {s.label}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}
                {r.validation?.cmd && (
                  <div className="mt-1 font-mono text-[10px] text-muted">
                    校验：{r.validation.cmd} → {String(r.validation.ok)}
                  </div>
                )}
                {r.stdout_tail && (
                  <pre className="mt-1 max-h-24 overflow-auto whitespace-pre-wrap break-all rounded code-block p-2 font-mono text-[10px] text-muted">
                    {r.stdout_tail}
                  </pre>
                )}
              </div>
            ))}
          </div>
        </Card>
      )}
    </div>
  )
}
