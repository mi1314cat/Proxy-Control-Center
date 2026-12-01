import React, { useMemo, useState } from 'react'
import clsx from 'clsx'
import { AlertTriangle, ArrowLeft, ArrowRight, Check, Cpu, Play, Server, Sparkles } from 'lucide-react'
import { api, type ActionDef, type ProjectDef, type Role } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, ConfidenceBadge, EmptyState, Field, Progress, ProjectMark,
  RiskBadge, Spinner, useToast,
} from '../components/ui'
import { TaskDrawer } from '../components/ActionRunner'

type Step = 0 | 1 | 2 | 3 | 4 | 5 | 6
const STEPS = ['目标主机', '选择内核', '选择角色', '选择协议', '填写参数', '执行前检查', '执行']

export default function Create() {
  const { projects, hosts } = useStore()
  const { push } = useToast()
  const [step, setStep] = useState<Step>(0)
  const [hostId, setHostId] = useState('')
  const [projectId, setProjectId] = useState('')
  const [role, setRole] = useState<Role | ''>('')
  const [protocol, setProtocol] = useState('')
  const [params, setParams] = useState<Record<string, unknown>>({})
  const [busy, setBusy] = useState(false)
  const [taskId, setTaskId] = useState<string | null>(null)
  const [result, setResult] = useState<{ task_ids: string[]; skipped: unknown[] } | null>(null)

  const host = hosts.find((h) => h.id === hostId)
  const project = projects.find((p) => p.id === projectId)
  const action: ActionDef | undefined = useMemo(() => {
    if (!project) return undefined
    return project.actions.find((a) => a.id === 'node.create' && (a.role === role || a.role === 'any'))
      ?? project.actions.find((a) => a.id === 'node.batch_create' && (a.role === role || a.role === 'any'))
  }, [project, role])

  const coreState = host?.cores.find((c) => c.project_id === projectId && c.role === role)

  const reset = () => {
    setStep(0); setHostId(''); setProjectId(''); setRole('')
    setProtocol(''); setParams({}); setResult(null)
  }

  const dispatch = async () => {
    if (!action) return
    setBusy(true)
    try {
      const r = await api.post<{ task_id: string }>('/api/actions', {
        host_id: hostId, project_id: projectId, action_id: action.id, role,
        params: { ...params, ...(protocol && 'protocol' in (action.params ?? {}) ? { protocol } : {}) },
        confirm: action.requires_confirm ? action.id : undefined,
        title: `${project?.name} 创建节点`,
      })
      setTaskId(r.task_id)
      setResult({ task_ids: [r.task_id], skipped: [] })
      push('ok', '创建任务已下发')
      setStep(6)
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setBusy(false) }
  }

  const canNext = () => {
    if (step === 0) return !!hostId && !!host?.online
    if (step === 1) return !!projectId
    if (step === 2) return !!role
    if (step === 3) return true
    return true
  }

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      {/* stepper */}
      <div className="flex items-center gap-1 overflow-x-auto scroll-thin">
        {STEPS.map((label, i) => (
          <React.Fragment key={label}>
            <div className={clsx('flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-[11.5px]',
              i === step ? 'bg-accent/15 font-medium text-accent'
                : i < step ? 'text-emerald-500' : 'text-muted')}>
              <span className={clsx('flex h-4 w-4 items-center justify-center rounded-full border text-[9px]',
                i === step ? 'border-accent' : i < step ? 'border-emerald-500' : 'border-line')}>
                {i < step ? <Check size={9} /> : i + 1}
              </span>
              {label}
            </div>
            {i < STEPS.length - 1 && <div className="h-px w-3 shrink-0 bg-line" />}
          </React.Fragment>
        ))}
      </div>

      <Card>
        {/* step 0 */}
        {step === 0 && (
          <>
            <CardHeader title="第一步：目标主机" subtitle="只有在线主机的 Agent 能执行任务" />
            <div className="grid gap-2 p-4 sm:grid-cols-2">
              {hosts.map((h) => (
                <button key={h.id} onClick={() => setHostId(h.id)}
                  className={clsx('flex items-start gap-2.5 rounded-lg border px-3 py-2.5 text-left transition-colors',
                    hostId === h.id ? 'border-accent bg-accent/8' : 'border-line hover:bg-elevated/50')}>
                  <Server size={15} className="mt-0.5 shrink-0 text-muted" />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate text-[12.5px] font-medium">{h.name}</span>
                      {h.online ? <Badge tone="ok" dot>在线</Badge> : <Badge tone="bad" dot>离线</Badge>}
                    </div>
                    <div className="truncate text-[10.5px] text-muted">
                      {h.os ?? '—'} · {h.ipv4 ?? h.address ?? '—'} · {h.cores.filter((c) => c.installed).length} 个内核
                    </div>
                  </div>
                </button>
              ))}
              {hosts.length === 0 && <EmptyState title="没有主机" hint="先去「主机管理」添加主机并安装 Agent。" />}
            </div>
          </>
        )}

        {/* step 1 */}
        {step === 1 && (
          <>
            <CardHeader title="第二步：选择内核" subtitle="四个项目互相独立，不合并" />
            <div className="grid gap-2 p-4 sm:grid-cols-2">
              {projects.filter((p) => p.kind !== 'service').map((p) => (
                <button key={p.id} onClick={() => { setProjectId(p.id); setRole(''); setProtocol('') }}
                  className={clsx('flex items-start gap-2.5 rounded-lg border px-3 py-2.5 text-left transition-colors',
                    projectId === p.id ? 'border-accent bg-accent/8' : 'border-line hover:bg-elevated/50')}>
                  <ProjectMark projectId={p.id} name={p.name} size="md" />
                  <div className="min-w-0">
                    <div className="text-[12.5px] font-medium">{p.name}</div>
                    <div className="line-clamp-2 text-[10.5px] leading-relaxed text-muted">{p.summary}</div>
                  </div>
                </button>
              ))}
            </div>
          </>
        )}

        {/* step 2 */}
        {step === 2 && project && (
          <>
            <CardHeader title="第三步：选择角色" subtitle="服务端与客户端是两个独立的管理对象" />
            <div className="grid gap-2 p-4 sm:grid-cols-2">
              {(['server'] as const).map((r) => {
                const supported = project.roles[r]?.supported
                const cs = host?.cores.find((c) => c.project_id === projectId && c.role === r)
                return (
                  <button key={r} disabled={!supported}
                    onClick={() => { setRole(r); setProtocol('') }}
                    className={clsx('rounded-lg border px-3 py-2.5 text-left transition-colors disabled:opacity-40',
                      role === r ? 'border-accent bg-accent/8' : 'border-line hover:bg-elevated/50')}>
                    <div className="flex items-center gap-2">
                      <span className="text-[12.5px] font-medium">{r === 'server' ? '服务端' : '客户端'}</span>
                      {cs?.installed ? <Badge tone="ok">已安装</Badge> : <Badge tone="neutral">未安装</Badge>}
                      {!supported && <Badge tone="warn">项目不支持</Badge>}
                    </div>
                    <div className="mt-0.5 text-[10.5px] text-muted">
                      {project.roles[r]?.service_name ?? '—'} · {project.roles[r]?.protocols?.length ?? 0} 个协议
                    </div>
                  </button>
                )
              })}
            </div>
          </>
        )}

        {/* step 3 */}
        {step === 3 && project && role && (
          <>
            <CardHeader title="第四步：选择协议" subtitle={`${project.name} ${role === 'server' ? '服务端' : '客户端'}支持的协议`} />
            <div className="flex flex-wrap gap-2 p-4">
              {(project.roles[role]?.protocols ?? []).map((p) => (
                <button key={p} onClick={() => setProtocol(p)}
                  className={clsx('rounded-lg border px-3 py-1.5 text-[12px] transition-colors',
                    protocol === p ? 'border-accent bg-accent/10 text-accent' : 'border-line hover:bg-elevated')}>
                  {p}
                </button>
              ))}
              {(project.roles[role]?.protocols ?? []).length === 0 && (
                <EmptyState title="该项目没有可创建节点的协议实现" />
              )}
            </div>
            {action && (
              <div className="border-t border-line/70 px-4 py-3">
                <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
                  <Cpu size={12} /> 将调用
                  <span className="mono">{action.id}</span>
                  <RiskBadge risk={action.risk} />
                  <ConfidenceBadge confidence={action.confidence} />
                </div>
              </div>
            )}
          </>
        )}

        {/* step 4 */}
        {step === 4 && action && (
          <>
            <CardHeader title="第五步：参数" subtitle="表单由原项目的参数契约生成" />
            <div className="space-y-3 p-4">
              {Object.entries(action.params ?? {}).map(([name, def]) => (
                <ParamField key={name} name={name} def={def}
                  value={params[name]}
                  onChange={(v) => setParams((s) => ({ ...s, [name]: v }))} />
              ))}
              {Object.keys(action.params ?? {}).length === 0 && (
                <div className="text-[11.5px] text-muted">该入口不需要额外参数。</div>
              )}
              {action.description && (
                <div className="rounded-lg border border-line bg-elevated/50 px-3 py-2 text-[11px] leading-relaxed text-muted">
                  {action.description}
                </div>
              )}
            </div>
          </>
        )}

        {/* step 5 */}
        {step === 5 && (
          <>
            <CardHeader title="第六步：执行前检查" subtitle="任何一项不满足都不会下发任务" />
            <div className="space-y-2 p-4">
              <CheckRow ok={!!host?.online} label={`目标主机在线（${host?.name ?? '未选择'}）`} />
              <CheckRow ok={!!coreState?.installed} label={`${project?.name} ${role === 'server' ? '服务端' : '客户端'}已安装`}
                hint={coreState?.installed ? undefined : '未安装也能创建节点？取决于原项目；确认已安装再做'} />
              <CheckRow ok={!!action} label={`存在可调用的入口${action ? ` (${action.id})` : ''}`} />
              <CheckRow ok={action?.confidence === 'verified'}
                label={`入口置信度：${action?.confidence ?? '—'}`}
                hint={action?.confidence !== 'verified'
                  ? '这是实验性入口，执行后会记录完整日志与 pty 转录供你核对' : undefined} />
              <CheckRow ok={!!protocol || !('protocol' in (action?.params ?? {}))}
                label={`协议已选择（${protocol || '不适用'}）`} />
            </div>
            <div className="border-t border-line/70 px-4 py-3">
              <div className="label mb-1.5">摘要</div>
              <div className="grid gap-x-6 text-[11.5px] sm:grid-cols-2">
                <div><span className="text-muted">主机：</span>{host?.name ?? '—'}</div>
                <div><span className="text-muted">内核：</span>{project?.name ?? '—'}</div>
                <div><span className="text-muted">角色：</span>{role === 'server' ? '服务端' : role === 'client' ? '客户端' : '—'}</div>
                <div><span className="text-muted">协议：</span>{protocol || '—'}</div>
              </div>
            </div>
          </>
        )}

        {/* step 6 */}
        {step === 6 && (
          <>
            <CardHeader title="第七步：执行" subtitle="任务的实时日志在右侧面板" />
            <div className="space-y-3 p-4">
              {result ? (
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2.5 text-[12px] text-emerald-300">
                  任务已创建：{result.task_ids.join(', ')}。执行完成后节点索引会自动刷新。
                </div>
              ) : (
                <div className="text-[12px] text-muted">准备就绪。</div>
              )}
              {taskId && (
                <button className="btn-outline btn-sm" onClick={() => setTaskId(taskId)}>查看实时日志</button>
              )}
            </div>
          </>
        )}

        {/* footer nav */}
        <div className="flex items-center justify-between border-t border-line px-4 py-3">
          <button className="btn-ghost btn-sm" onClick={() => setStep((s) => Math.max(0, s - 1) as Step)}
            disabled={step === 0}>
            <ArrowLeft size={13} /> 上一步
          </button>
          <div className="flex gap-2">
            <button className="btn-ghost btn-sm" onClick={reset}>重新开始</button>
            {step < 5 ? (
              <button className="btn-primary btn-sm" onClick={() => setStep((s) => Math.min(6, s + 1) as Step)}
                disabled={!canNext()}>
                下一步 <ArrowRight size={13} />
              </button>
            ) : step === 5 ? (
              <button className="btn-primary btn-sm" onClick={() => void dispatch()} disabled={busy || !action || !host?.online}>
                {busy ? <Spinner /> : <Play size={13} />} 下发任务
              </button>
            ) : null}
          </div>
        </div>
      </Card>

      <TaskDrawer taskId={taskId} onClose={() => setTaskId(null)} />
    </div>
  )
}

function CheckRow({ ok, label, hint }: { ok: boolean; label: string; hint?: string }) {
  return (
    <div className="flex items-start gap-2 rounded-lg border border-line px-3 py-2">
      <span className={clsx('mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[9px] text-white',
        ok ? 'bg-emerald-500' : 'bg-amber-500')}>{ok ? '✓' : '!'}</span>
      <div>
        <div className="text-[12px]">{label}</div>
        {hint && <div className="mt-0.5 text-[10.5px] leading-relaxed text-amber-400">{hint}</div>}
      </div>
    </div>
  )
}

function ParamField({ name, def, value, onChange }:
  { name: string; def: any; value: unknown; onChange: (v: unknown) => void }) {
  if (def.kind === 'enum') {
    return (
      <Field label={name} required={def.required}>
        <select className="input" value={String(value ?? def.default ?? '')}
          onChange={(e) => onChange(e.target.value)}>
          <option value="">— 选择 —</option>
          {(def.values ?? []).map((v: string) => <option key={v} value={v}>{v}</option>)}
        </select>
      </Field>
    )
  }
  if (def.kind === 'bool') {
    return (
      <label className="flex items-center gap-2 text-[12px]">
        <input type="checkbox" checked={Boolean(value ?? def.default)}
          onChange={(e) => onChange(e.target.checked)} />
        {name}
      </label>
    )
  }
  if (def.multiple) {
    const text = Array.isArray(value) ? (value as string[]).join('\n') : String(value ?? '')
    return (
      <Field label={`${name}（每行一个）`} required={def.required}>
        <textarea className="input min-h-[70px] font-mono text-[12px]" value={text}
          onChange={(e) => onChange(e.target.value.split('\n').map((s) => s.trim()).filter(Boolean))} />
      </Field>
    )
  }
  return (
    <Field label={name} required={def.required}
      hint={def.kind === 'port' ? '1-65535' : def.kind === 'path' ? '绝对路径' : undefined}>
      <input className="input" type={def.kind === 'int' || def.kind === 'port' ? 'number' : 'text'}
        value={String(value ?? def.default ?? '')}
        onChange={(e) => onChange(def.kind === 'int' || def.kind === 'port'
          ? (e.target.value === '' ? '' : Number(e.target.value)) : e.target.value)} />
    </Field>
  )
}
