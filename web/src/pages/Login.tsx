import React, { useEffect, useState } from 'react'
import { ShieldCheck, Lock, User } from 'lucide-react'
import { api } from '../lib/api'
import { useStore } from '../lib/store'
import { Spinner, useToast } from '../components/ui'

export default function Login() {
  const { login, setup, site } = useStore()
  const { push } = useToast()
  const [needsSetup, setNeedsSetup] = useState<boolean | null>(null)
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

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

  return (
    <div className="flex min-h-screen items-center justify-center bg-bg px-4">
      <div className="w-full max-w-sm">
        <div className="mb-6 flex flex-col items-center gap-2 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent text-lg font-black text-white">P</div>
          <div className="text-lg font-semibold">{site.title || 'Proxy Control Center'}</div>
          <div className="text-xs text-muted">
            {needsSetup ? '首次部署 — 创建管理员账户' : (site.subtitle || '登录以管理你的代理基础设施')}
          </div>
        </div>

        <form onSubmit={submit} className="card space-y-3 p-5">
          {needsSetup && (
            <div className="rounded-lg border border-accent/30 bg-accent/8 px-3 py-2 text-[11.5px] leading-relaxed text-accent">
              数据库中还没有账户。第一个账户即管理员。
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
            <input className="input" type="password" value={password} autoComplete="current-password"
              onChange={(e) => setPassword(e.target.value)} required />
          </label>
          {needsSetup && (
            <label className="block">
              <div className="mb-1.5 text-xs font-medium text-muted">确认密码</div>
              <input className="input" type="password" value={confirm}
                onChange={(e) => setConfirm(e.target.value)} required />
            </label>
          )}
          {err && (
            <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[12px] text-red-300">
              {err}
            </div>
          )}
          <button className="btn-primary w-full" type="submit" disabled={busy}>
            {busy ? <Spinner /> : <ShieldCheck size={15} />}
            {needsSetup ? '创建管理员并登录' : '登录'}
          </button>
          {needsSetup && (
            <div className="text-[11px] leading-relaxed text-muted">
              密码至少 10 位，且需包含至少两类字符（大小写、数字、符号）。
            </div>
          )}
        </form>

        <div className="mt-4 text-center text-[11px] text-muted">
          所有操作均通过 Adapter 调用原项目，本平台不是第五个代理内核。
        </div>
      </div>
    </div>
  )
}
