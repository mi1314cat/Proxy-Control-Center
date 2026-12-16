import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  ArrowRight, KeyRound, ListChecks, ShieldCheck, UserRound,
} from 'lucide-react'
import { api, fmtTime } from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, Field, KV, LoadingState, PageHeader, Spinner, useToast,
} from '../components/ui'

/** 账号与安全：当前账户、会话与**唯一**修改密码入口。
 *
 *  职责收敛：
 *    * 审计日志只在「运维中心 → 操作日志」查看，这里只给入口，不再重复一张审计表；
 *    * 修改密码只在这里做（设置页只保留账户资料）；
 *    * 改密后服务端删除全部会话 → 这里直接清本地登录态回到登录页，与后端行为一致。
 */
export default function Security() {
  const { me, refreshMe, logout } = useStore()
  const { push } = useToast()
  const [refreshing, setRefreshing] = useState(true)
  const [cur, setCur] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    let alive = true
    void refreshMe()
      .catch(() => { /* 读取失败时保留 store 里已有的账号信息 */ })
      .finally(() => { if (alive) setRefreshing(false) })
    return () => { alive = false }
  }, [refreshMe])

  const change = async () => {
    setErr('')
    if (!cur || !next) { setErr('请填写当前密码与新密码'); return }
    if (next !== confirm) { setErr('两次输入的新密码不一致'); return }
    if (next.length < 10) { setErr('新密码至少 10 位'); return }
    setBusy(true)
    try {
      const r = await api.post<{ ok?: boolean; relogin_required?: boolean }>(
        '/api/me/password', { current: cur, new: next })
      setCur(''); setNext(''); setConfirm('')
      if (r?.relogin_required) {
        push('ok', '密码已修改，全部会话已失效，请用新密码重新登录')
        await logout()
      } else {
        push('ok', '密码已修改')
        await refreshMe()
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  if (refreshing && !me) {
    return <Card><LoadingState label="正在读取账号信息…" /></Card>
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="账号与安全"
        subtitle="当前账号、登录会话与密码；操作审计统一在运维中心"
        badge={me ? <Badge tone={me.role === 'server' ? 'accent' : 'info'}>{me.role === 'server' ? 'Server' : 'Client'}</Badge> : undefined}
      />

      <div className="rounded-lg border border-line bg-elevated px-3 py-2 text-[11.5px] leading-relaxed text-muted">
        <ListChecks size={12} className="mr-1 inline" />
        操作审计日志已统一收口到「运维中心 → 操作日志」，本页不再重复展示；
        <Link to="/operations" className="ml-1 inline-flex items-center gap-1 font-medium text-accent-ink">
          去运维中心看审计 <ArrowRight size={12} />
        </Link>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader title="当前账号" icon={<UserRound size={13} />}
            subtitle="当前登录的账户与实例角色" />
          <div className="space-y-0.5 p-4">
            <KV k="用户名" v={me?.user?.username || '—'} />
            <KV k="账户角色" v={me?.user?.role === 'admin' ? '管理员' : (me?.user?.role || '—')} />
            <KV k="实例角色" v={me?.role === 'server' ? 'Server · 服务端' : 'Client · 客户端'} />
            <KV k="会话数量" v={me?.session_count != null ? `${me.session_count} 个` : '—'} />
            {me?.session_expires_at ? (
              <KV k="当前会话到期" v={fmtTime(me.session_expires_at)} />
            ) : null}
            <div className="mt-2 flex gap-2">
              <button className="btn-outline btn-sm" onClick={() => void refreshMe()}>
                刷新会话数
              </button>
              <Link to="/settings" className="btn-ghost btn-sm">账号资料与头像</Link>
            </div>
          </div>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader title="修改密码" icon={<KeyRound size={13} />}
            subtitle="改密后服务端会让全部会话失效，并回到登录页" />
          <div className="space-y-3 p-4">
            <Field label="当前密码">
              <input className="input" type="password" value={cur}
                autoComplete="current-password"
                onChange={(e) => setCur(e.target.value)} />
            </Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="新密码" hint="至少 10 位，且不能与当前密码相同">
                <input className="input" type="password" value={next}
                  autoComplete="new-password"
                  onChange={(e) => setNext(e.target.value)} />
              </Field>
              <Field label="确认新密码">
                <input className="input" type="password" value={confirm}
                  autoComplete="new-password"
                  onChange={(e) => setConfirm(e.target.value)} />
              </Field>
            </div>
            {err && (
              <div className="rounded-lg border border-danger/30 bg-danger-soft px-3 py-2 text-[11.5px] leading-relaxed text-danger">
                {err}
              </div>
            )}
            <div className="flex items-center gap-2">
              <button className="btn-primary btn-sm" onClick={() => void change()}
                disabled={busy || !cur || !next || !confirm}>
                {busy ? <Spinner /> : null} 更新密码
              </button>
              <span className="text-[10.5px] text-faint">成功后需要重新登录。</span>
            </div>
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="安全模型" icon={<ShieldCheck size={13} />} />
        <div className="space-y-2 p-4 text-[11.5px] leading-relaxed text-muted">
          <p>· 密码以 scrypt 加盐存储，会话 token 只存哈希；写操作需要 CSRF 双提交令牌。</p>
          <p>· 修改密码会删除该账户的全部会话（含当前这条），所以成功后必须重新登录。</p>
          <p>· 管理接口默认只监听回环地址；对外暴露请通过反向代理或 VPN，并只放行管理员来源。</p>
        </div>
      </Card>
    </div>
  )
}
