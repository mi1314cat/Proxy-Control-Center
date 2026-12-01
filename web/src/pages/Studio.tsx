import React, { useMemo, useState } from 'react'
import clsx from 'clsx'
import {
  ArrowLeft, ArrowRight, CheckCircle2, Play, Sparkles, Terminal, Zap,
} from 'lucide-react'
import { api, KERNELS, KERNEL_LABEL, type ActionDef, type ParamDef } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, ConfidenceBadge, EmptyState, Field, ProjectMark,
  RiskBadge, Spinner, Toggle, useToast,
} from '../components/ui'
import { TaskDrawer } from '../components/ActionRunner'

export default function Studio() {
  const { projects, hosts } = useStore()
  const { push } = useToast()
  const [kernel, setKernel] = useState<string | null>(null)
  const [hostId, setHostId] = useState('')
  const [taskId, setTaskId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [values, setValues] = useState<Record<string, unknown>>({})
  const [pick, setPick] = useState<string | null>(null)   // 正在创建哪个协议
  const [port, setPort] = useState('')
  const [addr, setAddr] = useState('')
  const [certs, setCerts] = useState<{ domain: string; cert_path: string; key_path: string
    expires_at: string | null }[]>([])

  const project = projects.find((p) => p.id === kernel)
  const batch = useMemo(
    () => project?.actions.find((a) => a.id === 'node.batch_create'), [project])
  const single = useMemo(
    () => project?.actions.find((a) => a.id === 'node.create'), [project])

  // 只列出装了该内核服务端、且在线的机器
  const candidateHosts = useMemo(() => hosts.filter((h) =>
    h.online && h.cores?.some((c) => c.project_id === kernel && c.role === 'server' && c.installed)),
    [hosts, kernel])

  const activeHost = hostId || candidateHosts[0]?.id || ''

  React.useEffect(() => {
    if (!activeHost) { setCerts([]); return }
    api.get<{ certs: typeof certs }>(`/api/hosts/${activeHost}/certs`)
      .then((r) => setCerts(r.certs ?? []))
      .catch(() => setCerts([]))
  }, [activeHost])

  const run = async () => {
    if (!batch || !activeHost) return
    setBusy(true)
    try {
      const r = await api.post<{ task_id: string }>('/api/actions', {
        host_id: activeHost,
        project_id: kernel,
        action_id: batch.id,
        role: 'server',
        params: values,
        confirm: batch.requires_confirm ? batch.id : undefined,
        title: `${project?.name} 一键全协议`,
      })
      setTaskId(r.task_id)
      push('ok', '已下发全协议生成任务')
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  // ---------- 第一步：选内核
  if (!kernel) {
    return (
      <div className="mx-auto max-w-4xl space-y-4">
        <Card>
          <CardHeader title="协议工作台" subtitle="先选一个内核；节点生成始终调用该内核自己的脚本" />
          <div className="grid gap-3 p-4 sm:grid-cols-2">
            {KERNELS.map((k) => {
              const p = projects.find((x) => x.id === k)
              const inst = hosts.flatMap((h) => h.cores ?? [])
                .filter((c) => c.project_id === k && c.role === 'server' && c.installed).length
              return (
                <button key={k} onClick={() => { setKernel(k); setValues({}); setHostId('') }}
                  className="group flex items-start gap-3 rounded-xl border border-line p-4 text-left transition-colors hover:border-accent/50 hover:bg-elevated/50">
                  <ProjectMark projectId={k} name={KERNEL_LABEL[k]} size="lg" />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="text-[13.5px] font-semibold">{KERNEL_LABEL[k]}</span>
                      {inst > 0
                        ? <Badge tone="ok">{inst} 台已装</Badge>
                        : <Badge tone="neutral">未安装</Badge>}
                    </div>
                    <div className="mt-0.5 line-clamp-2 text-[11px] leading-relaxed text-muted">
                      {p?.summary}
                    </div>
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {(p?.roles?.server?.protocols ?? []).slice(0, 6).map((x) => (
                        <span key={x} className="rounded bg-bg px-1.5 py-0.5 font-mono text-[10px] text-muted">
                          {x}
                        </span>
                      ))}
                    </div>
                  </div>
                  <ArrowRight size={15} className="mt-1 shrink-0 text-muted group-hover:text-accent" />
                </button>
              )
            })}
          </div>
        </Card>
      </div>
    )
  }

  // ---------- 第二步：该内核的两种做法
  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <button className="btn-ghost btn-sm" onClick={() => { setKernel(null); setValues({}) }}>
          <ArrowLeft size={13} /> 换个内核
        </button>
        <ProjectMark projectId={kernel} name={project?.name} size="sm" />
        <span className="text-[13px] font-semibold">{project?.name}</span>
        <Badge tone="accent">服务端</Badge>
        {candidateHosts.length > 1 && (
          <select className="input ml-auto w-auto" value={activeHost}
            onChange={(e) => setHostId(e.target.value)}>
            {candidateHosts.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}
          </select>
        )}
      </div>

      {candidateHosts.length === 0 && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-[12px] leading-relaxed text-amber-300">
          没有在线的机器装了 {project?.name} 服务端。请先到「内核管理 → {project?.name}」安装，
          或检查该机器的 Agent 是否在线。
        </div>
      )}

      {/* 一键全协议 */}
      <Card>
        <CardHeader icon={<Zap size={14} className="text-accent" />}
          title={<span className="flex items-center gap-2">一键全协议生成 <Badge tone="accent">推荐</Badge></span>}
          subtitle={batch?.description || '调用原项目的全协议脚本，按你填的参数一次生成全部协议节点'}
          right={batch && <div className="flex gap-1.5"><RiskBadge risk={batch.risk} /><ConfidenceBadge confidence={batch.confidence} /></div>} />
        {!batch ? (
          <EmptyState title="该内核没有登记全协议入口" />
        ) : (
          <div className="space-y-3 p-4">
            <div className="grid gap-3 sm:grid-cols-2">
              {Object.entries(batch.params ?? {}).filter(([n]) => n !== 'dry_run').map(([name, def]) => (
                <Param key={name} name={name} def={def} value={values[name]}
                  certs={certs}
                  onChange={(v) => setValues((s) => ({ ...s, [name]: v }))} />
              ))}
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line/70 pt-3">
              <div className="text-[11px] text-muted">
                执行目标：<b className="text-ink">{candidateHosts.find((h) => h.id === activeHost)?.name ?? '—'}</b>
                <span className="mx-1">·</span>
                调用 <span className="mono">{project?.name}</span> 原项目脚本
              </div>
              <button className="btn-primary" onClick={() => void run()}
                disabled={busy || !activeHost}>
                {busy ? <Spinner /> : <Play size={14} />} 开始生成
              </button>
            </div>
          </div>
        )}
      </Card>

      {/* 单协议 */}
      <Card>
        <CardHeader icon={<Sparkles size={14} />} title="单个协议建节点"
          subtitle="每个协议对应它自己的一套推荐配置；你只需要填端口" />
        <div className="p-4">
          {(project?.roles?.server?.protocols ?? []).length === 0 ? (
            <EmptyState title="该项目没有可创建节点的协议" />
          ) : (
            <div className="grid gap-2 sm:grid-cols-2">
              {(project?.roles?.server?.protocols ?? []).map((proto) => {
                const preset = single?.params?.protocol?.presets?.[proto]
                return (
                  <button key={proto} onClick={() => {
                    setPick(proto)
                    setPort('')
                    setAddr(candidateHosts.find((h) => h.id === activeHost)?.ipv4 ?? '')
                  }}
                    className="flex items-start justify-between gap-2 rounded-lg border border-line px-3 py-2.5 text-left transition-colors hover:border-accent/50 hover:bg-elevated/50">
                    <div className="min-w-0">
                      <div className="text-[12.5px] font-medium">{proto}</div>
                      {preset && (
                        <div className="mt-0.5 line-clamp-2 text-[10.5px] leading-relaxed text-muted">
                          {preset}
                        </div>
                      )}
                    </div>
                    <ArrowRight size={13} className="mt-1 shrink-0 text-muted" />
                  </button>
                )
              })}
            </div>
          )}
        </div>
      </Card>

      {/* 单协议参数弹窗 */}
      {pick && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/55 p-4 backdrop-blur-sm sm:p-10">
          <div className="w-full max-w-md rounded-xl border border-line bg-surface shadow-2xl">
            <div className="flex items-center justify-between border-b border-line px-4 py-3">
              <div className="flex items-center gap-2">
                <ProjectMark projectId={kernel} name={project?.name} size="sm" />
                <span className="text-[13px] font-semibold">{project?.name} · {pick}</span>
              </div>
              <button className="btn-ghost btn-sm" onClick={() => setPick(null)}>✕</button>
            </div>
            <div className="space-y-3 px-4 py-4">
              <div className="rounded-lg border border-line bg-elevated/50 px-3 py-2 text-[11px] leading-relaxed text-muted">
                {single?.params?.protocol?.presets?.[pick] ?? '使用该协议脚本的默认配置'}
                <div className="mt-1 text-[10.5px] text-muted/80">
                  其余参数（证书、域名、传输方式）由 {project?.name} 的脚本按推荐配置自动决定，
                  这里不重复问。
                </div>
              </div>
              <Field label="端口" hint="留空则由脚本自动分配">
                <input className="input" type="number" value={port}
                  placeholder="例如 30123" onChange={(e) => setPort(e.target.value)} />
              </Field>
              {single?.params?.domain && (
                <Field label="域名 / 证书"
                  hint={certs.length
                    ? '来自本机证书扫描；选空则由脚本自己扫描。证书仍由原项目处理'
                    : '本机未扫描到证书，留空由脚本自动处理'}>
                  <select className="input" value={String(values.domain ?? '')}
                    onChange={(e) => setValues((s) => ({ ...s, domain: e.target.value }))}>
                    <option value="">让脚本自动扫描</option>
                    {certs.map((c) => (
                      <option key={c.domain + c.cert_path} value={c.domain}>
                        {c.domain}{c.expires_at ? `（到期 ${String(c.expires_at).slice(0, 16)}）` : ''}
                      </option>
                    ))}
                  </select>
                </Field>
              )}
              {kernel === 'sing-box' && (
                <Field label="服务器地址" hint="写进客户端产物的地址，默认本机 IPv4">
                  <input className="input font-mono text-[12px]" value={addr}
                    onChange={(e) => setAddr(e.target.value)} />
                </Field>
              )}
            </div>
            <div className="flex justify-end gap-2 border-t border-line px-4 py-3">
              <button className="btn-outline btn-sm" onClick={() => setPick(null)}>取消</button>
              <button className="btn-primary btn-sm" disabled={busy || !activeHost}
                onClick={async () => {
                  if (!single || !activeHost) return
                  setBusy(true)
                  try {
                    const params: Record<string, unknown> = { protocol: pick }
                    if (port) params.port = Number(port)
                    if (values.domain) params.domain = String(values.domain)
                    if (kernel === 'sing-box') params.server_addr = addr
                    const r = await api.post<{ task_id: string }>('/api/actions', {
                      host_id: activeHost, project_id: kernel, action_id: single.id,
                      role: 'server', params, title: `${project?.name} 创建 ${pick}`,
                    })
                    setPick(null); setTaskId(r.task_id)
                    push('ok', '已下发创建任务')
                  } catch (e) {
                    push('err', e instanceof Error ? e.message : String(e))
                  } finally { setBusy(false) }
                }}>
                {busy ? <Spinner /> : <Play size={13} />} 创建
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 原项目入口 */}
      {batch && (
        <Card>
          <CardHeader icon={<Terminal size={13} />} title="这个按钮实际做什么"
            subtitle="便于核对：参数会被映射成原项目脚本的环境变量" />
          <div className="space-y-1.5 p-4">
            {Object.keys(batch.params ?? {}).filter((x) => x !== 'dry_run').map((k) => (
              <div key={k} className="flex items-center gap-2 font-mono text-[11px] text-muted">
                <CheckCircle2 size={11} className="text-emerald-500" />
                {k} = {String(values[k] ?? (batch.params[k] as ParamDef).default ?? '')}
              </div>
            ))}
            <div className="pt-1 text-[10.5px] text-muted/80">
              以上会作为环境变量交给 {project?.name} 的全协议脚本；控制中心不生成任何配置。
            </div>
          </div>
        </Card>
      )}

      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </div>
  )
}

function Param({ name, def, value, onChange, certs }:
  { name: string; def: ParamDef; value: unknown; onChange: (v: unknown) => void
    certs?: { domain: string; expires_at: string | null }[] }) {
  if (name === 'dry_run') return null
  if (name === 'domain') {
    return (
      <Field label="域名 / 证书" hint="来自本机证书扫描；证书仍由原项目自行处理">
        <select className="input" value={String(value ?? '')}
          onChange={(e) => onChange(e.target.value)}>
          <option value="">让脚本自动扫描</option>
          {(certs ?? []).map((c) => (
            <option key={c.domain} value={c.domain}>{c.domain}</option>
          ))}
        </select>
      </Field>
    )
  }
  if (def.kind === 'enum') {
    return (
      <Field label={name}>
        <select className="input" value={String(value ?? def.default ?? '')}
          onChange={(e) => onChange(e.target.value)}>
          {(def.values ?? []).map((v) => <option key={v} value={v}>{v}</option>)}
        </select>
      </Field>
    )
  }
  if (def.kind === 'bool') {
    return (
      <div className="flex items-center justify-between gap-3 rounded-lg border border-line px-3 py-2">
        <div className="text-[12px]">{name}</div>
        <Toggle checked={Boolean(value ?? def.default)} onChange={onChange} />
      </div>
    )
  }
  return (
    <Field label={name} hint={def.kind === 'port' ? '1-65535' : undefined}>
      <input className="input" type={def.kind === 'int' || def.kind === 'port' ? 'number' : 'text'}
        value={String(value ?? def.default ?? '')}
        onChange={(e) => onChange(def.kind === 'int' || def.kind === 'port'
          ? (e.target.value === '' ? '' : Number(e.target.value)) : e.target.value)} />
    </Field>
  )
}
