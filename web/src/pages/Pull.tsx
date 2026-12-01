import React, { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import {
  CheckCircle2, Copy, Download, KeyRound, RefreshCw, ShieldOff, Trash2, XCircle,
} from 'lucide-react'
import {
  api, fmtTime, KERNELS, KERNEL_LABEL, timeAgo,
  type PullKey, type PullLogEntry,
} from '../lib/api'
import { useStore } from '../lib/store'
import {
  Badge, Card, CardHeader, CopyButton, EmptyState, Field, Modal, Progress, Spinner,
  Toggle, useToast,
} from '../components/ui'

const STATE_TONE: Record<string, 'ok' | 'warn' | 'bad' | 'info' | 'neutral'> = {
  ready: 'ok', building: 'info', used: 'neutral', revoked: 'warn', failed: 'bad',
}
const STATE_LABEL: Record<string, string> = {
  ready: '就绪', building: '构建中', used: '已使用', revoked: '已撤销', failed: '失败',
}

export default function Pull() {
  const { hosts } = useStore()
  const { push } = useToast()
  const [keys, setKeys] = useState<PullKey[]>([])
  const [log, setLog] = useState<PullLogEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [open, setOpen] = useState(false)
  const [label, setLabel] = useState('')
  const [picked, setPicked] = useState<string[]>([...KERNELS])
  const [busy, setBusy] = useState(false)
  const [issued, setIssued] = useState<{ key: string; id: string; url: string } | null>(null)
  const [tab, setTab] = useState<'keys' | 'log'>('keys')

  const load = async () => {
    setLoading(true)
    try {
      const [k, l] = await Promise.all([
        api.get<{ keys: PullKey[] }>('/api/pull-keys'),
        api.get<{ entries: PullLogEntry[] }>('/api/pull-log?limit=200'),
      ])
      setKeys(k.keys ?? []); setLog(l.entries ?? [])
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }

  useEffect(() => {
    void load()
    // 构建中的密钥会自动刷新
    const t = setInterval(() => {
      setKeys((cur) => {
        if (cur.some((x) => x.state === 'building')) void load()
        return cur
      })
    }, 3000)
    return () => clearInterval(t)
  }, [])

  const issue = async () => {
    setBusy(true)
    try {
      const r = await api.post<{ key: string; id: string; state: string }>(
        '/api/pull-keys', { label, kernels: picked.length === KERNELS.length ? undefined : picked })
      const url = `${window.location.origin}/api/pull/${r.key}`
      setIssued({ key: r.key, id: r.id, url })
      setOpen(false); setLabel(''); setPicked([...KERNELS])
      await load()
      push('ok', '密钥已生成，构建完成后即可拉取')
    } catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  const revoke = async (k: PullKey) => {
    if (!window.confirm(`撤销密钥「${k.label}」？撤销后无法再拉取。`)) return
    try { await api.del(`/api/pull-keys/${k.id}`); await load(); push('ok', '已撤销') }
    catch (e) { push('err', e instanceof Error ? e.message : String(e)) }
  }

  const stats = useMemo(() => ({
    ready: keys.filter((k) => k.state === 'ready').length,
    used: keys.filter((k) => k.state === 'used').length,
    pulls: log.filter((l) => l.result === 'ok').length,
    bytes: log.filter((l) => l.result === 'ok').reduce((a, b) => a + (b.bytes ?? 0), 0),
  }), [keys, log])

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Mini label="可用密钥" value={String(stats.ready)} tone="ok" />
        <Mini label="已使用密钥" value={String(stats.used)} />
        <Mini label="成功拉取" value={String(stats.pulls)} />
        <Mini label="累计下发" value={`${(stats.bytes / 1024).toFixed(0)} KiB`} />
      </div>

      <Card>
        <div className="flex flex-col gap-3 p-4 sm:flex-row sm:items-start">
          <div className="min-w-0 flex-1">
            <div className="text-[13px] font-semibold">一个链接，拉全部四个内核</div>
            <div className="mt-1 space-y-1 text-[11.5px] leading-relaxed text-muted">
              <p>· 密钥<b className="text-ink">严格一次性</b>：客户端拉取一次后立即作废，需要重新生成。</p>
              <p>· 内容来自四个原项目<b className="text-ink">已生成</b>的客户端产物，控制中心只做打包与下发。</p>
              <p>· 应用配置由客户端各自的订阅/导入入口完成，<b className="text-ink">局域网分发产物由它们自己刷新</b>。</p>
            </div>
          </div>
          <button className="btn-primary shrink-0" onClick={() => setOpen(true)}>
            <KeyRound size={15} /> 生成拉取密钥
          </button>
        </div>
      </Card>

      <div className="flex gap-1 border-b border-line">
        {([['keys', '密钥'], ['log', '拉取日志']] as const).map(([k, t]) => (
          <button key={k} onClick={() => setTab(k)}
            className={clsx('-mb-px border-b-2 px-3 py-2 text-[13px] font-medium transition-colors',
              tab === k ? 'border-accent text-accent' : 'border-transparent text-muted hover:text-ink')}>
            {t}
          </button>
        ))}
        <button className="btn-ghost btn-sm ml-auto" onClick={() => void load()} disabled={loading}>
          {loading ? <Spinner /> : <RefreshCw size={13} />}
        </button>
      </div>

      {tab === 'keys' && (
        <Card>
          {keys.length === 0 ? (
            <EmptyState icon={<KeyRound size={18} />} title={loading ? '加载中…' : '还没有密钥'}
              hint="生成一条密钥，客户端执行 proxyctl pull <key> 即可一次性拉走四个内核的客户端配置。"
              action={<button className="btn-primary btn-sm" onClick={() => setOpen(true)}>生成密钥</button>} />
          ) : (
            <div className="table-wrap">
              <table className="w-full min-w-[860px]">
                <thead className="bg-elevated/40">
                  <tr>
                    <th className="th">标签</th>
                    <th className="th">状态</th>
                    <th className="th">包含内核</th>
                    <th className="th">生成</th>
                    <th className="th">使用情况</th>
                    <th className="th text-right">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {keys.map((k) => (
                    <tr key={k.id} className="row">
                      <td className="td">
                        <div className="text-[12.5px] font-medium">{k.label}</div>
                        <div className="font-mono text-[10px] text-muted">{k.id}</div>
                      </td>
                      <td className="td">
                        <Badge tone={STATE_TONE[k.state] ?? 'neutral'} dot>
                          {STATE_LABEL[k.state] ?? k.state}
                        </Badge>
                        {k.state === 'failed' && k.error && (
                          <div className="mt-1 max-w-[16rem] truncate text-[10px] text-red-400">
                            {k.error}
                          </div>
                        )}
                        {k.state === 'building' && (
                          <div className="mt-1.5 w-24"><Progress value={60} tone="accent" /></div>
                        )}
                      </td>
                      <td className="td">
                        <div className="flex flex-wrap gap-1">
                          {(k.kernels ?? []).map((x) => (
                            <Badge key={x} tone="info">{KERNEL_LABEL[x] ?? x}</Badge>
                          ))}
                        </div>
                      </td>
                      <td className="td text-[10.5px] text-muted">
                        {timeAgo(k.created_at)}
                        <div>{k.created_by ?? '—'}</div>
                      </td>
                      <td className="td text-[10.5px] text-muted">
                        {k.used_at
                          ? <><div>{fmtTime(k.used_at)}</div><div className="font-mono">{k.used_ip}</div></>
                          : '未使用'}
                      </td>
                      <td className="td">
                        <div className="flex justify-end gap-1">
                          {k.state === 'ready' && (
                            <span className="text-[10.5px] text-muted">已就绪，链接只在生成时显示</span>
                          )}
                          {(k.state === 'ready' || k.state === 'building') && (
                            <button className="btn-ghost btn-sm text-red-400" onClick={() => void revoke(k)}>
                              <Trash2 size={12} /> 撤销
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      {tab === 'log' && (
        <Card>
          <CardHeader title="拉取日志" subtitle="只记录谁在什么时候拉走了哪些内核" />
          {log.length === 0 ? <EmptyState title="还没有拉取记录" /> : (
            <div className="table-wrap">
              <table className="w-full min-w-[760px]">
                <thead className="bg-elevated/40">
                  <tr>
                    <th className="th">时间</th>
                    <th className="th">结果</th>
                    <th className="th">来源 IP</th>
                    <th className="th">内核</th>
                    <th className="th">大小</th>
                    <th className="th">备注</th>
                  </tr>
                </thead>
                <tbody>
                  {log.map((e) => (
                    <tr key={e.id} className="row">
                      <td className="td whitespace-nowrap text-[10.5px] text-muted">{fmtTime(e.ts)}</td>
                      <td className="td">
                        {e.result === 'ok'
                          ? <Badge tone="ok" dot>成功</Badge>
                          : e.result === 'rejected'
                            ? <Badge tone="warn" dot>已拒绝</Badge>
                            : <Badge tone="bad" dot>{e.result}</Badge>}
                      </td>
                      <td className="td font-mono text-[11px]">{e.ip ?? '—'}</td>
                      <td className="td text-[11px]">{e.kernels || '—'}</td>
                      <td className="td font-mono text-[10.5px]">
                        {e.bytes ? `${(e.bytes / 1024).toFixed(1)} KiB` : '—'}
                      </td>
                      <td className="td max-w-[16rem] truncate text-[10.5px] text-muted">
                        {e.detail || e.label || ''}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      {/* 生成密钥 */}
      <Modal open={open} onClose={() => setOpen(false)} title="生成一次性拉取密钥"
        footer={<>
          <button className="btn-outline" onClick={() => setOpen(false)}>取消</button>
          <button className="btn-primary" onClick={() => void issue()} disabled={busy || !picked.length}>
            {busy ? <Spinner /> : <KeyRound size={14} />} 生成
          </button>
        </>}>
        <div className="space-y-4">
          <Field label="标签" hint="用于区分是哪台客户端，例如 cc-lan / 笔记本">
            <input className="input" value={label} onChange={(e) => setLabel(e.target.value)}
              placeholder="cc-lan" />
          </Field>
          <div>
            <div className="mb-1.5 text-xs font-medium text-muted">包含哪些内核</div>
            <div className="space-y-1.5">
              {KERNELS.map((k) => (
                <label key={k} className="flex cursor-pointer items-center justify-between gap-3 rounded-lg border border-line px-3 py-2">
                  <span className="text-[12.5px]">{KERNEL_LABEL[k]}</span>
                  <Toggle checked={picked.includes(k)}
                    onChange={(v) => setPicked((p) => v ? [...p, k] : p.filter((x) => x !== k))} />
                </label>
              ))}
            </div>
            <div className="mt-1.5 text-[11px] text-muted">
              默认四个都选。只拉某一个时取消其余即可。
            </div>
          </div>
          <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11.5px] leading-relaxed text-amber-300">
            密钥严格一次性：客户端拉取一次后立即作废。如果链路丢包导致没收到响应，需要重新生成一条。
          </div>
        </div>
      </Modal>

      {/* 生成后的链接 */}
      <Modal open={!!issued} onClose={() => setIssued(null)} title="拉取命令" width="lg"
        footer={<button className="btn-primary" onClick={() => setIssued(null)}>我已保存</button>}>
        {issued && (
          <div className="space-y-3">
            <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11.5px] leading-relaxed text-amber-300">
              这个密钥<b>只显示这一次</b>。构建通常几秒完成；显示「就绪」后即可在客户端执行下面的命令。
            </div>
            <Field label="在客户端上执行（拉全部四个内核）">
              <div className="flex gap-2">
                <input className="input font-mono text-[11px]" readOnly
                  value={`proxyctl pull ${issued.key}`} />
                <CopyButton text={`proxyctl pull ${issued.key}`} />
              </div>
            </Field>
            <Field label="或直接拉取（一次性 URL）" hint="curl 只能拉一次；第二次会返回 410">
              <div className="flex gap-2">
                <input className="input font-mono text-[10.5px]" readOnly value={issued.url} />
                <CopyButton text={issued.url} />
              </div>
            </Field>
            <Field label="只拉某一个内核">
              <div className="rounded-lg bg-elevated/60 p-2.5 font-mono text-[11px] break-all">
                proxyctl pull {issued.key} --kernels xray
              </div>
            </Field>
            <Field label="拉到本地后一并调用原项目的导入命令（仅 Xray 有稳定 argv 入口）">
              <div className="rounded-lg bg-elevated/60 p-2.5 font-mono text-[11px]">
                proxyctl pull {issued.key} --apply
              </div>
            </Field>
          </div>
        )}
      </Modal>
    </div>
  )
}

function Mini({ label, value, tone }: { label: string; value: string; tone?: 'ok' }) {
  return (
    <div className="card px-3.5 py-3">
      <div className="text-[11px] text-muted">{label}</div>
      <div className={clsx('mt-1 text-xl font-semibold tabular-nums',
        tone === 'ok' ? 'text-emerald-400' : '')}>{value}</div>
    </div>
  )
}
