import React, { useEffect, useState } from 'react'
import { ShieldCheck, Lock, User, Eye, EyeOff, AlertTriangle, Eraser } from 'lucide-react'
import { api } from '../lib/api'
import { useStore } from '../lib/store'
import { Spinner, useToast } from '../components/ui'
import { AuthScene } from '../components/AuthScene'
import { DEFAULT_BRAND, loginHintOf } from '../lib/theme'

const REMEMBER_KEY = 'pcc-remember-user'

/**
 * 登录页。
 *
 * 行为与历史版本一致（不要动）：
 *   - `/api/bootstrap` 决定是「首次部署建管理员」还是普通登录；
 *   - 首次部署要二次确认密码，密码强度由后端校验（≥10 位 + 两类字符）；
 *   - 首次登录强制改密由 App.tsx 拦到 ChangePassword，不在这里判断；
 *   - CSRF：登录写 cookie，csrf token 由 store 保存给后续请求。
 * 视觉上是纯 CSS/SVG 氛围插画（可关）+ 紧凑表单，没有引入任何图片/依赖。
 *
 * Task 4（反侦察）：本页**不写功能说明**。标题只有「登录 + 品牌名」，副标题是
 * 后台可配的一句中性文案（默认「请使用分配给你的账号登录」）；页脚那句
 * "本平台是什么/不是什么"的说明已经删掉——未登录可见的地方不该有任何业务语义。
 */
export default function Login() {
  const { login, setup, site, appearance, authNotice, clearLocalCache } = useStore()
  const { push } = useToast()
  const [needsSetup, setNeedsSetup] = useState<boolean | null>(null)
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [showPw, setShowPw] = useState(false)
  const [remember, setRemember] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    try {
      const saved = localStorage.getItem(REMEMBER_KEY)
      if (saved) { setUsername(saved); setRemember(true) }
    } catch { /* ignore */ }
  }, [])

  useEffect(() => {
    api.get<{ needs_setup: boolean }>('/api/bootstrap')
      .then((b) => setNeedsSetup(b.needs_setup))
      .catch(() => setNeedsSetup(false))
  }, [])

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErr('')
    if (needsSetup && password !== confirm) {
      setErr('两次输入的密码不一致')
      return
    }
    setBusy(true)
    try {
      if (needsSetup) {
        await setup(username, password)
        push('ok', '管理员已创建')
      } else {
        await login(username, password)
        push('ok', '登录成功')
      }
      try {
        if (remember) localStorage.setItem(REMEMBER_KEY, username)
        else localStorage.removeItem(REMEMBER_KEY)
      } catch { /* 隐私模式忽略 */ }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  if (needsSetup === null) {
    return (
      <div className="flex h-screen items-center justify-center gap-3 text-sm text-muted">
        <Spinner /> 正在检查部署状态…
      </div>
    )
  }

  const brand = site.title || appearance.brand || DEFAULT_BRAND
  // 登录页只说"怎么登录"，不说"这是什么"（文案可由后台设置覆盖，留空则用预设）
  const hint = needsSetup ? '' : loginHintOf(appearance)

  return (
    <AuthScene wide>
      <form onSubmit={submit} className="card space-y-3 p-5 shadow-sm">
        <div className="mb-1 hidden lg:block">
          <div className="text-[15px] font-semibold">
            {needsSetup ? '创建管理员账户' : `登录 ${brand}`}
          </div>
          <div className="mt-0.5 text-[11.5px] leading-relaxed text-muted">
            {needsSetup
              ? '数据库中还没有账户，第一个账户即管理员。'
              : hint}
          </div>
        </div>

        {needsSetup && (
          <div data-keep className="rounded-lg border border-accent/30 bg-accent-soft/80 px-3 py-2
            text-[11.5px] leading-relaxed text-accent-ink">
            数据库中还没有账户。第一个账户即管理员。
          </div>
        )}

        {/* 会话没建立时**必须说出来**：老实现 refreshMe 静默失败，用户只看到
            "登录成功"停在登录页，完全不知道下一步该做什么。 */}
        {!needsSetup && authNotice && (
          <div className="tone-warn tone-panel space-y-1.5 rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
            <div className="flex items-start gap-1.5">
              <AlertTriangle size={12} className="mt-0.5 shrink-0" />
              <span>{authNotice}</span>
            </div>
            <button type="button" onClick={clearLocalCache}
              className="inline-flex items-center gap-1 rounded-md border border-current/25 px-2 py-1
                font-medium transition-colors hover:bg-elevated">
              <Eraser size={11} /> 清除本地缓存并重试
            </button>
            <div data-keep className="text-[10.5px] opacity-80">
              如果仍然提示会话没有建立，请在浏览器设置里清除本站 Cookie（旧的 Secure Cookie
              无法被网页删除）。
            </div>
          </div>
        )}

        <label className="block">
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-muted">
            <User size={12} /> 用户名
          </div>
          <input className="input" value={username} autoComplete="username"
            onChange={(e) => setUsername(e.target.value)} required />
        </label>

        <label className="block">
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-muted">
            <Lock size={12} /> 密码
          </div>
          <div className="relative">
            <input className="input pr-9" type={showPw ? 'text' : 'password'}
              value={password} autoComplete="current-password"
              onChange={(e) => setPassword(e.target.value)} required />
            <button type="button" onClick={() => setShowPw((v) => !v)}
              aria-label={showPw ? '隐藏密码' : '显示密码'}
              className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-1.5 text-faint
                transition-colors hover:bg-elevated hover:text-ink">
              {showPw ? <EyeOff size={13} /> : <Eye size={13} />}
            </button>
          </div>
        </label>

        {needsSetup && (
          <label className="block">
            <div className="mb-1.5 text-xs font-medium text-muted">确认密码</div>
            <input className="input" type="password" value={confirm}
              autoComplete="new-password"
              onChange={(e) => setConfirm(e.target.value)} required />
          </label>
        )}

        {!needsSetup && (
          <label className="flex w-fit cursor-pointer items-center gap-2 text-[11.5px] text-muted">
            <input type="checkbox" checked={remember}
              onChange={(e) => setRemember(e.target.checked)}
              className="h-3.5 w-3.5 accent-accent" />
            记住用户名（只存在本机浏览器）
          </label>
        )}

        {err && (
          <div className="tone-danger tone-panel rounded-lg border px-3 py-2 text-[12px]">
            {err}
          </div>
        )}

        <button className="btn-primary w-full" type="submit" disabled={busy}>
          {busy ? <Spinner /> : <ShieldCheck size={15} />}
          {needsSetup ? '创建管理员并登录' : '登录'}
        </button>

        {needsSetup && (
          <div data-keep className="text-[11px] leading-relaxed text-muted">
            密码至少 10 位，且需包含至少两类字符（大小写、数字、符号）。
          </div>
        )}
      </form>
    </AuthScene>
  )
}
