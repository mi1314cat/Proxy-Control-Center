import React, { useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import {
  AlertTriangle, Ban, CheckCircle2, KeyRound, Plug, Plus, RefreshCw,
  RotateCw, ScrollText, ShieldAlert, Timer, Trash2,
} from 'lucide-react'
import {
  api, fmtTime, timeAgo,
  type McpCall, type McpScope, type McpStatus, type McpToken, type McpTokenSecret,
  type McpTool,
} from '../lib/api'
import {
  Badge, BlankState, Card, CardHeader, CopyButton, Field, IconAction, LoadingState,
  Modal, PageHeader, RiskBadge, RowActions, useToast,
} from '../components/ui'
import { AsyncButton } from '../components/AsyncButton'

/* ==========================================================================
   MCP 接入页

   这一页对应的是"外部 Agent 怎么连进来"：连接信息、凭据（令牌）、调用日志。
   三块都只读后端的真实数据，前端不维护任何第二份工具表 / scope 表配置。

   几个必须如实呈现的现状（别美化）：
   * 令牌**明文只在创建/轮换那一次**出现，列表永远拿不到 secret；
   * 现有 `mcp_tokens` 表没有 expires_at / IP 白名单 / 软吊销列，所以没有
     "有效期"输入框，也没有假的过期时间；
   * 武装（arm）是**高危工具的时间窗**（设计文档 §2.4 R3），不是永久开关：
     到点自动解除，等价命令 `proxyctl mcp token arm --id <id> --minutes 15`；
   * 调用日志来自 `mcp_calls`（30 天清理），来源地址在服务端就只留前两段。
   ========================================================================== */

const SCOPE_LABEL: Record<McpScope, string> = { ro: '只读', rw: '可写', admin: '最高档' }
const SCOPE_HINT: Record<McpScope, string> = {
  ro: '看状态、节点、日志、延迟；不能改任何东西',
  rw: '在只读之上，可以建节点、启停内核、同步已有订阅',
  admin: 'MCP 最高档（与网页登录角色无关）：删节点、安装或升级内核；调用前还必须先武装',
}
const SCOPE_TONE: Record<McpScope, 'ok' | 'info' | 'warn'> = { ro: 'ok', rw: 'info', admin: 'warn' }
const RESULT_LABEL: Record<string, string> = {
  ok: '成功', denied: '被拒绝', error: '失败', timeout: '超时',
  confirm_required: '待确认', suspended: '已熔断',
}
const RESULT_TONE: Record<string, 'ok' | 'warn' | 'bad' | 'info' | 'neutral'> = {
  ok: 'ok', denied: 'warn', error: 'bad', timeout: 'bad',
  confirm_required: 'info', suspended: 'warn',
}
/** 命令原文的兜底：正常情况下用 `/api/mcp/status` 返回的那一份（后端是唯一真源）。 */
const ARM_COMMAND_FALLBACK = 'proxyctl mcp token arm --id <id> --minutes 15'

function errText(e: unknown): string {
  // 后端 message 原文就是要给用户看的东西：不要换成"操作失败"
  if (e instanceof Error && e.message) return e.message
  return String(e)
}

function fmtLeft(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  if (s <= 0) return '已到期'
  const m = Math.floor(s / 60)
  const r = s % 60
  return m > 0 ? `${m} 分 ${r} 秒` : `${r} 秒`
}

function windowText(sec: number): string {
  if (sec >= 3600 && sec % 3600 === 0) return `${sec / 3600} 小时`
  if (sec >= 60 && sec % 60 === 0) return `${sec / 60} 分钟`
  return `${sec} 秒`
}

export default function McpAccess() {
  const { push } = useToast()
  const [status, setStatus] = useState<McpStatus | null>(null)
  const [statusLoading, setStatusLoading] = useState(true)
  const [statusErr, setStatusErr] = useState('')

  const loadStatus = useCallback(async () => {
    setStatusLoading(true)
    try {
      setStatus(await api.get<McpStatus>('/api/mcp/status'))
      setStatusErr('')
    } catch (e) {
      setStatusErr(errText(e))
    } finally {
      setStatusLoading(false)
    }
  }, [])

  useEffect(() => { void loadStatus() }, [loadStatus])

  return (
    <div className="space-y-4 fade-in-150">
      <PageHeader
        title="MCP 接入"
        subtitle="外部 Agent（Claude Desktop、Cursor、自研脚本）用独立令牌调用本机能力的入口"
        badge={<Badge tone="accent">Agent 接入</Badge>}
        actions={
          <button className="btn-outline btn-sm" onClick={() => {
            void loadStatus()
            push('info', '已重新读取端点状态')
          }}>
            <RefreshCw size={13} /> 刷新
          </button>
        }
        help={{
          what: 'MCP 是一个让外部 Agent 调用本机能力的协议端点；它的权限由这里的令牌单独决定，与网页登录会话互不相通。',
        }}
      />
      <ConnectionCard status={status} loading={statusLoading} error={statusErr}
        onRetry={() => void loadStatus()} />
      <TokensCard status={status} onStatusChanged={loadStatus} />
      <CallsCard />
    </div>
  )
}

/* ------------------------------------------------------------------ 连接信息 */
function ConnectionCard({ status, loading, error, onRetry }:
  { status: McpStatus | null; loading: boolean; error: string; onRetry: () => void }) {
  const [showTools, setShowTools] = useState(false)
  const endpoint = status?.endpoint

  // 配置示例：Claude Desktop / Cursor 都能直接粘的 mcpServers 形态。
  // token 一定是占位符 —— 明文只存在于创建/轮换那一次的响应里。
  const config = useMemo(() => JSON.stringify({
    mcpServers: {
      pcc: {
        url: endpoint?.url || 'https://example.com/api/mcp',
        headers: { Authorization: 'Bearer YOUR_MCP_TOKEN' },
      },
    },
  }, null, 2), [endpoint?.url])

  const here = status ? status.tools.filter((t) => t.available_here).length : 0
  const rate = status
    ? Object.entries(status.rate_limit)
        .map(([tier, r]) => `${SCOPE_LABEL[tier as McpScope] ?? tier} ${r.limit} 次/${windowText(r.window_s)}`)
        .join(' · ')
    : ''

  return (
    <Card>
      <CardHeader title="连接信息" icon={<Plug size={15} />}
        subtitle="HTTP 方式接入；只认 Authorization: Bearer 令牌，不接受网页会话" />
      {loading ? (
        <LoadingState label="读取 MCP 端点状态" compact />
      ) : error ? (
        <ErrorNote text={error} onRetry={onRetry} />
      ) : status ? (
        <div className="space-y-3 p-4">
          {!status.enabled && (
            <div className="flex items-start gap-2 rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-[12px] text-warn">
              <AlertTriangle size={14} className="mt-0.5 shrink-0" />
              <div>当前没有可用令牌，这个地址按设计一律返回 404（默认关闭）。先在下面签发一条，端点才会出现。</div>
            </div>
          )}

          <div className="space-y-1">
            <div className="text-[11px] font-medium text-muted">端点地址</div>
            <div className="flex flex-wrap items-center gap-2">
              <code className="min-w-0 flex-1 break-all rounded-lg border border-line bg-elevated px-3 py-2 font-mono text-[11.5px]">
                {endpoint?.url}
              </code>
              <CopyButton text={endpoint?.url || ''} label="复制地址" />
            </div>
            <div className="text-[11px] text-faint">
              {endpoint?.method} · {endpoint?.transport} · 请求头 {endpoint?.auth_header}
              {status.base_path ? ` · 挂载前缀 ${status.base_path}` : ''}
            </div>
          </div>

          <div className="space-y-1">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-[11px] font-medium text-muted">配置示例（Claude Desktop / Cursor 通用形态）</div>
              <CopyButton text={config} label="复制配置" />
            </div>
            <pre data-keep className="overflow-x-auto rounded-lg border border-line bg-elevated p-3 font-mono text-[11px] leading-relaxed">
              <code>{config}</code>
            </pre>
            <div className="text-[11px] leading-relaxed text-muted">
              把 <code className="font-mono">YOUR_MCP_TOKEN</code> 换成下面签发的令牌明文。
              令牌只在创建或轮换时显示一次，服务端只存哈希，关掉弹窗就找不回来。
            </div>
          </div>

          <div className="space-y-1 rounded-lg border border-line bg-elevated px-3 py-2 text-[11px] leading-relaxed text-muted">
            <div>速率限制：{rate || '—'}</div>
            <div>档位说明：{status.scope_note}</div>
          </div>

          {status.tools.length > 0 && (
            <div className="space-y-2">
              <button className="btn-outline btn-sm" onClick={() => setShowTools((v) => !v)}>
                {showTools
                  ? '收起工具清单'
                  : `查看工具清单（本实例可用 ${here} / 共 ${status.tools.length}）`}
              </button>
              {showTools && <ToolsTable tools={status.tools} />}
            </div>
          )}
        </div>
      ) : null}
    </Card>
  )
}

function ToolsTable({ tools }: { tools: McpTool[] }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-line">
      <table className="w-full min-w-[680px]">
        <thead className="bg-elevated/40">
          <tr>
            <th className="th">工具</th>
            <th className="th w-20">档位</th>
            <th className="th w-24">风险</th>
            <th className="th">说明</th>
          </tr>
        </thead>
        <tbody>
          {tools.map((t) => (
            <tr key={t.name} className={clsx('row', !t.available_here && 'opacity-50')}>
              <td className="td">
                <div className="font-mono text-[11px]">{t.name}</div>
                {t.confirm && <div className="text-[10px] text-warn">需要回显 confirm</div>}
              </td>
              <td className="td"><Badge tone={SCOPE_TONE[t.scope]}>{SCOPE_LABEL[t.scope]}</Badge></td>
              <td className="td"><RiskBadge risk={t.risk} /></td>
              <td className="td text-[11px] text-muted">
                {t.description || '—'}
                {!t.available_here && '（本实例角色不可用）'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/* ------------------------------------------------------------------ 令牌 */
function TokensCard({ status, onStatusChanged }:
  { status: McpStatus | null; onStatusChanged: () => Promise<void> }) {
  const { push } = useToast()
  const [rows, setRows] = useState<McpToken[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [creating, setCreating] = useState(false)
  const [secret, setSecret] = useState<McpTokenSecret | null>(null)
  const [secretTitle, setSecretTitle] = useState('令牌已签发')
  const [arming, setArming] = useState<McpToken | null>(null)
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000))

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get<{ tokens: McpToken[] }>('/api/mcp-tokens')
      setRows(r.tokens ?? [])
      setError('')
    } catch (e) {
      setError(errText(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const armedNames = rows
    .filter((t) => t.armed_until && t.armed_until > now)
    .map((t) => ({ id: t.id, name: t.name, left: (t.armed_until || 0) - now }))
  const armedCount = armedNames.length

  // 武装剩余时间要真的倒计时（每秒一格），而不是停在加载时的那个数
  useEffect(() => {
    if (!armedCount) return
    const timer = setInterval(() => setNow(Math.floor(Date.now() / 1000)), 1000)
    return () => clearInterval(timer)
  }, [armedCount])

  const afterChange = async (msg: string) => {
    push('ok', msg)
    await load()
    await onStatusChanged()
  }

  const setDisabled = async (t: McpToken, disable: boolean) => {
    try {
      await api.post(`/api/mcp-tokens/${t.id}/disable`, { disabled: disable })
      await afterChange(disable ? `已禁用「${t.name}」` : `已启用「${t.name}」`)
    } catch (e) {
      // 失败就把后端原文端出来（例如 404 / token_disabled）
      push('err', `${disable ? '禁用' : '启用'}失败：${errText(e)}`)
    }
  }

  const rotate = async (t: McpToken) => {
    if (!confirm(`轮换「${t.name}」的令牌？\n旧令牌会立即失效，正在用它的 Agent 会连不上，需要把新令牌重新填进配置。`)) return
    try {
      const r = await api.post<McpTokenSecret>(`/api/mcp-tokens/${t.id}/rotate`, {})
      setSecretTitle('新令牌已生成（旧令牌已失效）')
      setSecret(r)
      await afterChange('已轮换，明文只显示这一次')
    } catch (e) {
      push('err', `轮换失败：${errText(e)}`)
    }
  }

  const revoke = async (t: McpToken) => {
    if (!confirm(`吊销「${t.name}」？\n这条令牌会从表里删除，下一次调用立即 401，且无法恢复。`)) return
    try {
      await api.del(`/api/mcp-tokens/${t.id}`)
      await afterChange(`已吊销「${t.name}」`)
    } catch (e) {
      push('err', `吊销失败：${errText(e)}`)
    }
  }

  const confirmArm = async (): Promise<boolean> => {
    if (!arming) return false
    const name = arming.name
    try {
      const r = await api.post<{ armed_remaining_s: number; minutes: number }>(
        `/api/mcp-tokens/${arming.id}/arm`, { minutes: 15 })
      setArming(null)
      await afterChange(`已给「${name}」开出 ${r.minutes} 分钟高危时间窗`)
      return true
    } catch (e) {
      push('err', `武装失败：${errText(e)}`)
      setArming(null)
      return false
    }
  }

  const usable = rows.filter((t) => !t.disabled).length

  return (
    <Card>
      <CardHeader title="令牌" icon={<KeyRound size={15} />}
        subtitle="MCP 的独立凭据：可单独签发、限权、禁用、吊销，与网页登录会话互不相通"
        right={
          <button className="btn-primary btn-sm" onClick={() => setCreating(true)}>
            <Plus size={13} /> 新建令牌
          </button>
        } />
      <div className="space-y-3 p-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
          <Badge tone={status?.enabled ? 'ok' : 'warn'} dot>
            {status?.enabled ? '端点已开启' : '端点关闭（一律 404）'}
          </Badge>
          <span>共 {rows.length} 条 · 可用 {usable} 条</span>
          <span className="text-faint">
            当前不支持有效期与 IP 白名单（数据表没有这两列）；要收紧权限就用禁用或吊销。
          </span>
        </div>

        {armedCount > 0 && (
          <div className="rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-[12px] text-warn">
            <div className="flex items-center gap-1.5 font-medium">
              <Timer size={14} /> 当前有 {armedCount} 条令牌处于武装窗口内
            </div>
            <div className="mt-1 space-y-0.5">
              {armedNames.map((a) => (
                <div key={a.id}>{a.name}：剩 {fmtLeft(a.left)}（到点自动解除）</div>
              ))}
            </div>
          </div>
        )}

        <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11px] leading-relaxed text-muted">
          <div className="flex items-center gap-1.5">
            <ShieldAlert size={13} className="shrink-0" />
            <span>高危工具要先武装：给最高档令牌开一个最长时间窗，到点自动解除。</span>
          </div>
          <div className="mt-1">
            等价命令：<code className="font-mono text-[10.5px]">{status?.arm.command || ARM_COMMAND_FALLBACK}</code>
            {status?.arm.note ? ` · ${status.arm.note}` : ''}
          </div>
        </div>

        {loading ? (
          <LoadingState label="读取 MCP 令牌" compact />
        ) : error ? (
          <ErrorNote text={error} onRetry={() => void load()} />
        ) : rows.length === 0 ? (
          <BlankState
            icon={<KeyRound size={20} />}
            title="还没有任何 MCP 令牌"
            reason="没有令牌时 MCP 端点是关闭的：任何请求都按 404 处理，不会暴露这里有个 MCP。"
            next="先签发一条只读令牌，把连接打通；需要写操作再加可写档。"
            action={
              <button className="btn-primary btn-sm" onClick={() => setCreating(true)}>
                <Plus size={13} /> 新建令牌
              </button>
            }
          />
        ) : (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="w-full min-w-[920px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th">名称</th>
                  <th className="th w-28">档位</th>
                  <th className="th w-32">前缀</th>
                  <th className="th w-40">最后使用</th>
                  <th className="th w-52">状态</th>
                  <th className="th w-32">操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => {
                  const left = t.armed_until ? t.armed_until - now : 0
                  const isArmed = left > 0
                  return (
                    <tr key={t.id} className="row">
                      <td className="td">
                        <div className="text-[12.5px] font-medium">{t.name}</div>
                        {t.note && <div className="text-[10.5px] text-muted">{t.note}</div>}
                        <div className="font-mono text-[10px] text-faint">{t.id}</div>
                      </td>
                      <td className="td">
                        <div className="flex flex-wrap gap-1">
                          {t.scopes.map((s) => (
                            <Badge key={s} tone={SCOPE_TONE[s]}>{SCOPE_LABEL[s]}</Badge>
                          ))}
                        </div>
                      </td>
                      <td className="td">
                        <code className="font-mono text-[10.5px]">{t.prefix}…</code>
                      </td>
                      <td className="td text-[11px]">
                        {t.last_used_at ? (
                          <>
                            <div>{timeAgo(t.last_used_at)}</div>
                            <div className="font-mono text-[10px] text-muted">{t.last_used_ip || '—'}</div>
                          </>
                        ) : <span className="text-muted">从未使用</span>}
                      </td>
                      <td className="td">
                        <div className="flex flex-wrap items-center gap-1">
                          {t.disabled
                            ? <Badge tone="warn" dot>已禁用</Badge>
                            : <Badge tone="ok" dot>可用</Badge>}
                          {isArmed && <Badge tone="bad" dot>已武装 · 剩 {fmtLeft(left)}</Badge>}
                        </div>
                        <div className="text-[10px] text-faint">
                          {fmtTime(t.created_at)} 由 {t.created_by || '—'} 签发
                        </div>
                      </td>
                      <td className="td">
                        <RowActions>
                          {t.admin_scope && !t.disabled && (
                            <IconAction title="武装 15 分钟高危时间窗" onClick={() => setArming(t)}>
                              <Timer size={13} />
                            </IconAction>
                          )}
                          <IconAction title="轮换令牌（旧令牌立即失效）" onClick={() => void rotate(t)}>
                            <RotateCw size={13} />
                          </IconAction>
                          <IconAction
                            title={t.disabled ? '启用这条令牌' : '禁用这条令牌'}
                            onClick={() => void setDisabled(t, !t.disabled)}>
                            {t.disabled ? <CheckCircle2 size={13} /> : <Ban size={13} />}
                          </IconAction>
                          <IconAction title="吊销令牌（从表里删除）" danger onClick={() => void revoke(t)}>
                            <Trash2 size={13} />
                          </IconAction>
                        </RowActions>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <CreateTokenModal open={creating} onClose={() => setCreating(false)}
        onCreated={(r) => {
          setCreating(false)
          setSecretTitle('令牌已签发')
          setSecret(r)
          push('ok', `已签发「${r.name}」，明文只显示这一次`)
          void load()
          void onStatusChanged()
        }} />
      <SecretModal data={secret} title={secretTitle} onClose={() => setSecret(null)} />
      <ArmModal token={arming} status={status} onClose={() => setArming(null)}
        onConfirm={confirmArm} />
    </Card>
  )
}

function CreateTokenModal({ open, onClose, onCreated }:
  { open: boolean; onClose: () => void; onCreated: (r: McpTokenSecret) => void }) {
  const [name, setName] = useState('')
  const [scope, setScope] = useState<McpScope>('ro')
  const [note, setNote] = useState('')
  const [err, setErr] = useState('')

  useEffect(() => {
    if (open) {
      setName('')
      setScope('ro')
      setNote('')
      setErr('')
    }
  }, [open])

  const submit = async (): Promise<boolean> => {
    setErr('')
    try {
      const r = await api.post<McpTokenSecret>('/api/mcp-tokens', {
        name: name.trim(), scope, note: note.trim(),
      })
      onCreated(r)
      return true
    } catch (e) {
      setErr(errText(e))
      return false
    }
  }

  return (
    <Modal open={open} onClose={onClose} title="新建 MCP 令牌"
      footer={<>
        <button className="btn-outline btn-sm" onClick={onClose}>取消</button>
        <AsyncButton variant="primary" size="sm" onAction={submit} icon={<Plus size={13} />}>
          签发令牌
        </AsyncButton>
      </>}>
      <div className="space-y-3">
        <Field label="名称" required
          hint="写清是给谁用的（例如 claude-desktop、巡检脚本）；审计与调用日志里显示的就是它">
          <input className="input" value={name} maxLength={64}
            onChange={(e) => setName(e.target.value)} placeholder="例如 claude-desktop" />
        </Field>
        <Field label="档位" required hint={SCOPE_HINT[scope]}>
          <select className="input" value={scope}
            onChange={(e) => setScope(e.target.value as McpScope)}>
            {(['ro', 'rw', 'admin'] as McpScope[]).map((s) => (
              <option key={s} value={s}>
                {SCOPE_LABEL[s]}{s === 'admin' ? '（高危工具需要先武装）' : ''}
              </option>
            ))}
          </select>
        </Field>
        <Field label="备注（可选）" hint="只在本页显示，便于以后认人">
          <input className="input" value={note} maxLength={200}
            onChange={(e) => setNote(e.target.value)} placeholder="例如 只给巡检用" />
        </Field>
        {scope === 'admin' && (
          <div className="flex items-start gap-2 rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-[11.5px] text-warn">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <div>最高档不等于能直接删节点：每次高危调用前还要在列表里武装一个时间窗。</div>
          </div>
        )}
        {err && <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[12px] text-danger">{err}</div>}
        <div className="text-[11px] leading-relaxed text-muted">
          签发后的明文只显示这一次；服务端只存哈希，关掉弹窗就找不回来。
        </div>
      </div>
    </Modal>
  )
}

function SecretModal({ data, title, onClose }:
  { data: McpTokenSecret | null; title: string; onClose: () => void }) {
  return (
    <Modal open={!!data} onClose={onClose} title={title}
      footer={<button className="btn-primary btn-sm" onClick={onClose}>我已保存</button>}>
      <div className="space-y-3">
        <div className="flex items-start gap-2 rounded-lg border border-warn/30 bg-warn-soft px-3 py-2 text-[12px] text-warn">
          <ShieldAlert size={15} className="mt-0.5 shrink-0" />
          <div>
            {data?.warning || '明文只显示这一次。'}
            关闭这个弹窗后就再也看不到这个明文，只能重新轮换。
          </div>
        </div>
        <div className="text-[11.5px] text-muted">令牌「{data?.name}」的明文：</div>
        <code data-keep className="block break-all rounded-lg border border-line bg-elevated px-3 py-2 font-mono text-[12px]">
          {data?.secret}
        </code>
        <div className="flex flex-wrap items-center gap-2">
          <CopyButton text={data?.secret || ''} label="复制令牌" />
          <span className="text-[11px] text-faint">
            前缀 {data?.prefix} · 档位 {(data?.scopes || []).map((s) => SCOPE_LABEL[s]).join(' + ') || '—'}
          </span>
        </div>
      </div>
    </Modal>
  )
}

function ArmModal({ token, status, onClose, onConfirm }:
  { token: McpToken | null; status: McpStatus | null; onClose: () => void
    onConfirm: () => Promise<boolean> }) {
  const minutes = status?.arm.default_minutes ?? 15
  const maxMinutes = status?.arm.max_minutes ?? 60
  const cli = (status?.arm.command || ARM_COMMAND_FALLBACK)
    .replace('<id>', token?.id || '<id>')
    .replace('<minutes>', String(minutes))
  return (
    <Modal open={!!token} onClose={onClose} title="武装高危时间窗"
      footer={<>
        <button className="btn-outline btn-sm" onClick={onClose}>取消</button>
        <AsyncButton variant="danger" size="sm" onAction={onConfirm} icon={<Timer size={13} />}>
          武装 {minutes} 分钟
        </AsyncButton>
      </>}>
      <div className="space-y-3">
        <div className="flex items-start gap-2 rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[12px] text-danger">
          <AlertTriangle size={15} className="mt-0.5 shrink-0" />
          <div>
            武装后 {minutes} 分钟内，令牌「{token?.name}」可以执行最高档工具：删节点、安装或升级内核。
            到点自动解除；这不是永久开关，也没有续期按钮。单次上限 {maxMinutes} 分钟。
          </div>
        </div>
        <div className="space-y-1 text-[11.5px] text-muted">
          <div>等价命令行（同样只开 {minutes} 分钟）：</div>
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 flex-1 break-all rounded-lg border border-line bg-elevated px-3 py-2 font-mono text-[11px]">
              {cli}
            </code>
            <CopyButton text={cli} label="复制命令" />
          </div>
        </div>
        <div className="text-[11px] leading-relaxed text-muted">
          为什么要有这一层：最高档令牌一旦泄漏，没有时间窗就等于长期全权。用时再开，到点自动关。
        </div>
      </div>
    </Modal>
  )
}

/* ------------------------------------------------------------------ 调用日志 */
function CallsCard() {
  const PAGE = 20
  const [rows, setRows] = useState<McpCall[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [more, setMore] = useState(false)
  const [error, setError] = useState('')
  const [form, setForm] = useState({ tool: '', result: '' })
  const [applied, setApplied] = useState({ tool: '', result: '' })

  const load = useCallback(async (offset: number, append: boolean) => {
    if (append) setMore(true)
    else setLoading(true)
    try {
      const qs = new URLSearchParams({ limit: String(PAGE), offset: String(offset) })
      if (applied.tool) qs.set('tool', applied.tool)
      if (applied.result) qs.set('result', applied.result)
      const r = await api.get<{ calls: McpCall[]; total: number }>(`/api/mcp/calls?${qs}`)
      setTotal(r.total ?? 0)
      setRows((prev) => (append ? [...prev, ...(r.calls ?? [])] : (r.calls ?? [])))
      setError('')
    } catch (e) {
      setError(errText(e))
    } finally {
      setLoading(false)
      setMore(false)
    }
  }, [applied])

  useEffect(() => { void load(0, false) }, [load])

  const apply = () => {
    const next = { tool: form.tool.trim(), result: form.result }
    if (next.tool === applied.tool && next.result === applied.result) {
      void load(0, false)
      return
    }
    setApplied(next)
  }

  return (
    <Card>
      <CardHeader title="调用日志" icon={<ScrollText size={15} />}
        subtitle="每次工具调用、被拒绝的调用都会留一行；来源地址只显示前两段"
        right={
          <button className="btn-outline btn-sm" onClick={() => void load(0, false)}>
            <RefreshCw size={13} /> 刷新
          </button>
        } />
      <div className="space-y-3 p-3">
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-[220px] flex-1">
            <div className="mb-1 text-[11px] text-muted">工具名</div>
            <input className="input" value={form.tool} placeholder="例如 pcc.node.list"
              onChange={(e) => setForm((f) => ({ ...f, tool: e.target.value }))}
              onKeyDown={(e) => { if (e.key === 'Enter') apply() }} />
          </div>
          <div className="w-[160px]">
            <div className="mb-1 text-[11px] text-muted">结果</div>
            <select className="input" value={form.result}
              onChange={(e) => setForm((f) => ({ ...f, result: e.target.value }))}>
              <option value="">全部</option>
              <option value="ok">成功</option>
              <option value="denied">被拒绝</option>
              <option value="error">失败</option>
              <option value="timeout">超时</option>
              <option value="confirm_required">待确认</option>
            </select>
          </div>
          <button className="btn-primary btn-sm" onClick={apply}>查询</button>
        </div>

        {loading ? (
          <LoadingState label="读取 MCP 调用记录" compact />
        ) : error ? (
          <ErrorNote text={error} onRetry={() => void load(0, false)} />
        ) : rows.length === 0 ? (
          <BlankState
            icon={<ScrollText size={20} />}
            title={applied.tool || applied.result ? '没有符合条件的调用' : '还没有任何调用'}
            reason={applied.tool || applied.result
              ? '当前过滤条件下没有记录；换一个工具名或结果再试。'
              : 'Agent 连上来第一次调用（例如 tools/list）之后，这里就会出现第一条记录。'}
            next="调用日志按 30 天清理；页面上的来源地址只显示前两段。"
          />
        ) : (
          <div className="overflow-x-auto rounded-lg border border-line">
            <table className="w-full min-w-[940px]">
              <thead className="bg-elevated/40">
                <tr>
                  <th className="th w-40">时间</th>
                  <th className="th">工具</th>
                  <th className="th w-28">结果</th>
                  <th className="th w-24">耗时</th>
                  <th className="th w-32">来源</th>
                  <th className="th w-36">令牌</th>
                  <th className="th w-36">说明</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((c) => (
                  <tr key={`${c.id}-${c.call_id ?? ''}`} className="row">
                    <td className="td text-[11px]">
                      <div>{fmtTime(c.ts)}</div>
                      <div className="text-[10px] text-faint">{timeAgo(c.ts)}</div>
                    </td>
                    <td className="td">
                      <div className="font-mono text-[11px]">{c.tool || '—'}</div>
                      {c.target && <div className="text-[10px] text-muted">{c.target}</div>}
                    </td>
                    <td className="td">
                      <Badge tone={RESULT_TONE[c.result] ?? 'neutral'}>
                        {RESULT_LABEL[c.result] ?? c.result}
                      </Badge>
                    </td>
                    <td className="td text-[11px]">
                      {c.duration_ms == null ? '—' : `${c.duration_ms} ms`}
                    </td>
                    <td className="td font-mono text-[11px]">{c.ip_masked || '—'}</td>
                    <td className="td text-[11px]">{c.token_name || '（未认证）'}</td>
                    <td className="td text-[11px] text-muted">
                      {c.error_code || (c.scope_used ? `档位 ${SCOPE_LABEL[c.scope_used as McpScope] ?? c.scope_used}` : '—')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {!loading && !error && rows.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted">
            <span>已显示 {rows.length} / {total} 条</span>
            {rows.length < total && (
              <AsyncButton variant="outline" size="sm" onAction={() => load(rows.length, true)}>
                {more ? '正在加载…' : `加载更多（还有 ${total - rows.length} 条）`}
              </AsyncButton>
            )}
          </div>
        )}
      </div>
    </Card>
  )
}

/* ------------------------------------------------------------------ 失败态 */
function ErrorNote({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <div className="m-3 rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[12px] text-danger">
      <div className="flex items-start gap-2">
        <AlertTriangle size={14} className="mt-0.5 shrink-0" />
        <div className="min-w-0 flex-1 break-words">{text}</div>
        <button className="btn-outline btn-sm" onClick={onRetry}>重试</button>
      </div>
    </div>
  )
}
