import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle, CheckCircle2, CircleSlash, Play, SlidersHorizontal, Terminal, Trash2, X,
} from 'lucide-react'
import {
  api, fmtTime, type ActionDef, type Host, type TaskRow,
} from '../lib/api'
import {
  Badge, ConfidenceBadge, Field, Help, Modal, Progress, RiskBadge,
  Toggle, useToast,
} from './ui'
import { AsyncButton } from './AsyncButton'
import {
  collectParams, PARAM_LABELS as PARAM_LABELS_BASE, splitParams, type ParamSpec,
} from '../lib/actionParams'

/* ================================================================ shared states */
/** 任务 state → 中文/色调的**唯一**映射（`/api/tasks` 的 state 字段）。
 *
 *  事故（RN 2026-12-09）：`succeeded` 被通用 StatusPill 归到 active/running/
 *  succeeded 一组，活动与日志页把 30 个成功任务全画成「运行中」，和顶部
 *  「成功 30 / 进行中 0」直接打架。任务状态与服务状态语义不同，不能共用一组
 *  判断；这里按后端真实值逐个列出，未知值原样显示而不是猜。 */
type TaskStateTone = 'neutral' | 'ok' | 'warn' | 'bad' | 'info' | 'accent'
const TASK_STATE_META: Record<string, { label: string; tone: TaskStateTone }> = {
  queued: { label: '排队中', tone: 'info' },
  dispatched: { label: '已下发', tone: 'info' },
  running: { label: '进行中', tone: 'info' },
  pending: { label: '进行中', tone: 'info' },
  succeeded: { label: '成功', tone: 'ok' },
  failed: { label: '失败', tone: 'bad' },
  timeout: { label: '超时', tone: 'warn' },
  cancelled: { label: '已取消', tone: 'neutral' },
  canceled: { label: '已取消', tone: 'neutral' },
}
export function TaskStateBadge({ state }: { state: string | null | undefined }) {
  const key = String(state ?? '').toLowerCase()
  const meta = TASK_STATE_META[key] ?? { label: state || '未知', tone: 'neutral' as const }
  return <Badge tone={meta.tone} dot>{meta.label}</Badge>
}

/** 动作的能力门控状态 —— 全部来自 API 的 action 输出，前端不认内核名。
 *
 *  后端 `Action.to_public()` 带三个字段：
 *    `requires_capability`（清单声明，如 server.node.remove）
 *    `supported`（内核 `kctl capabilities` 的真实结果）
 *    `unsupported_reason`（不满足时的人话原因）
 *  列表/弹窗都用这一份判断，避免"xray 不能删"这种硬编码。 */
export type CapabilityAction = ActionDef & {
  requires_capability?: string
  supported?: boolean
  unsupported_reason?: string
}
export function actionCapabilityState(action: ActionDef | null | undefined) {
  const a = action as CapabilityAction | null | undefined
  const capability = String(a?.requires_capability ?? '').trim()
  const missing = Boolean(capability) && a?.supported === false
  return {
    missing,
    capability,
    reason: String(a?.unsupported_reason ?? '').trim(),
  }
}

/* ================================================================ task drawer */
/** 任务落地后清点一次节点（`POST /api/hosts/<id>/scan`）。
 *
 *  用户视角走查 P1-3：任务 `succeeded`、磁盘上已经有新节点，页面上的「节点 N」
 *  还是旧数字，点「刷新」也不变 —— 只有 scan 会把内核产物写回 DB 快照。
 *  建节点表单（`NodeSchemaForm`）建完已经这么做，**任务这条路以前没有**。
 *
 *  只在"改节点的动作"成功后才扫（`node.*`），服务重启之类不扫；清点失败也
 *  不影响任务结果（页面下一次手动刷新仍然能读到）。
 */
export async function rescanHost(hostId?: string | null): Promise<void> {
  try {
    await api.post(`/api/hosts/${encodeURIComponent(hostId || 'local')}/scan`)
  } catch { /* 清点失败不影响任务结果 */ }
}

/** 任务抽屉：实时跟任务与日志；**任务落地时回调一次**（`onSettled`）。
 *
 *  落地时先按动作类型决定要不要清点节点，再把任务交给页面（页面自己决定
 *  重读哪一块数据；`KernelWorkspace` 只重读节点表，不整页 setLoading，
 *  否则会把正在看的这个抽屉卸掉）。 */
export function TaskDrawer({ taskId, onClose, onSettled }: {
  taskId: string | null
  onClose: () => void
  /** 任务进入终态时回调一次（成功/失败都调；扫不扫由动作类型决定） */
  onSettled?: (task: TaskRow) => void
}) {
  const [task, setTask] = useState<TaskRow | null>(null)
  const [logs, setLogs] = useState<{ seq: number; stream: string; line: string }[]>([])
  const [err, setErr] = useState('')
  const boxRef = useRef<HTMLDivElement | null>(null)
  const seqRef = useRef(0)
  /** 已经"落地处理"过的任务 id：轮询是每 0.9s/4s 一轮，只处理第一次。 */
  const settledRef = useRef('')
  // 回调放进 ref：父组件用内联函数传进来时，不会因为身份变化重启轮询
  const settledCbRef = useRef(onSettled)
  useEffect(() => { settledCbRef.current = onSettled }, [onSettled])

  useEffect(() => {
    if (!taskId) { setTask(null); setLogs([]); seqRef.current = 0; return }
    let stop = false
    let timer: number | undefined

    const tick = async () => {
      if (stop) return
      try {
        const t = await api.get<TaskRow>(`/api/tasks/${taskId}`)
        setTask(t)
        const r = await api.get<{ entries: { seq: number; stream: string; line: string }[] }>(
          `/api/tasks/${taskId}/logs?after=${seqRef.current}&limit=1000`)
        if (r.entries?.length) {
          seqRef.current = r.entries[r.entries.length - 1].seq
          setLogs((v) => [...v, ...r.entries].slice(-4000))
        }
        const running = ['queued', 'dispatched', 'running'].includes(t.state)
        // 终态只处理一次：建/删节点的任务成功后先清点，再让页面重读节点表。
        // 只对**刚结束**的节点任务扫（5 分钟内）：翻历史任务时不该再跑一次 kctl 清点。
        if (!running && settledRef.current !== t.id) {
          settledRef.current = t.id
          const endedAt = Number(t.ended_at ?? 0)
          const fresh = !endedAt || Date.now() / 1000 - endedAt < 300
          if (fresh && t.state === 'succeeded' && /^node\./.test(String(t.action || ''))) {
            await rescanHost(t.host_id)
          }
          settledCbRef.current?.(t)
        }
        timer = window.setTimeout(tick, running ? 900 : 4000)
      } catch (e) {
        setErr(e instanceof Error ? e.message : String(e))
        timer = window.setTimeout(tick, 3000)
      }
    }
    void tick()
    return () => { stop = true; if (timer) window.clearTimeout(timer) }
  }, [taskId])

  useEffect(() => {
    if (boxRef.current) boxRef.current.scrollTop = boxRef.current.scrollHeight
  }, [logs.length])

  if (!taskId) return null
  const running = task ? ['queued', 'dispatched', 'running'].includes(task.state) : true

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/50 backdrop-blur-sm">
      <div className="animate-in flex h-full w-full max-w-2xl flex-col border-l border-line bg-surface shadow-2xl">
        <div className="flex items-start justify-between gap-3 border-b border-line px-4 py-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Terminal size={15} className="text-muted" />
              <div className="truncate text-sm font-semibold">{task?.title ?? '任务'}</div>
              {task && <TaskStateBadge state={task.state} />}
            </div>
            <div className="mt-1 truncate font-mono text-[11px] text-muted">
              {task?.action} · {task?.host_name ?? task?.host_id ?? '—'}
              {task?.project_id ? ` · ${task.project_id}` : ''}
              {task?.role ? ` · ${task.role}` : ''} · {taskId}
            </div>
          </div>
          <button className="btn-ghost btn-sm" onClick={onClose}><X size={16} /></button>
        </div>

        {task && (
          <div className="space-y-2 border-b border-line px-4 py-3">
            <div className="flex items-center gap-3">
              <Progress value={task.progress ?? 0}
                tone={task.state === 'failed' ? 'bad' : task.state === 'succeeded' ? 'ok' : 'accent'} />
              <span className="shrink-0 font-mono text-[11px] text-muted">{task.progress ?? 0}%</span>
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
              <span>创建 {fmtTime(task.created_at)}</span>
              {task.started_at && <span>开始 {fmtTime(task.started_at)}</span>}
              {task.ended_at && <span>结束 {fmtTime(task.ended_at)}</span>}
              {task.exit_code != null && <span>退出码 {task.exit_code}</span>}
            </div>
            {task.error && (
              <div className="tone-danger tone-panel rounded-md border px-2.5 py-2 text-[11.5px] leading-relaxed">
                {task.error}
              </div>
            )}
          </div>
        )}

        <div ref={boxRef}
          className="code-block flex-1 overflow-auto scroll-thin px-3 py-2 font-mono text-[11.5px] leading-[1.55]">
          {logs.length === 0 && (
            <div className="p-3 text-muted">{running ? '等待代理输出…' : '没有日志输出'}</div>
          )}
          {logs.map((l) => (
            <div key={l.seq} className={clsx(
              'whitespace-pre-wrap break-all',
              l.stream === 'stderr' ? 'text-code-err'
                : l.stream === 'meta' ? 'text-code-meta'
                  : l.stream === 'progress' ? 'text-code-progress'
                    : 'text-code-ink')}>
              <span className="mr-2 select-none text-code-dim">{String(l.seq).padStart(4, '0')}</span>
              {l.line}
            </div>
          ))}
          {running && <div className="motion-pulse mt-1 text-code-ok">▌</div>}
        </div>

        {err && <div className="tone-danger border-t border-line px-4 py-2 text-[11px]">{err}</div>}

        <div className="flex items-center justify-between border-t border-line px-4 py-2.5">
          <div className="flex items-center gap-1.5 text-[11px] text-muted">
            {running && <span className="motion-pulse h-1.5 w-1.5 rounded-full bg-info" />}
            {running ? '实时输出中 — 关闭窗口不会中断任务' : '任务已结束'}
          </div>
          <div className="flex gap-2">
            {running && (
              <button className="btn-outline btn-sm" onClick={async () => {
                try { await api.post(`/api/tasks/${taskId}/cancel`); } catch { /* ignore */ }
              }}>取消任务</button>
            )}
            <button className="btn-primary btn-sm" onClick={onClose}>关闭</button>
          </div>
        </div>
      </div>
    </div>
  )
}

/* ================================================================ action runner */
export function ActionRunner({
  open, onClose, action, projectId, role, hosts, defaultHostId, onDispatched,
  initialValues,
}: {
  open: boolean
  onClose: () => void
  action: ActionDef | null
  projectId: string
  role?: string
  hosts: Host[]
  defaultHostId?: string
  onDispatched?: (taskId: string) => void
  /** 打开时预填的参数（例：Argo 卡片上的「停止」要把这条隧道的 name 带进来）。
   *  用 JSON 做依赖键：父组件每次渲染新建一个对象不会把用户已经改的值冲掉。 */
  initialValues?: Record<string, unknown>
}) {
  const { push } = useToast()
  const [hostId, setHostId] = useState(defaultHostId ?? '')
  const [values, setValues] = useState<Record<string, unknown>>({})
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  /** 「高级参数」是否展开：默认折叠 —— 用户日常只该看见 2 个框。 */
  const [showAdvanced, setShowAdvanced] = useState(false)
  const initKey = JSON.stringify(initialValues ?? {})

  useEffect(() => {
    if (!open) return
    setValues(initKey && initKey !== '{}' ? JSON.parse(initKey) : {})
    setConfirmed(false)
    setErr('')
    setBusy(false)
    setShowAdvanced(false)
    setHostId(defaultHostId ?? hosts.find((h) => h.online)?.id ?? hosts[0]?.id ?? '')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, action?.id, defaultHostId, hosts, initKey])

  const targetHosts = useMemo(() => {
    if (!action) return hosts
    return hosts.filter((h) => {
      if (action.role === 'any') return true
      return h.cores?.some((c) => c.project_id === projectId && c.role === action.role)
        || true
    })
  }, [hosts, action, projectId])

  if (!open || !action) return null

  // manifest 声明的参数（advanced / show_if 由 `lib/actionParams.ts` 的统一口径算）
  const paramSpec = (action.params ?? {}) as Record<string, ParamSpec>
  const parts = splitParams(paramSpec, values)
  const needsConfirm = action.requires_confirm
  const capState = actionCapabilityState(action)
  /** 能不能点：host 选好、需要确认的已勾选、内核能力不缺。
   *  loading 的禁用由 AsyncButton 自己管（宽度不变 + pointer-events:none）。 */
  const canRun = Boolean(hostId) && (!needsConfirm || confirmed) && !capState.missing

  const run = async (): Promise<boolean> => {
    if (capState.missing) {
      const msg = capState.reason || `缺少内核能力 ${capState.capability}`
      setErr(msg)
      push('err', msg)
      throw new Error(msg)
    }
    setBusy(true)
    setErr('')
    try {
      // 默认值**照常提交**：折叠在「高级」里、或被 show_if 藏起来的参数，
      // 它的清单默认值仍然要出现在 payload 里（契约 §1.4）。
      const payload: Record<string, unknown> = collectParams(paramSpec, values)
      const res = await api.post<{ task_id: string; backup?: { path: string } | null }>('/api/actions', {
        host_id: hostId,
        project_id: projectId,
        action_id: action.id,
        role: action.role === 'any' ? (role ?? values.role ?? null) : action.role,
        params: payload,
        confirm: needsConfirm ? action.id : undefined,
        title: action.title,
      })
      push('ok', res.backup?.path
        ? `任务已创建：${res.task_id} · 执行前快照已存到 ${res.backup.path}`
        : `任务已创建：${res.task_id}`)
      onDispatched?.(res.task_id)
      onClose()
      return true
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      setErr(msg)
      push('err', `任务没有创建成功：${msg}`)
      throw new Error(msg)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} title={
      <div className="flex flex-wrap items-center gap-2">
        <span>{action.title}</span>
        <RiskBadge risk={action.risk} />
        <ConfidenceBadge confidence={action.confidence} />
      </div>
    } footer={
      <>
        <button className="btn-outline" onClick={onClose} disabled={busy}>取消</button>
        <AsyncButton variant="primary" icon={<Play size={14} />} disabled={!canRun}
          title={canRun ? '创建任务' : '先选目标主机并按需确认'}
          successLabel="已创建"
          onAction={run}>
          执行
        </AsyncButton>
      </>
    }>
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-elevated/60 px-3 py-2 text-[11.5px] leading-relaxed text-muted">
          <Terminal size={12} className="shrink-0" />
          <span className="min-w-0">
            非交互动作：填写参数后由任务执行器运行，<b className="text-ink">不需要控制台</b>。
          </span>
          {action.id.endsWith('.batch') && <Badge tone="info">批量</Badge>}
        </div>

        {action.description && (
          <div className="rounded-lg border border-line bg-elevated/60 px-3 py-2.5 text-[12px] leading-relaxed text-muted">
            {action.description}
          </div>
        )}

        {capState.missing && (
          <div className="tone-warn tone-panel flex items-start gap-2 rounded-lg border px-3 py-2.5 text-[12px] leading-relaxed">
            <CircleSlash size={14} className="mt-0.5 shrink-0" />
            <div className="min-w-0">
              <div className="font-medium text-ink">此动作在当前内核上不可用，按钮已禁用</div>
              <div className="mt-0.5 text-muted">
                缺少内核能力 <code className="font-mono">{capState.capability}</code>。
                {capState.reason ? ` ${capState.reason}` : ''}
              </div>
              <div className="mt-0.5 text-faint">
                这是后端按内核自己的能力表判定的；请改用「原生菜单」在控制台里执行，或先升级内核。
              </div>
            </div>
          </div>
        )}

        <ImpactPreview action={action} />

        {action.requires_backup && (
          <div className="tone-warn tone-panel flex items-start gap-2 rounded-lg border px-3 py-2.5 text-[12px] leading-relaxed">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <div>
              这条动作标了「执行前必须先备份」。<b className="text-ink">PCC 会在派发前自动打一次配置快照</b>
              （归档本页所属项目本角色的安装目录与配置目录），快照失败就<b className="text-ink">直接拒绝执行</b>，
              不会带病往下走。归档路径会写进任务日志，恢复入口在「内核 → 配置 → 备份归档」。
              <Help what="这是 PCC 自己的退路，不替代内核脚本自带的备份（多数卸载脚本还会另存到 /root 或 /tmp）。" />
            </div>
          </div>
        )}

        <Field label="目标主机" required>
          <select className="input" value={hostId} onChange={(e) => setHostId(e.target.value)}>
            <option value="">— 选择主机 —</option>
            {targetHosts.map((h) => (
              <option key={h.id} value={h.id} disabled={!h.online}>
                {h.name} {h.online ? '' : '(离线)'} · {h.address || h.ipv4 || ''}
              </option>
            ))}
          </select>
        </Field>

        {(parts.main.length > 0 || parts.advanced.length > 0) && (
          <div className="space-y-3 rounded-lg border border-line p-3">
            {parts.main.length > 0 && (
              <>
                <div className="label">参数</div>
                {parts.main.map(([name, def]) => (
                  <ParamInput key={name} name={name} def={def}
                    value={values[name]} onChange={(v) => setValues((s) => ({ ...s, [name]: v }))} />
                ))}
              </>
            )}
            {parts.hasAdvanced && (
              <div className={parts.main.length ? 'border-t border-line pt-3' : ''}>
                <button type="button" className="flex w-full items-center justify-between gap-2 text-left"
                  onClick={() => setShowAdvanced((v) => !v)}>
                  <span className="flex items-center gap-1.5 text-[12px] font-medium text-muted">
                    <SlidersHorizontal size={13} />
                    {showAdvanced ? '收起高级参数' : `高级参数（${parts.advanced.length} 项，不用展开也能执行）`}
                  </span>
                  <span className="text-[11px] text-faint">{showAdvanced ? '▾' : '▸'}</span>
                </button>
                {showAdvanced && (
                  <div className="mt-3 space-y-3">
                    {parts.advanced.length === 0 && (
                      <div className="text-[11.5px] text-faint">
                        这一项此刻没有可调的参数（有些参数只在特定模式下出现）。
                      </div>
                    )}
                    {parts.advanced.map(([name, def]) => (
                      <ParamInput key={name} name={name} def={def}
                        value={values[name]} onChange={(v) => setValues((s) => ({ ...s, [name]: v }))} />
                    ))}
                    <div className="text-[11px] text-faint">
                      默认值会照常提交；折叠起来不会改变执行结果。
                    </div>
                  </div>
                )}
              </div>
            )}
            {parts.hasHidden && showAdvanced && (
              <div className="text-[11px] text-faint">
                还有 {parts.hidden.map(([n]) => PARAM_LABELS[n] ?? n).join('、')} 当前不显示
                （由其它参数的取值决定，例如 mode=named 才需要 token）。
              </div>
            )}
          </div>
        )}

        {needsConfirm && (
          <label className="tone-danger tone-panel flex cursor-pointer items-start gap-2 rounded-lg border px-3 py-2.5">
            <input type="checkbox" className="mt-0.5" checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)} />
            <span className="text-[12px] leading-relaxed">
              我确认这是 <b>{action.risk === 'critical' ? '极高风险' : '高风险'}</b> 操作，
              且已核对目标主机、项目与角色。
            </span>
          </label>
        )}

        {err && (
          <div className="tone-danger tone-panel rounded-lg border px-3 py-2 text-[12px]">
            {err}
          </div>
        )}
      </div>
    </Modal>
  )
}

/* ------------------------------------------------------------------ 影响预览 */
/** 确认弹窗里的"会删什么 / 不会动什么"。
 *
 *  数据来自 manifest 的 action.impact（逐条摘自上内核自己的卸载脚本的清单），
 *  这里只负责显示 —— 不在前端推断任何删除范围。
 *
 *  2026-12-07 用户决策：卸载不再提供"保留客户端文件 / 保留节点文件"选项。
 *  顶部的 note 是四个内核统一的一句话口径；下面的"不会动"只列**别人的/共用的**
 *  东西（外部证书、公共分享服务、其它内核），不再是"给你留了客户端文件"。 */
export function ImpactPreview({ action }: { action: ActionDef }) {
  const deletes = action.impact?.deletes ?? []
  const keeps = action.impact?.keeps ?? []
  // api.ts 由并发改动维护：这里只读一个可选扩展字段，不用改公共类型。
  const note = (action.impact as { note?: string } | undefined)?.note ?? ''
  if (!deletes.length && !keeps.length && !note) return null
  return (
    <div className="tone-danger tone-panel rounded-lg border">
      <div className="tone-danger flex items-center gap-1.5 border-b px-3 py-2 text-[12px] font-medium">
        <AlertTriangle size={13} className="shrink-0" /> 影响预览

      </div>
      {note && (
        <div className="border-b border-current/20 px-3 py-2 text-[11.5px] leading-relaxed text-muted">
          {note}
        </div>
      )}
      <div className="grid gap-3 p-3 sm:grid-cols-2">
        <div>
          <div className="tone-danger mb-1 flex items-center gap-1 text-[11px] font-medium">
            <Trash2 size={11} /> 会删除
          </div>
          {deletes.length ? (
            <ul className="space-y-1">
              {deletes.map((d, i) => (
                <li key={i} className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-muted">
                  <span className="bg-danger/70 mt-1.5 h-1 w-1 shrink-0 rounded-full" />
                  <span className="min-w-0 break-words">{d}</span>
                </li>
              ))}
            </ul>
          ) : (
            <div className="text-[11.5px] text-faint">清单未登记</div>
          )}
        </div>
        <div>
          <div className="tone-ok mb-1 flex items-center gap-1 text-[11px] font-medium">
            <CheckCircle2 size={11} /> 不会动（不属于它 / 共用）
          </div>
          {keeps.length ? (
            <ul className="space-y-1">
              {keeps.map((k, i) => (
                <li key={i} className="flex items-start gap-1.5 text-[11.5px] leading-relaxed text-muted">
                  <span className="bg-ok/70 mt-1.5 h-1 w-1 shrink-0 rounded-full" />
                  <span className="min-w-0 break-words">{k}</span>
                </li>
              ))}
            </ul>
          ) : (
            <div className="text-[11.5px] text-faint">清单未登记</div>
          )}
        </div>
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ param widgets */
/** 常见参数的中文名；未登记的保留原始 key（不让用户猜）。
 *  argo 那套（name/port/mode/token/domain/proto/timeout/host/path/node/project/service）
 *  的标签与纯逻辑放在 `lib/actionParams.ts`，这里只补内核动作的历史词表。 */
const PARAM_LABELS: Record<string, string> = {
  ...PARAM_LABELS_BASE,
  protocol: '协议',
  port: '端口',
  port_start: '起始端口',
  port_end: '结束端口',
  port_base: '基础端口',
  port_range: '端口数量',
  server_addr: '服务器地址',
  listen_addr: '监听地址',
  domain: '域名',
  cert: '证书方案',
  cert_mode: '证书方案',
  cdn_domain: 'CDN 域名',
  transport: '传输方式',
  dry_run: '仅预览（不落盘）',
  force: '强制重建',
  only: '只处理指定项',
  ech: '启用 ECH',
  vmess: '生成 VMess',
  mkcp: '生成 mKCP',
  gen_ids: '重新生成 ID',
  no_share: '不生成分享',
  reality_dest: 'Reality 伪装目标',
  tier: '档位',
  specs: '自定义规格',
  host_id: '目标主机',
  role: '角色',
  node_id: '节点',
  name: '名称',
  node_key: '节点标识',
  proxy: '代理出口',
}

function ParamInput({ name, def, value, onChange }:
  { name: string; def: ParamSpec; value: unknown; onChange: (v: unknown) => void }) {
  const label = PARAM_LABELS[name] ?? name
  const rawHint = PARAM_LABELS[name] ? name : undefined
  if (def.kind === 'enum') {
    return (
      <Field label={label} required={def.required} hint={[rawHint, def.hint].filter(Boolean).join(' · ') || undefined}>
        <select className="input" value={String(value ?? def.default ?? '')}
          onChange={(e) => onChange(e.target.value)}>
          <option value="">— 选择 —</option>
          {(def.values ?? []).map((v) => <option key={v} value={v}>{v}</option>)}
        </select>
      </Field>
    )
  }
  if (def.kind === 'bool') {
    return (
      <div className="flex items-center justify-between gap-3">
        <div className="text-xs font-medium text-muted">{label}</div>
        <Toggle checked={Boolean(value ?? def.default)} onChange={onChange} />
      </div>
    )
  }
  if (def.kind === 'multiline') {
    return (
      <Field label={label} required={def.required} hint={[rawHint, def.hint].filter(Boolean).join(' · ') || undefined}>
        <textarea className="input min-h-[120px] font-mono text-[12px]" value={String(value ?? '')}
          onChange={(e) => onChange(e.target.value)} />
      </Field>
    )
  }
  if (def.multiple) {
    const text = Array.isArray(value) ? (value as string[]).join('\n') : String(value ?? '')
    return (
      <Field label={`${label}（每行一个）`} required={def.required}>
        <textarea className="input min-h-[72px] font-mono text-[12px]" value={text}
          onChange={(e) => onChange(e.target.value.split('\n').map((s) => s.trim()).filter(Boolean))} />
      </Field>
    )
  }
  const type = def.kind === 'int' || def.kind === 'port' ? 'number' : 'text'
  return (
    <Field label={label} required={def.required}
      hint={[def.kind === 'port' ? '1-65535' : def.kind === 'path' ? '必须是绝对路径' : '', rawHint]
        .filter(Boolean).join(' · ') || undefined}>
      <input className="input" type={type} value={String(value ?? def.default ?? '')}
        placeholder={def.default != null ? String(def.default) : ''}
        onChange={(e) => onChange(def.kind === 'int' || def.kind === 'port'
          ? (e.target.value === '' ? '' : Number(e.target.value))
          : e.target.value)} />
    </Field>
  )
}

/* ================================================================ quick task badge */
export function TaskBadge({ taskId }: { taskId: string | null }) {
  if (!taskId) return null
  return <Badge tone="info">任务 {taskId.slice(-6)}</Badge>
}
