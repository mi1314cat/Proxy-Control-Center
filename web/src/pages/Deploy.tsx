import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle, CheckCircle2, CircleSlash, Play, ShieldAlert, XCircle, RefreshCw,
} from 'lucide-react'
import clsx from 'clsx'
import { api, KERNELS, KERNEL_LABEL } from '../lib/api'
import { useStore } from '../lib/store'
import { Badge, Card, CardHeader, Field, ProjectMark, Spinner, useToast } from '../components/ui'
import { KernelInstallPanel } from '../components/KernelInstall'

interface KernelAvail {
  kernel: string
  available: boolean
  state?: string
  reason: string
  script: string
  install_dir: string
  source: string
  notes: string[]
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
}
interface Alloc { kernel: string; slot: string; port: number; proto: string }
interface PlanKernel {
  kernel: string; available: boolean; reason: string; script: string
  install_dir: string; port_start: number | null; port_end: number | null
  cert_mode: string; cert_path: string; cert_domain: string; notes: string[]
}
interface Plan {
  base_port: number; ok: boolean; reason: string
  cert: CertOpt | null; allocations: Alloc[]; warnings: string[]
  kernels: PlanKernel[]
}
interface RunResult {
  kernel: string; ok: boolean; stage: string; message: string
  exit_code: number | null; validation: { cmd?: string; ok?: boolean; detail?: string }
  duration: number; stdout_tail: string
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
  const available = useMemo(
    () => new Set((status?.kernels ?? []).filter((k) => k.available).map((k) => k.kernel)),
    [status],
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

  if (!isServer) {
    return (
      <Card>
        <CardHeader title="一键全协议部署" subtitle="仅服务端角色可用" />
        <div className="p-4 text-[12.5px] text-muted">
          当前是客户端实例。一键部署只在 Server（RN）上执行。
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

      {/* 入口可用性 */}
      <Card>
        <CardHeader title="原生入口探测" subtitle="只调用各项目自己的全协议脚本，PCC 不生成配置"
          icon={<ShieldAlert size={14} />}
          right={<button className="btn-ghost btn-sm" onClick={() => void load()}>
            <RefreshCw size={13} /> 重新检测
          </button>} />
        <div className="grid gap-2 p-4 sm:grid-cols-2">
          {(status?.kernels ?? []).map((k) => (
            <label key={k.kernel} className={clsx(
              'flex cursor-pointer items-start gap-2.5 rounded-lg border p-2.5',
              k.available ? 'border-line' : 'border-line/60 opacity-70')}>
              <input type="checkbox" className="mt-1" disabled={!k.available}
                checked={kernels.includes(k.kernel)}
                onChange={() => setKernels((v) =>
                  v.includes(k.kernel) ? v.filter((x) => x !== k.kernel) : [...v, k.kernel])} />
              <ProjectMark projectId={k.kernel} name={KERNEL_LABEL[k.kernel]} size="sm" />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="text-[12.5px] font-medium">{KERNEL_LABEL[k.kernel]}</span>
                  {k.available
                    ? <Badge tone="ok">入口就绪</Badge>
                    : k.state === 'not_installed'
                      ? <Badge tone="warn">未安装</Badge>
                      : <Badge tone="warn">入口缺失</Badge>}
                  {k.source === 'cache' && <Badge>源码缓存</Badge>}
                </div>
                <div className="mt-0.5 truncate font-mono text-[10px] text-muted">
                  {k.script || k.install_dir || '—'}
                </div>
                {!k.available && (
                  <div className="mt-1 text-[10.5px] leading-relaxed text-amber-300">{k.reason}</div>
                )}
              </div>
            </label>
          ))}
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
          <Field label="证书" hint="只列出扫描到的可用证书；不会申请或生成任何证书">
            <select className="input" value={certDomain} onChange={(e) => setCertDomain(e.target.value)}>
              <option value="">不使用证书（跳过 TLS 类协议）</option>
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
                  <div key={i} className="flex items-start gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/8 px-2.5 py-1.5 text-[11.5px] text-amber-300">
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
              <span className="text-[11px] text-amber-300">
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
                r.ok ? 'border-emerald-500/30 bg-emerald-500/5'
                  : r.stage === 'skipped' ? 'border-line'
                    : 'border-red-500/30 bg-red-500/5')}>
                <div className="flex items-center gap-2">
                  {r.ok ? <CheckCircle2 size={13} className="text-emerald-400" />
                    : r.stage === 'skipped' ? <CircleSlash size={13} className="text-muted" />
                      : <XCircle size={13} className="text-red-400" />}
                  <span className="text-[12.5px] font-medium">{KERNEL_LABEL[r.kernel] ?? r.kernel}</span>
                  <Badge tone={r.ok ? 'ok' : r.stage === 'skipped' ? 'neutral' : 'bad'}>{r.stage}</Badge>
                  <span className="ml-auto text-[10.5px] text-muted">{r.duration}s</span>
                </div>
                <div className="mt-0.5 text-[11.5px] text-muted">{r.message}</div>
                {r.validation?.cmd && (
                  <div className="mt-1 font-mono text-[10px] text-muted">
                    校验：{r.validation.cmd} → {String(r.validation.ok)}
                  </div>
                )}
                {r.stdout_tail && (
                  <pre className="mt-1 max-h-24 overflow-auto whitespace-pre-wrap break-all rounded bg-[#08090d] p-2 font-mono text-[10px] text-muted">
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
