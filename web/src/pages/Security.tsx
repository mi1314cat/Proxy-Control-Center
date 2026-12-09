import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import clsx from 'clsx'
import { KeyRound, RefreshCw, ShieldCheck, Search } from 'lucide-react'
import { api, fmtTime } from '../lib/api'
import { useStore } from '../lib/store'
import { useTheme } from '../lib/store'
import { Badge, Card, CardHeader, EmptyState, Field, LoadingState, Spinner, useToast } from '../components/ui'

export default function Security() {
  const { me } = useStore()
  const { push } = useToast()
  const [rows, setRows] = useState<AuditRow[]>([])
  const [q, setQ] = useState('')
  const [loading, setLoading] = useState(true)
  const [cur, setCur] = useState('')
  const [next, setNext] = useState('')
  const [busy, setBusy] = useState(false)

  const load = async () => {
    setLoading(true)
    try {
      const qs = new URLSearchParams({ limit: '300' })
      if (q.trim()) qs.set('action', q.trim())
      const r = await api.get<{ entries: AuditRow[] }>(`/api/audit?${qs}`)
      setRows(r.entries ?? [])
    } finally { setLoading(false) }
  }
  useEffect(() => { void load() }, [])

  const change = async () => {
    setBusy(true)
    try {
      await api.post('/api/me/password', { current: cur, new: next })
      push('ok', '密码已更新，其他会话已失效')
      setCur(''); setNext('')
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader title="审计日志" subtitle="所有变更类操作都会记录操作者、目标与结果"
            right={<div className="flex gap-2">
              <div className="relative">
                <Search size={13} className="absolute left-2 top-1/2 -translate-y-1/2 text-muted" />
                <input className="input h-7 w-40 pl-7 text-[11px]!" placeholder="过滤动作"
                  value={q} onChange={(e) => setQ(e.target.value)}
                  onKeyDown={(e) => { if (e.key === 'Enter') void load() }} />
              </div>
              <button className="btn-outline btn-sm" onClick={() => void load()} disabled={loading}>
                {loading ? <Spinner /> : <RefreshCw size={12} />}
              </button>
            </div>} />
          {rows.length === 0 && loading ? (
            <LoadingState label="正在读取审计记录…" />
          ) : rows.length === 0 ? (
            <EmptyState icon={<ShieldCheck size={18} />} title="暂无审计记录" />
          ) : (
            <div className="max-h-[32rem] overflow-auto scroll-thin">
              <table className="w-full min-w-[640px]">
                <thead className="sticky top-0 bg-surface">
                  <tr>
                    <th className="th">时间</th>
                    <th className="th">操作者</th>
                    <th className="th">动作</th>
                    <th className="th">目标</th>
                    <th className="th">结果</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.id} className="row">
                      <td className="td whitespace-nowrap text-[10.5px] text-muted">{fmtTime(r.ts)}</td>
                      <td className="td text-[11.5px]">{r.actor ?? '—'}</td>
                      <td className="td font-mono text-[10.5px]">{r.action}</td>
                      <td className="td max-w-[14rem] truncate font-mono text-[10.5px] text-muted">
                        {r.target ?? '—'}
                      </td>
                      <td className="td">
                        <Badge tone={r.result === 'ok' ? 'ok' : r.result === 'failed' ? 'bad' : 'neutral'}>
                          {r.result ?? '—'}
                        </Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <div className="space-y-4">
          <Card>
            <CardHeader title="修改密码" icon={<KeyRound size={13} />} />
            <div className="space-y-3 p-4">
              <Field label="当前密码">
                <input className="input" type="password" value={cur} onChange={(e) => setCur(e.target.value)} />
              </Field>
              <Field label="新密码" hint="至少 10 位且包含两类字符">
                <input className="input" type="password" value={next} onChange={(e) => setNext(e.target.value)} />
              </Field>
              <button className="btn-primary w-full" onClick={() => void change()}
                disabled={busy || !cur || !next}>
                {busy ? <Spinner /> : null} 更新密码
              </button>
            </div>
          </Card>

          <Card>
            <CardHeader title="安全模型" />
            <div className="space-y-2 p-4 text-[11.5px] leading-relaxed text-muted">
              <p>· 密码以 scrypt 加盐存储，会话 token 仅存哈希；写操作需要 CSRF 双提交令牌。</p>
              <p>· Agent 使用 32 字节共享密钥对每个请求做 HMAC-SHA256 签名，带时间戳与 nonce 防重放。</p>
              <p>· Agent 密钥以服务端主密钥派生的密钥流包装后存库，不落明文。</p>
              <p>· Agent 只能执行清单中登记的动作，参数按清单 schema 校验，命令以 argv 数组执行，从不拼接 shell 字符串。</p>
              <p>· 所有敏感字段在日志与 API 输出中脱敏。</p>
              <p className="tone-warn">· 默认只监听回环地址；请通过反向代理或 VPN 暴露管理入口。</p>
            </div>
          </Card>
        </div>
      </div>
    </div>
  )
}

interface AuditRow {
  id: number; ts: number; actor: string | null; action: string
  target: string | null; ip: string | null; result: string | null
}
