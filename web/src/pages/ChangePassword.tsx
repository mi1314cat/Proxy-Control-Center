import React, { useState } from 'react'
import clsx from 'clsx'
import { KeyRound, Lock, ShieldCheck, LogOut, CheckCircle2 } from 'lucide-react'
import { api } from '../lib/api'
import { useStore } from '../lib/store'
import { Spinner, useToast } from '../components/ui'
import { AuthScene } from '../components/AuthScene'

/**
 * 修改密码。`forced` 为真时是「首次登录强制改密」流程：
 * 后端在改密前只放行 /api/me 与 /api/me/password，其余一律 403。
 *
 * Task 4（反侦察）：这一屏同样是"未登录/首次登录"可见的，所以页脚原来那句
 * "在服务器上运行某条 CLI 命令"已经去掉——命令名本身就暴露了这是什么产品。
 * 重置办法改到部署文档里（见 docs/ui/PCC_UI_CHANGELOG.md）。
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
    <AuthScene hint={forced ? '登录已成功。还需要设置一个新密码，设置完自动进入控制中心。' : undefined}>
      <div className="mb-5 hidden flex-col gap-1 lg:flex">
        <div className="flex items-center gap-2">
          {forced && <CheckCircle2 size={15} className="text-ok" />}
          <div className={clsx('font-semibold', forced ? 'text-[17px] text-ink' : 'text-[15px]')}>
            {forced ? '登录成功 · 必须先修改初始密码' : '修改密码'}
          </div>
        </div>
        {forced && (
          <div data-keep className="text-[11.5px] leading-relaxed text-muted">
            这是安装时生成的初始密码。设置新密码后<strong className="text-ink">自动进入控制中心</strong>，
            不需要再登录一次。
          </div>
        )}
      </div>

      <form onSubmit={submit} className={clsx('card space-y-3 p-5 shadow-sm',
        forced && 'ring-1 ring-accent/25')}>
        {forced && (
          <div className="flex items-center gap-2 rounded-lg border border-accent/30 bg-accent-soft/70 px-3 py-2">
            <CheckCircle2 size={14} className="shrink-0 text-ok" />
            <div data-keep className="text-[11.5px] leading-relaxed text-accent-ink">
              <strong>登录已成功</strong>（{me?.user.username ?? ''}）—— 还差最后一步：设置新密码。
            </div>
          </div>
        )}
        <div className="mb-1 lg:hidden">
          <div className={clsx('font-semibold', forced ? 'text-[16px]' : 'text-[15px]')}>
            {forced ? '登录成功 · 必须先修改初始密码' : '修改密码'}
          </div>
          <div className="mt-0.5 text-[11.5px] leading-relaxed text-muted">
            {forced
              ? '初始密码已通过验证；设置新密码后自动进入控制中心'
              : `当前账户：${me?.user.username ?? ''}`}
          </div>
        </div>
        {forced && (
          <div data-keep className="tone-warn tone-panel rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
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
          <div className="tone-danger tone-panel rounded-lg border px-3 py-2 text-[12px]">
            {err}
          </div>
        )}
        <button className="btn-primary w-full" type="submit" disabled={busy}>
          {busy ? <Spinner /> : <ShieldCheck size={15} />}
          {forced ? '设置新密码并进入控制中心' : '更新密码并重新登录'}
        </button>
        <div className="text-[11px] leading-relaxed text-muted">
          密码至少 10 位，且需包含至少两类字符（大小写、数字、符号）。
        </div>
      </form>

      {forced && (
        <div className="mt-4 space-y-1.5 text-center text-[11px] text-muted">
          <div>忘记密码？请联系部署这台服务器的管理员。</div>
          <button type="button" onClick={() => void logout()}
            className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-faint
              transition-colors hover:bg-elevated hover:text-ink">
            <LogOut size={11} /> 退出登录（换一个账户）
          </button>
        </div>
      )}
    </AuthScene>
  )
}
