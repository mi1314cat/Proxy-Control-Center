import React, { useCallback, useEffect, useState } from 'react'
import {
  AlertTriangle, Cloud, ExternalLink, LogIn, RefreshCw,
} from 'lucide-react'
import {
  api, ApiError, type ArgoLoginStatus,
} from '../lib/api'
import {
  Badge, Card, CardHeader, CopyButton, KV, Spinner,
} from './ui'

/** Cloudflare 网页授权的状态机与 kctl 对齐（none/waiting/done/failed/expired）。
 *  页面不做第二套状态机：数字从 `GET /api/argo/login` / `overview.login` 读。 */
export const LOGIN_POLL_MS = 2500

export type LoginTone = 'neutral' | 'ok' | 'warn' | 'bad' | 'info' | 'accent'

/** 页头与授权卡共用同一份状态文案，避免两处各写一套。 */
export function argoLoginBadge(login: ArgoLoginStatus | null | undefined):
  { label: string; tone: LoginTone } {
  if (!login) return { label: 'Cloudflare 授权状态未知', tone: 'neutral' }
  switch (login.state) {
    case 'done':
      return { label: 'Cloudflare 已授权', tone: 'ok' }
    case 'waiting':
      return { label: 'Cloudflare 等待授权', tone: 'info' }
    case 'failed':
      return { label: 'Cloudflare 授权失败', tone: 'bad' }
    case 'expired':
      return { label: 'Cloudflare 授权过期', tone: 'warn' }
    case 'none':
      if (login.available === false) return { label: 'Cloudflare 授权不可用', tone: 'warn' }
      return { label: 'Cloudflare 未授权', tone: 'neutral' }
    default:
      return { label: `Cloudflare ${login.state}`, tone: 'neutral' }
  }
}

/** 固定 named 隧道能不能提交：状态文件可能尚未写入，但 cert 已经过 capabilities 验证
 *  （`overview.login.cert.validated`）时同样算已登录。 */
export function isArgoLoggedIn(login: ArgoLoginStatus | null | undefined): boolean {
  return Boolean(login && (login.state === 'done' || login.cert?.validated))
}

function errorText(e: unknown): string {
  if (e instanceof ApiError) {
    const detail = (e.detail ?? {}) as { reason?: unknown }
    const reason = typeof detail.reason === 'string' ? detail.reason.trim() : ''
    return reason && reason !== e.message ? `${e.message}（${reason}）` : e.message
  }
  return e instanceof Error ? e.message : String(e)
}

/** 账号/zone 只做截断展示，完整值放 title；不展示证书内容。 */
function shortId(value: string | null | undefined): string {
  const text = String(value ?? '')
  if (!text) return '—'
  if (text.length <= 14) return text
  return `${text.slice(0, 6)}…${text.slice(-4)}`
}

/** 单独包一层：避免 TS 把 `visibilityState` 在 await 之后继续窄化成 visible。 */
function pageHidden(): boolean {
  return typeof document !== 'undefined' && document.visibilityState === 'hidden'
}

function countdown(sec: number | null): string {
  if (sec == null) return '—'
  const total = Math.max(0, Math.floor(sec))
  const m = Math.floor(total / 60)
  const s = total % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

/** Cloudflare 授权卡：只展示状态与一次性链接；链接不写本地存储、不进 toast，
 *  也不自动弹窗/嵌 iframe（CF 会拒绝 iframe，弹窗还会被浏览器拦截）。 */
export function ArgoLoginCard({
  login, fallbackAccount, fallbackZone, onChange,
}: {
  login: ArgoLoginStatus | null
  /** overview.login 不带 account/zone；优先从 domain_memory 补 */
  fallbackAccount?: string | null
  fallbackZone?: string | null
  onChange: (next: ArgoLoginStatus) => void
}) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [pollErr, setPollErr] = useState('')
  const [now, setNow] = useState(() => Date.now())
  const [deadline, setDeadline] = useState<number | null>(null)
  const state = login?.state ?? 'none'
  const waiting = state === 'waiting'
  const badge = argoLoginBadge(login)

  const start = useCallback(async (force: boolean) => {
    if (busy) return
    setBusy(true)
    setErr('')
    setPollErr('')
    try {
      const next = await api.post<ArgoLoginStatus>(
        '/api/argo/login', force ? { force: true } : {})
      onChange(next)
    } catch (e) {
      setErr(errorText(e))
    } finally {
      setBusy(false)
    }
  }, [busy, onChange])

  /* 只在 waiting 时轮询 GET；递归 setTimeout + inFlight 保证同一时刻只有一个请求。
     页面 hidden / 卸载 / 状态变化（cleanup）都会停；回到可见且还在 waiting 时再续上。 */
  useEffect(() => {
    if (!waiting) return
    let stopped = false
    let inFlight = false
    let timer: number | undefined

    const schedule = (delay: number) => {
      if (stopped) return
      timer = window.setTimeout(() => { timer = undefined; void tick() }, delay)
    }
    const tick = async () => {
      if (stopped || inFlight || pageHidden()) return
      inFlight = true
      try {
        const next = await api.get<ArgoLoginStatus>('/api/argo/login')
        if (stopped) return
        setPollErr('')
        onChange(next)
      } catch (e) {
        if (!stopped) setPollErr(errorText(e))
      } finally {
        inFlight = false
        if (!stopped && !pageHidden()) schedule(LOGIN_POLL_MS)
      }
    }
    const onVisibility = () => {
      if (pageHidden()) {
        if (timer) { window.clearTimeout(timer); timer = undefined }
        return
      }
      if (!stopped && !inFlight && timer === undefined) schedule(0)
    }
    schedule(LOGIN_POLL_MS)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      stopped = true
      if (timer) window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [waiting, onChange])

  /* 倒计时只是把后端给的 expires_in 本地化显示；下一次 GET 会再用后端值校准。 */
  useEffect(() => {
    if (!waiting) { setDeadline(null); return }
    if (login?.expires_in != null) {
      setDeadline(Date.now() + Math.max(0, login.expires_in) * 1000)
    }
  }, [login, waiting])

  useEffect(() => {
    if (!waiting) return
    setNow(Date.now())
    const t = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(t)
  }, [waiting])

  const remaining = waiting
    ? (deadline != null ? Math.max(0, Math.ceil((deadline - now) / 1000)) : (login?.expires_in ?? null))
    : null
  const account = login?.account ?? fallbackAccount ?? null
  const zone = login?.zone ?? fallbackZone ?? null
  const unavailable = login?.available === false

  return (
    <Card id="argo-login">
      <CardHeader
        title={<span className="flex items-center gap-2"><Cloud size={15} className="text-accent" /> Cloudflare 授权</span>}
        subtitle="网页授权：在浏览器完成 Cloudflare 登录后本页会自动读到 cert.pem；证书是账号级的，PCC 不读取证书内容"
        right={<Badge tone={badge.tone} dot>{badge.label}</Badge>}
      />
      <div className="space-y-2 px-3 pb-3 pt-3">
        {state === 'none' && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11.5px] leading-relaxed text-muted">
                {unavailable
                  ? '当前 argo 不支持网页授权，或 cloudflared 不可用。'
                  : '还没有 Cloudflare 账号授权。固定 named 隧道需要先完成一次网页授权。'}
              </span>
              <button className="btn-primary btn-sm" onClick={() => void start(false)}
                disabled={busy || unavailable}
                title={unavailable ? (login?.reason || login?.message || 'argo 当前不支持网页授权') : undefined}>
                {busy ? <Spinner size={13} /> : <LogIn size={13} />} 登录 Cloudflare
              </button>
            </div>
            {unavailable && (login?.reason || login?.message) && (
              <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11.5px] leading-relaxed">
                {login?.reason || login?.message}
              </div>
            )}
          </>
        )}

        {waiting && (
          <>
            <div className="text-[11.5px] leading-relaxed text-muted">
              在浏览器里打开下面的链接并完成授权；本页会自动刷新状态（不会自动弹出窗口）。
            </div>
            {login?.url ? (
              <>
                <div className="flex flex-wrap items-center gap-1.5">
                  <input readOnly value={login.url} aria-label="Cloudflare 授权链接"
                    className="input min-w-0 flex-1 font-mono text-[11px]"
                    onFocus={(e) => e.currentTarget.select()} />
                  <CopyButton text={login.url} label="复制" />
                  <a className="btn-outline btn-sm" href={login.url} target="_blank" rel="noreferrer">
                    <ExternalLink size={13} /> 打开授权页
                  </a>
                </div>
                <div className="text-[11.5px] text-muted">
                  剩余 <span className="font-mono tabular-nums text-ink">{countdown(remaining)}</span>
                  {login.timeout_s ? `（超时 ${login.timeout_s}s）` : ''}
                </div>
              </>
            ) : (
              <div className="flex items-center gap-1.5 text-[11.5px] text-muted">
                <Spinner size={12} /> 等待 cloudflared 打印授权链接…
              </div>
            )}
          </>
        )}

        {state === 'done' && (
          <>
            <div className="grid gap-x-6 gap-y-0 sm:grid-cols-2">
              <KV k="Cloudflare 账号" v={
                <span className="font-mono text-[11px]" title={account || ''}>{shortId(account)}</span>
              } />
              <KV k="Zone" v={
                <span className="font-mono text-[11px]" title={zone || ''}>{shortId(zone)}</span>
              } />
              <KV k="证书" v={
                <span className="break-all font-mono text-[11px]">{login?.cert?.path || '—'}</span>
              } />
              <KV k="证书验证" v={
                login?.cert?.validated
                  ? <Badge tone="ok">已验证</Badge>
                  : <Badge tone="warn">未验证</Badge>
              } />
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button className="btn-outline btn-sm" onClick={() => void start(true)} disabled={busy}>
                {busy ? <Spinner size={13} /> : <RefreshCw size={13} />} 重新授权
              </button>
              <span className="text-[11px] text-faint">账号级授权，PCC 不读取证书内容</span>
            </div>
          </>
        )}

        {(state === 'failed' || state === 'expired') && (
          <>
            <div className="tone-warn tone-panel flex items-start gap-2 rounded-md border px-2.5 py-2 text-[11.5px] leading-relaxed">
              <AlertTriangle size={13} className="mt-0.5 shrink-0" />
              <div className="min-w-0 space-y-1">
                <div className="font-medium">{state === 'expired' ? '授权已过期' : '授权没有完成'}</div>
                {login?.reason && <div>原因：{login.reason}</div>}
                {login?.message && <div>消息：{login.message}</div>}
                {!login?.reason && !login?.message && <div>argo 没有给出原因</div>}
              </div>
            </div>
            <button className="btn-primary btn-sm" onClick={() => void start(false)}
              disabled={busy || unavailable}>
              {busy ? <Spinner size={13} /> : <RefreshCw size={13} />} 重试
            </button>
          </>
        )}

        {err && (
          <div className="tone-danger tone-panel rounded-md border px-2.5 py-2 text-[11.5px] leading-relaxed">
            {err}
          </div>
        )}
        {pollErr && (
          <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11.5px] leading-relaxed">
            读取授权状态没有成功：{pollErr}
          </div>
        )}
      </div>
    </Card>
  )
}
