import React, { useCallback, useEffect, useRef, useState } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle, CheckCircle2, CircleSlash, Layers, Play, RefreshCw, XCircle,
} from 'lucide-react'
import { api, KERNEL_LABEL } from '../lib/api'
import { Badge, Card, CardHeader, Field, Spinner, useToast } from './ui'

/** 四核「一键建节点」——照一键安装的体验做。
 *
 *  用户原话（2026-12-08）：
 *    「我想四个内核都生成节点，点一下说没有内核；而且我想知道这个点击会不会又跳终端。
 *      能不能像一键安装那样：填一张有默认值的表格 → 后台自动跑 → 只给我看'已完成'。」
 *
 *  三条硬约束（源码契约测试 `tests/test_nodes_run.py` 钉死）：
 *    1. **绝不 navigate / 绝不跳 /console**：这个文件里没有 `useNavigate`、
 *       没有 `consoleUrl`、没有 `window.location` —— 点哪个按钮都留在本页；
 *    2. 每项都有默认值：进来就能点「一键创建」，不改任何一格也能跑；
 *    3. 每核一行状态：未开始 / 创建中 / 成功（节点名+端口+协议）/ 失败（原因+展开日志+重试）。
 *
 *  表单字段与默认值全部来自后端 `GET /api/nodes/run/defaults`（前端不发明默认值，
 *  也不自己维护一份协议白名单）。
 */

interface KernelMeta {
  label: string
  /** 该内核**接受**的协议值（下拉只有这几个） */
  protocols: string[]
  /** 默认组合（内核原生入口一次建出来的那一组） */
  combo: string[]
  entry: string
  /** 为什么只有「默认组合」 */
  why_default_only: string
}

interface Defaults {
  kernels: string[]
  prefix: string
  port_mode: 'auto' | 'fixed'
  fixed_port: number | null
  cert_mode: 'existing' | 'self'
  protocol: string
  certs: { domain: string; issuer?: string; days_left?: number }[]
  kernels_meta: Record<string, KernelMeta>
  port_modes: string[]
  cert_modes: string[]
  note: string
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
  state: 'pending' | 'running' | 'succeeded' | 'failed' | 'skipped'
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
  summary: { ok: number; failed: number; skipped: number; total: number; text: string }
  kernels: RunKernel[]
  notes?: string[]
  base_port?: number
}

const FALLBACK_META: KernelMeta = {
  label: '', protocols: ['default'], combo: [], entry: '',
  why_default_only: '',
}

export function NodeRunPanel() {
  const { push } = useToast()
  const [def, setDef] = useState<Defaults | null>(null)
  const [loading, setLoading] = useState(true)
  const [kernels, setKernels] = useState<string[]>([])
  const [prefix, setPrefix] = useState('pcc')
  const [portMode, setPortMode] = useState<'auto' | 'fixed'>('auto')
  const [fixedPort, setFixedPort] = useState('')
  const [certMode, setCertMode] = useState<'existing' | 'self'>('self')
  const [protocol, setProtocol] = useState('default')
  const [busy, setBusy] = useState(false)
  const [runId, setRunId] = useState('')
  const [run, setRun] = useState<NodeRun | null>(null)
  const [logs, setLogs] = useState<Record<string, string>>({})
  const [openLog, setOpenLog] = useState<Set<string>>(new Set())
  const [stepBusy, setStepBusy] = useState('')
  const finishedRef = useRef('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get<{ defaults: Defaults }>('/api/nodes/run/defaults')
      setDef(r.defaults)
      setKernels(r.defaults.kernels)
      setPrefix(r.defaults.prefix)
      setPortMode(r.defaults.port_mode)
      setFixedPort(r.defaults.fixed_port ? String(r.defaults.fixed_port) : '')
      setCertMode(r.defaults.cert_mode)
      setProtocol(r.defaults.protocol)
    } catch (e) {
      push('err', `读取建节点默认值失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setLoading(false)
    }
  }, [push])

  useEffect(() => { void load() }, [load])

  /** 轮询进度：**只更新本页状态**，不跳转任何页面。 */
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
        }
      } catch { /* 瞬时错误继续轮询 */ }
    }
    void tick()
    timer = setInterval(() => { void tick() }, 1500)
    return () => { stopped = true; if (timer) clearInterval(timer) }
  }, [runId, push])

  const toggleKernel = (k: string) => {
    setKernels((v) => (v.includes(k) ? v.filter((x) => x !== k) : [...v, k]))
  }

  const start = async () => {
    if (!kernels.length) { push('err', '至少选一个内核'); return }
    setBusy(true)
    setRun(null)
    setLogs({})
    setOpenLog(new Set())
    finishedRef.current = ''
    try {
      const r = await api.post<{ run_id: string; run: NodeRun }>('/api/nodes/run', {
        kernels,
        prefix: prefix.trim() || 'pcc',
        port_mode: portMode,
        fixed_port: portMode === 'fixed' ? Number(fixedPort) || 0 : null,
        cert_mode: certMode,
        protocol,
      })
      setRunId(r.run_id)
      setRun(r.run)
    } catch (e) {
      push('err', `启动建节点失败：${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setBusy(false)
    }
  }

  const retry = async (kernel: string) => {
    // 重试 = 只对这一核再跑一次（同样走后台接口，不跳终端）
    setBusy(true)
    try {
      const r = await api.post<{ run_id: string; run: NodeRun }>('/api/nodes/run', {
        kernels: [kernel],
        prefix: prefix.trim() || 'pcc',
        port_mode: portMode,
        fixed_port: portMode === 'fixed' ? Number(fixedPort) || 0 : null,
        cert_mode: certMode,
        protocol,
      })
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

  /** 下一步（启动 / 待放行）：由后端给出 method/path/body，前端不拼内核命令。 */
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

  return (
    <Card>
      <CardHeader
        title="一键建节点（四个内核）"
        subtitle="填一张有默认值的表 → 后台逐核创建 → 只看「已完成」；不会打开终端，也不会跳转到终端页"
        icon={<Layers size={13} />}
        right={
          <button className="btn-ghost btn-sm" onClick={() => void load()} disabled={busy}>
            <RefreshCw size={12} /> 重置默认值
          </button>
        }
      />

      {/* 表单：每项都有默认值，不改也能跑 */}
      <div className="space-y-3 border-b border-line px-4 py-3">
        <Field label="为哪些内核建节点"
          hint="全选就是四个内核各建一套默认节点；取消勾选的不动">
          <div className="flex flex-wrap gap-x-4 gap-y-1.5">
            {def.kernels.map((k) => (
              <label key={k} className="flex cursor-pointer items-center gap-1.5 text-[12.5px]">
                <input type="checkbox" checked={kernels.includes(k)}
                  onChange={() => toggleKernel(k)} />
                {KERNEL_LABEL[k] ?? k}
              </label>
            ))}
          </div>
        </Field>

        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="节点名前缀" hint="HY2 用「前缀-hy2」（内核命名契约：小写，最长 24 位）；
            另外三个内核的节点名由内核脚本自己生成，前缀经环境变量传进去（mihomo 不接受）">
            <input className="input" value={prefix} maxLength={32}
              onChange={(e) => setPrefix(e.target.value)} placeholder="pcc" />
          </Field>

          <Field label="端口" hint="自动挑空闲 = 用各内核自己的能力（HY2 用 kctl ports free，
            其余用 PCC 端口规划）；指定 = 从这个端口开始规划">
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

          <Field label="证书" hint="用已有证书 = 复用本机扫描到的可信证书（不改动原件）；
            自签 = HY2 由内核自签，sing-box 自己签，xray/mihomo 会跳过 TLS 类协议">
            <div className="flex flex-wrap items-center gap-3">
              <label className="flex items-center gap-1.5 text-[12.5px]">
                <input type="radio" name="nr-cert" checked={certMode === 'existing'}
                  onChange={() => setCertMode('existing')} /> 用已有证书
                {def.certs.length === 0 && <span className="text-faint">（本机没有）</span>}
              </label>
              <label className="flex items-center gap-1.5 text-[12.5px]">
                <input type="radio" name="nr-cert" checked={certMode === 'self'}
                  onChange={() => setCertMode('self')} /> 自签
              </label>
            </div>
          </Field>

          <Field label="协议" hint={singleKernel
            ? meta(singleKernel).why_default_only
            : '只有 HY2 能指定单协议；其它三个内核的原生入口不接受协议参数（kctl 声明 server.node.create 不支持）'}>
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

        {singleKernel && (
          <div className="text-[11px] leading-relaxed text-muted">
            <b className="text-ink">{KERNEL_LABEL[singleKernel] ?? singleKernel}</b>
            {' '}默认组合：{meta(singleKernel).combo.join('、') || '—'}
            <span className="text-faint"> · 入口 {meta(singleKernel).entry || '—'}</span>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <button className="btn-primary btn-sm" onClick={() => void start()}
            disabled={busy || !kernels.length || run?.state === 'running'}>
            {busy || run?.state === 'running' ? <Spinner /> : <Play size={13} />}
            {run?.state === 'running' ? ' 后台创建中…' : ' 一键创建'}
          </button>
          <span className="text-[11px] text-muted">
            全程后台；建完**不自动启动**、**不自动放行端口**（结果里给按钮）
          </span>
        </div>
        <div className="text-[10.5px] leading-relaxed text-faint">{def.note}</div>
      </div>

      {/* 汇总 + 每核一行 */}
      {run && (
        <>
          <div className={clsx('flex flex-wrap items-center gap-2 border-b border-line px-4 py-2.5',
            run.state === 'running' ? 'bg-accent-soft/20'
              : run.summary.failed ? 'bg-danger-soft/20' : 'bg-ok-soft/30')}>
            {run.state === 'running' ? <Spinner />
              : run.summary.failed ? <XCircle size={14} className="text-danger" />
                : <CheckCircle2 size={14} className="text-ok" />}
            <b className="text-ink">{run.summary.text}</b>
            <span className="text-faint">· 全程后台，不会打开终端页面</span>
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
              const running = st === 'running' || st === 'pending'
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

                  {st === 'running' && (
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
                  {running && k.stdout_tail && (
                    <pre className="mt-1 max-h-24 overflow-auto whitespace-pre-wrap break-all rounded code-block p-2 font-mono text-[10px] text-muted">
                      {k.stdout_tail}
                    </pre>
                  )}
                </div>
              )
            })}
          </div>
        </>
      )}

      {!run && (
        <div className="flex items-start gap-1.5 px-4 py-2.5 text-[10.5px] leading-relaxed text-faint">
          <AlertTriangle size={11} className="mt-0.5 shrink-0" />
          建节点调用的是各内核自己的入口（HY2 走 kctl server node create，另外三个走原生全协议脚本），
          PCC 不生成配置、不改证书、不开端口、不启服务。
        </div>
      )}
    </Card>
  )
}

export default NodeRunPanel
