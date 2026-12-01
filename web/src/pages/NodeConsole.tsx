import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { AlertTriangle, Play, RefreshCw, SquareTerminal, X } from 'lucide-react'
import { api } from '../lib/api'
import {
  Badge, Card, CardHeader, EmptyState, Field, RiskBadge, Spinner, useToast,
} from '../components/ui'
import Terminal, { type PtyHello } from '../components/Terminal'

/* ------------------------------------------------------------------ 局部接口（不写入 api.ts） */
interface ExecInfo {
  transport: string
  reachable_via?: string
  detail?: string
}
interface PtyHost {
  id: string
  name: string
  kind?: string
  online: boolean
  address?: string | null
  ipv4?: string | null
  os?: string | null
  exec?: ExecInfo | null
}
interface PtyParamDef {
  kind: string
  required?: boolean
  values?: string[]
  default?: unknown
  min?: number
  max?: number
  maxlen?: number
  multiple?: boolean
  presets?: Record<string, string>
  hint?: string
}
interface PtyAction {
  project_id: string
  project_name: string
  kind: string
  action_id: string
  title: string
  role: string
  risk: string
  description: string
  params: Record<string, PtyParamDef>
}
interface PtySessionCreated {
  session_id: string
  ticket: string
  ws: string
  cols: number
  rows: number
  action: { project_id: string; action_id: string; title: string }
  host: { id: string; name: string }
  where: { supported: boolean; detail: string }
}
interface PtySessionRow {
  id: string
  host: string
  project_id: string
  action_id: string
  created_at: number
  running: boolean
  exit_code: number | null
  pid: number | null
}

/* ------------------------------------------------------------------ 表单初始值 */
function defaultValues(action: PtyAction): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [name, def] of Object.entries(action.params ?? {})) {
    if (def.kind === 'bool') out[name] = Boolean(def.default)
    else if (def.default !== undefined && def.default !== null && def.default !== '') out[name] = def.default
    else out[name] = ''
  }
  return out
}

/** 空值交给后端补默认值；bool 必须显式发送（false 有意义）。 */
function payloadOf(values: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(values)) {
    if (typeof v === 'boolean') out[k] = v
    else if (v !== '' && v !== null && v !== undefined) out[k] = v
  }
  return out
}

/* ================================================================== page */
export default function NodeConsole() {
  const { push } = useToast()

  const [hosts, setHosts] = useState<PtyHost[]>([])
  const [actions, setActions] = useState<PtyAction[]>([])
  const [sessions, setSessions] = useState<PtySessionRow[]>([])
  const [loading, setLoading] = useState(true)
  const [loadErr, setLoadErr] = useState('')

  const [hostId, setHostId] = useState('')
  const [picked, setPicked] = useState<{ projectId: string; actionId: string } | null>(null)
  const [values, setValues] = useState<Record<string, unknown>>({})

  const [session, setSession] = useState<PtySessionCreated | null>(null)
  const [pid, setPid] = useState<number | null>(null)
  const [exitCode, setExitCode] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [openErr, setOpenErr] = useState('')
  const [confirmed, setConfirmed] = useState(false)

  /* ---------------------------------------------------------------- data */
  const loadSessions = useCallback(async () => {
    try {
      const r = await api.get<{ sessions: PtySessionRow[] }>('/api/pty/sessions')
      setSessions((r.sessions ?? []).filter((s) => s.running))
    } catch {
      /* 列表只是辅助信息，失败不打扰用户 */
    }
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    setLoadErr('')
    try {
      const [hr, ar] = await Promise.all([
        api.get<{ hosts: PtyHost[] }>('/api/hosts'),
        api.get<{ actions: PtyAction[] }>('/api/pty/actions'),
      ])
      const usable = (hr.hosts ?? []).filter((h) => !!h.exec)
      setHosts(usable)
      setActions(ar.actions ?? [])
      setHostId((cur) => (cur && usable.some((h) => h.id === cur) ? cur : usable[0]?.id ?? ''))
      void loadSessions()
    } catch (e) {
      setLoadErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [loadSessions])

  useEffect(() => {
    void load()
  }, [load])

  /* 页面卸载时收尾：终端已经没法再交互，留着只会占服务端会话名额。 */
  const liveSidRef = useRef<string | null>(null)
  useEffect(() => {
    liveSidRef.current = session?.session_id ?? null
  }, [session])
  useEffect(() => () => {
    const sid = liveSidRef.current
    if (sid) void api.del(`/api/pty/sessions/${sid}`).catch(() => {})
  }, [])

  const host = hosts.find((h) => h.id === hostId) ?? null

  const groups = useMemo(() => {
    const map = new Map<string, { id: string; name: string; kind: string; items: PtyAction[] }>()
    for (const a of actions) {
      let g = map.get(a.project_id)
      if (!g) {
        g = { id: a.project_id, name: a.project_name, kind: a.kind, items: [] }
        map.set(a.project_id, g)
      }
      g.items.push(a)
    }
    return Array.from(map.values())
  }, [actions])

  const action = useMemo(
    () => actions.find((a) => a.project_id === picked?.projectId && a.action_id === picked?.actionId) ?? null,
    [actions, picked],
  )

  const pickAction = (a: PtyAction) => {
    setPicked({ projectId: a.project_id, actionId: a.action_id })
    setValues(defaultValues(a))
    setConfirmed(false)
    setOpenErr('')
  }

  /** 高风险动作必须显式确认：后端要求带 confirm=action_id，否则 428。 */
  const needsConfirm = !!action && (action.risk === 'high' || action.risk === 'critical')

  /* ---------------------------------------------------------------- 打开终端 */
  const openTerminal = async () => {
    if (!host || !action) return
    if (needsConfirm && !confirmed) return
    setBusy(true)
    setOpenErr('')
    try {
      if (session) {
        try {
          await api.del(`/api/pty/sessions/${session.session_id}`)
        } catch {
          /* 旧会话可能已自行结束 */
        }
        setSession(null)
      }
      const created = await api.post<PtySessionCreated>('/api/pty/sessions', {
        host_id: host.id,
        project_id: action.project_id,
        action_id: action.action_id,
        params: payloadOf(values),
        cols: 100,
        rows: 30,
        confirm: needsConfirm ? action.action_id : undefined,
      })
      setPid(null)
      setExitCode(null)
      setConfirmed(false)
      setSession(created)
      push('ok', '终端已启动')
      void loadSessions()
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      setOpenErr(msg)
      push('err', msg)
    } finally {
      setBusy(false)
    }
  }

  const endCurrent = async () => {
    if (!session) return
    try {
      await api.del(`/api/pty/sessions/${session.session_id}`)
      push('ok', '已请求结束会话')
      void loadSessions()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }

  const endOther = async (sid: string) => {
    try {
      await api.del(`/api/pty/sessions/${sid}`)
      push('ok', '已结束会话')
      void loadSessions()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    }
  }

  const onHello = (h: PtyHello) => setPid(h.pid)

  const onExit = (code: number) => {
    setExitCode(code)
    void loadSessions()
  }

  /* ---------------------------------------------------------------- render */
  if (loading) {
    return (
      <div className="flex items-center justify-center gap-3 py-24 text-sm text-muted">
        <Spinner /> 正在读取可用主机与交互动作…
      </div>
    )
  }

  if (loadErr) {
    return (
      <Card className="mx-auto mt-10 max-w-lg">
        <CardHeader title="无法加载交互终端" subtitle="控制中心当前没有返回可用数据" />
        <div className="space-y-3 p-4">
          <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[12px] leading-relaxed text-red-300">
            {loadErr}
          </div>
          <button className="btn-outline btn-sm" onClick={() => void load()}>
            <RefreshCw size={13} /> 重试
          </button>
        </div>
      </Card>
    )
  }

  return (
    <div className="flex flex-col gap-4 lg:h-[calc(100vh-6.5rem)] lg:min-h-[34rem]">
      <div className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[minmax(0,23rem)_minmax(0,1fr)]">
        {/* ---------------- 左：主机 + 动作 + 参数 ---------------- */}
        <div className="flex min-h-0 flex-col gap-3 overflow-y-auto pr-0.5 scroll-thin">
          <Card>
            <CardHeader
              title="目标主机"
              subtitle="仅显示已配置执行方式的主机"
              right={<Badge tone="neutral">{hosts.length}</Badge>}
            />
            <div className="space-y-2 p-3">
              {hosts.length === 0 ? (
                <div className="text-[11.5px] leading-relaxed text-muted">
                  没有可用于终端的主机。请先在「主机管理」中配置本机或 SSH 执行方式。
                </div>
              ) : (
                <>
                  <Field label="主机" required>
                    <select className="input" value={hostId} onChange={(e) => setHostId(e.target.value)}>
                      {hosts.map((h) => (
                        <option key={h.id} value={h.id}>
                          {h.name}
                          {h.online ? '' : '（Agent 离线）'}
                        </option>
                      ))}
                    </select>
                  </Field>
                  {host && (
                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted">
                      {host.online ? <Badge tone="ok" dot>在线</Badge> : <Badge tone="warn" dot>离线</Badge>}
                      <span className="truncate">{host.ipv4 || host.address || host.os || '—'}</span>
                      {host.exec?.detail && <span className="truncate">· {host.exec.detail}</span>}
                    </div>
                  )}
                </>
              )}
            </div>
          </Card>

          <Card className="min-h-0">
            <CardHeader
              title="交互动作"
              subtitle="按项目分组，点选后可在终端里完成真实菜单"
              right={<Badge tone="neutral">{actions.length}</Badge>}
            />
            <div className="space-y-3 p-3">
              {groups.length === 0 && (
                <EmptyState title="没有可用的交互动作" hint="后端清单里还没有登记 pty 类型的动作。" />
              )}
              {groups.map((g) => (
                <div key={g.id}>
                  <div className="mb-1.5 flex items-center gap-1.5 px-0.5">
                    <span className="text-[11px] font-semibold text-muted">{g.name}</span>
                    <span className="text-[10px] uppercase tracking-wider text-muted/60">{g.kind}</span>
                  </div>
                  <div className="space-y-1.5">
                    {g.items.map((a) => {
                      const active = picked?.projectId === a.project_id && picked?.actionId === a.action_id
                      return (
                        <button
                          key={`${a.project_id}/${a.action_id}`}
                          onClick={() => pickAction(a)}
                          className={clsx(
                            'block w-full rounded-lg border px-2.5 py-2 text-left transition-colors',
                            active ? 'border-accent bg-accent/8' : 'border-line hover:bg-elevated/60',
                          )}
                        >
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className={clsx('text-[12.5px] font-medium', active && 'text-accent')}>
                              {a.title}
                            </span>
                            <RiskBadge risk={a.risk} />
                          </div>
                          {a.description && (
                            <div className="mt-0.5 line-clamp-2 text-[11px] leading-relaxed text-muted">
                              {a.description}
                            </div>
                          )}
                        </button>
                      )
                    })}
                  </div>
                </div>
              ))}
            </div>
          </Card>

          <Card>
            <CardHeader title="参数与启动" subtitle="打开终端前可先把菜单要问的参数填好" />
            <div className="space-y-3 p-3">
              {!action ? (
                <div className="text-[11.5px] leading-relaxed text-muted">
                  先在上方选择一台主机和一个交互动作。
                </div>
              ) : (
                <>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <SquareTerminal size={13} className="text-muted" />
                    <span className="text-[12px] font-medium">{action.title}</span>
                    <RiskBadge risk={action.risk} />
                  </div>

                  {Object.keys(action.params ?? {}).length === 0 ? (
                    <div className="text-[11.5px] leading-relaxed text-muted">
                      这个动作没有参数，打开终端后按菜单提示操作即可。
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {Object.entries(action.params).map(([name, def]) => (
                        <ParamField
                          key={name}
                          name={name}
                          def={def}
                          value={values[name]}
                          onChange={(v) => setValues((s) => ({ ...s, [name]: v }))}
                        />
                      ))}
                    </div>
                  )}

                  {needsConfirm && (
                    <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-red-500/30 bg-red-500/8 px-2.5 py-2">
                      <input
                        type="checkbox"
                        className="mt-0.5 h-3.5 w-3.5 accent-red-500"
                        checked={confirmed}
                        onChange={(e) => setConfirmed(e.target.checked)}
                      />
                      <span className="text-[11.5px] leading-relaxed">
                        我确认这是 <b>{action.risk === 'critical' ? '极高风险' : '高风险'}</b> 操作，
                        且已核对目标主机与项目。
                      </span>
                    </label>
                  )}

                  {openErr && (
                    <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-2.5 py-2 text-[11.5px] leading-relaxed text-red-300">
                      {openErr}
                    </div>
                  )}

                  <button
                    className="btn-primary w-full"
                    onClick={() => void openTerminal()}
                    disabled={busy || !hostId || (needsConfirm && !confirmed)}
                  >
                    {busy ? <Spinner /> : <Play size={13} />} 打开终端
                  </button>
                  <div className="text-[10.5px] leading-relaxed text-muted/80">
                    终端只能运行清单里登记的交互菜单，不会给你一个任意 shell。
                  </div>
                </>
              )}
            </div>
          </Card>

          {sessions.length > 0 && (
            <Card>
              <CardHeader
                title="运行中的终端"
                subtitle="其他标签页打开的终端会话可在这里结束"
                right={<Badge tone="info">{sessions.length}</Badge>}
              />
              <div className="divide-y divide-line/70">
                {sessions.map((s) => (
                  <div key={s.id} className="flex items-center gap-2 px-3 py-2">
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[11.5px] font-medium">
                        {s.host} · {s.action_id}
                      </div>
                      <div className="truncate font-mono text-[10px] text-muted">
                        {s.id} {s.pid != null ? `· pid ${s.pid}` : ''}
                      </div>
                    </div>
                    <button className="btn-ghost btn-sm" onClick={() => void endOther(s.id)} title="结束会话">
                      <X size={13} />
                    </button>
                  </div>
                ))}
              </div>
            </Card>
          )}
        </div>

        {/* ---------------- 右：终端 ---------------- */}
        <Card className="flex min-h-[60vh] flex-col overflow-hidden lg:min-h-0">
          {session ? (
            <>
              <CardHeader
                title={session.host.name}
                subtitle={
                  <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                    <span>执行位置：{session.where.detail}</span>
                    <span>· 会话 pid {pid ?? '—'}</span>
                  </span>
                }
                right={
                  <div className="flex items-center gap-1.5">
                    {session.where.supported
                      ? <Badge tone="ok" dot>终端就绪</Badge>
                      : <Badge tone="warn">执行方式受限</Badge>}
                    <button className="btn-outline btn-sm" onClick={() => void endCurrent()}>
                      结束会话
                    </button>
                  </div>
                }
              />
              <div className="min-h-0 flex-1">
                <Terminal
                  key={session.session_id}
                  wsUrl={session.ws}
                  onHello={onHello}
                  onExit={onExit}
                  onError={(msg) => push('err', msg)}
                />
              </div>
              {exitCode !== null && (
                <div className="flex shrink-0 flex-wrap items-center gap-2 border-t border-line px-3 py-2 text-[11.5px] text-muted">
                  <Badge tone={exitCode === 0 ? 'ok' : 'bad'}>退出码 {exitCode}</Badge>
                  <span>如果刚才创建或删除了节点，请到「节点管理」点击「刷新」查看最新节点列表。</span>
                </div>
              )}
            </>
          ) : (
            <div className="flex h-full min-h-0 flex-col">
              <CardHeader
                title="网页交互终端"
                subtitle="在真实终端里跑原项目的交互菜单"
                right={<Badge tone="neutral">未连接</Badge>}
              />
              <div className="flex flex-1 items-center justify-center">
                <EmptyState
                  icon={<SquareTerminal size={22} />}
                  title="还没有打开终端"
                  hint="在左侧选择主机与交互动作，填写参数后点「打开终端」，即可在这里完成真实菜单交互。"
                />
              </div>
              {exitCode !== null && (
                <div className="flex shrink-0 items-center gap-2 border-t border-line px-3 py-2 text-[11.5px] text-muted">
                  <AlertTriangle size={13} className="text-amber-400" />
                  <span>上一次会话退出码 {exitCode}；如需查看结果，请到「节点管理」刷新节点列表。</span>
                </div>
              )}
            </div>
          )}
        </Card>
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ 参数控件 */
function ParamField({
  name, def, value, onChange,
}: {
  name: string
  def: PtyParamDef
  value: unknown
  onChange: (v: unknown) => void
}) {
  if (def.kind === 'enum') {
    const values = def.values ?? []
    return (
      <Field label={name} required={def.required} hint={def.hint}>
        <select className="input" value={String(value ?? '')} onChange={(e) => onChange(e.target.value)}>
          <option value="">— 选择 —</option>
          {values.map((v) => (
            <option key={v || '__auto'} value={v}>
              {def.presets?.[v] ?? (v || '脚本默认')}
            </option>
          ))}
        </select>
      </Field>
    )
  }

  if (def.kind === 'bool') {
    // 不要套 Field（Field 本身是 <label>，嵌套 label 会让点击被转发两次）。
    return (
      <div>
        <label className="flex cursor-pointer items-center justify-between gap-3 rounded-lg border border-line px-2.5 py-2">
          <span className="text-[12px] font-medium text-muted">{name}</span>
          <input
            type="checkbox"
            className="h-3.5 w-3.5 accent-indigo-500"
            checked={Boolean(value)}
            onChange={(e) => onChange(e.target.checked)}
          />
        </label>
        {def.hint && <div className="mt-1 text-[11px] leading-relaxed text-muted/80">{def.hint}</div>}
      </div>
    )
  }

  if (def.kind === 'multiline' || def.multiple) {
    const text = Array.isArray(value) ? (value as unknown[]).join('\n') : String(value ?? '')
    return (
      <Field label={name} required={def.required} hint={def.hint}>
        <textarea
          className="input min-h-[88px] font-mono text-[12px]"
          value={text}
          onChange={(e) => onChange(def.multiple
            ? e.target.value.split('\n').map((s) => s.trim()).filter(Boolean)
            : e.target.value)}
        />
      </Field>
    )
  }

  const numeric = def.kind === 'int' || def.kind === 'port'
  return (
    <Field
      label={name}
      required={def.required}
      hint={def.hint ?? (def.kind === 'port' ? '1-65535，留空=自动' : undefined)}
    >
      <input
        className="input"
        type={numeric ? 'number' : 'text'}
        min={numeric ? def.min ?? (def.kind === 'port' ? 1 : undefined) : undefined}
        max={numeric ? def.max ?? (def.kind === 'port' ? 65535 : undefined) : undefined}
        value={String(value ?? '')}
        placeholder={def.default != null && def.default !== '' ? String(def.default) : ''}
        onChange={(e) => onChange(numeric
          ? (e.target.value === '' ? '' : Number(e.target.value))
          : e.target.value)}
      />
    </Field>
  )
}
