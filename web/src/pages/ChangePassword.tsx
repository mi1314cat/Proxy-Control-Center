import React, { useState } from 'react'
import { KeyRound, Lock, ShieldCheck } from 'lucide-react'
import { api } from '../lib/api'
import { useStore } from '../lib/store'
import { Spinner, useToast } from '../components/ui'

/**
 * 修改密码。`forced` 为真时是「首次登录强制改密」流程：
 * 后端在改密前只放行 /api/me 与 /api/me/password，其余一律 403。
 */
export default function ChangePassword({ forced = false }: { forced?: boolean }) {
  const { me, logout } = useStore()
  const { push } = useToast()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setErr('')
    if (next !== confirm) { setErr('两次输入的新密码不一致'); return }
    if (next.length < 10) { setErr('新密码至少 10 位'); return }
    setBusy(true)
    try {
      await api.post('/api/me/password', { current, new: next })
      push('ok', '密码已更新，请使用新密码重新登录')
      await logout()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-bg px-4">
      <div className="w-full max-w-sm">
        <div className="mb-6 flex flex-col items-center gap-2 text-center">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent text-lg font-black text-white">P</div>
          <div className="text-lg font-semibold">
            {forced ? '必须先修改初始密码' : '修改密码'}
          </div>
          <div className="text-xs text-muted">
            {forced
              ? '这是安装时生成的初始密码，修改后才能使用控制中心'
              : `当前账户：${me?.user.username ?? ''}`}
          </div>
        </div>

        <form onSubmit={submit} className="card space-y-3 p-5">
          {forced && (
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11.5px] leading-relaxed text-amber-300">
              初始凭据保存在服务器 <code className="font-mono">/etc/…/initial-admin</code>（仅 root 可读）。
              修改成功后该文件会被销毁，其他登录会话也会失效。
            </div>
          )}
          <label className="block">
            <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-muted">
              <Lock size={12} /> 当前密码
            </div>
            <input className="input" type="password" value={current} autoComplete="current-password"
              onChange={(e) => setCurrent(e.target.value)} required />
          </label>
          <label className="block">
            <div className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-muted">
              <KeyRound size={12} /> 新密码
            </div>
            <input className="input" type="password" value={next} autoComplete="new-password"
              onChange={(e) => setNext(e.target.value)} required />
          </label>
          <label className="block">
            <div className="mb-1.5 text-xs font-medium text-muted">确认新密码</div>
            <input className="input" type="password" value={confirm} autoComplete="new-password"
              onChange={(e) => setConfirm(e.target.value)} required />
          </label>
          {err && (
            <div className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-[12px] text-red-300">
              {err}
            </div>
          )}
          <button className="btn-primary w-full" type="submit" disabled={busy}>
            {busy ? <Spinner /> : <ShieldCheck size={15} />}
            更新密码并重新登录
          </button>
          <div className="text-[11px] leading-relaxed text-muted">
            密码至少 10 位，且需包含至少两类字符（大小写、数字、符号）。
          </div>
        </form>

        {forced && (
          <div className="mt-4 text-center text-[11px] text-muted">
            忘记密码？在服务器上运行 <code className="font-mono">proxyctl admin reset-password</code>
          </div>
        )}
      </div>
    </div>
  )
}
