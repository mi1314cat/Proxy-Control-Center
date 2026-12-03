import React, { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, Download, Link2, Save, Trash2, XCircle, ShieldAlert, ShieldCheck } from 'lucide-react'
import clsx from 'clsx'
import { api, fmtTime, KERNELS, KERNEL_LABEL } from '../lib/api'
import { Badge, Card, CardHeader, Field, PageHeader, Spinner, useToast, ProjectMark } from '../components/ui'

interface SubState {
  configured: boolean
  url_masked: string
  label: string
  saved_at: number | null
  last_sync: number | null
  last_result: string
  last_kernels: string[]
}

interface SyncResult {
  kernel: string
  ok: boolean
  stage: string
  message: string
  rolled_back?: boolean
  validation?: { cmd?: string; ok?: boolean; detail?: string }
}

export default function ClientSubPanel() {
  const { push } = useToast()
  const [sub, setSub] = useState<SubState | null>(null)
  const [url, setUrl] = useState('')
  const [label, setLabel] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [syncing, setSyncing] = useState<string | null>(null)
  const [probe, setProbe] = useState<any>(null)
  const [cert, setCert] = useState<{ fingerprint: string; subject?: string } | null>(null)
  const [proxy, setProxy] = useState<{ host: string; port: number } | null>(null)
  const [results, setResults] = useState<SyncResult[] | null>(null)
  const [manifest, setManifest] = useState<any>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.get<{ subscription: SubState; proxy?: { host: string; port: number } | null }>(
        '/api/client/subscription')
      setSub(r.subscription)
      setProxy(r.proxy ?? null)
      setLabel(r.subscription.label || '')
    } catch (e) {
      const err = e as any
      if (err?.code === 'untrusted_cert') {
        const d = (err.detail ?? {}) as any
        setCert({ fingerprint: d.fingerprint || '', subject: d.subject })
        push('info', '服务端证书不受信任，请先信任证书')
      } else {
        push('err', e instanceof Error ? e.message : String(e))
      }
    } finally {
      setLoading(false)
    }
  }, [push])

  useEffect(() => { void load() }, [load])

  const saveUrl = async () => {
    setSaving(true)
    setProbe(null)
    try {
      const r = await api.post<{ subscription: SubState; probe: any }>(
        '/api/client/subscription', { url, label })
      setSub(r.subscription)
      setProbe(r.probe)
      if (r.probe?.ok) {
        setManifest(r.probe)
        push('ok', '订阅已保存，通道可用')
      } else {
        push('err', r.probe?.message || '订阅已保存但探测失败')
      }
      setUrl('')
    } catch (e) {
      const err = e as any
      if (err?.code === 'untrusted_cert') {
        const d = (err.detail ?? {}) as any
        setCert({ fingerprint: d.fingerprint || '', subject: d.subject })
        push('info', '服务端证书不受信任，请先信任证书')
      } else {
        push('err', e instanceof Error ? e.message : String(e))
      }
    } finally {
      setSaving(false)
    }
  }

  const trustCert = async () => {
    if (!cert?.fingerprint) { push('err', '没有可用的证书指纹'); return }
    setSaving(true)
    try {
      await api.post('/api/client/subscription/accept-cert', { fingerprint: cert.fingerprint })
      setCert(null)
      push('ok', '已信任该证书（按指纹校验），正在重新探测…')
      const r = await api.post<{ probe: any }>('/api/client/subscription', { url })
      setProbe(r.probe)
      if (r.probe?.ok) setManifest(r.probe)
      await load()
    } catch (e) {
      push('err', e instanceof Error ? e.message : String(e))
    } finally { setSaving(false) }
  }

  const clear = async () => {
    if (!confirm('清除已保存的订阅？')) return
    try {
      await api.del('/api/client/subscription')
      setSub(null); setManifest(null); setResults(null)
      push('ok', '已清除')
      await load()
    } catch (e) {
      const err = e as any
      if (err?.code === 'untrusted_cert') {
        const d = (err.detail ?? {}) as any
        setCert({ fingerprint: d.fingerprint || '', subject: d.subject })
        push('info', '服务端证书不受信任，请先信任证书')
      } else {
        push('err', e instanceof Error ? e.message : String(e))
      }
    }
  }

  const sync = async (kernels: string[], dryRun: boolean) => {
    setSyncing(kernels.length > 1 ? 'all' : kernels[0])
    setResults(null)
    try {
      const r = await api.post<{ ok: boolean; results: SyncResult[]; manifest: any }>(
        '/api/client/subscription/sync', { kernels, dry_run: dryRun })
      setResults(r.results)
      push(r.ok ? 'ok' : 'err',
        r.ok ? '同步完成' : `部分失败：${r.results.filter((x) => !x.ok).length} 个`)
      await load()
    } catch (e) {
      const err = e as any
      if (err?.code === 'untrusted_cert') {
        const d = (err.detail ?? {}) as any
        setCert({ fingerprint: d.fingerprint || '', subject: d.subject })
        push('info', '服务端证书不受信任，请先信任证书')
      } else {
        push('err', e instanceof Error ? e.message : String(e))
      }
    } finally {
      setSyncing(null)
    }
  }

  if (loading) {
    return <div className="flex h-32 items-center justify-center"><Spinner /></div>
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="订阅管理"
        subtitle="只需保存一条主链接；同步时按内核分别调用原生导入"
        badge={<Badge tone="info">Client</Badge>}
        actions={sub?.configured ? (
          <button className="btn-outline btn-sm" onClick={() => void clear()}>
            <Trash2 size={13} /> 清除订阅
          </button>
        ) : undefined}
      />
      {/* 证书不受信任：显示指纹，由用户确认后按指纹信任（TOFU） */}
      {cert && (
        <Card className="border-warn/40 bg-warn-soft/40">
          <CardHeader title="服务端证书不受信任" icon={<ShieldAlert size={14} />} dense
            subtitle="常见于自签证书（例如还没配反向代理的服务器）" />
          <div className="space-y-2 p-4">
            <div className="text-[11.5px] leading-relaxed text-muted">
              确认这个指纹和你服务器上的证书一致，再点「信任」。
              信任后 PCC 会**只认这个指纹**：证书一旦更换，连接会被拒绝，需要重新信任。
            </div>
            <div className="rounded-lg border border-line bg-surface px-3 py-2">
              <div className="text-[10.5px] text-faint">SHA-256 指纹</div>
              <code className="mt-0.5 block break-all font-mono text-[12px]">
                {(cert.fingerprint || '').replace(/(.{2})(?=.)/g, '$1:')}
              </code>
              {cert.subject && (
                <div className="mt-1 text-[10.5px] text-faint">主题：{cert.subject}</div>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button className="btn-primary btn-sm" onClick={() => void trustCert()} disabled={saving}>
                {saving ? <Spinner /> : <ShieldCheck size={13} />} 信任此证书
              </button>
              <button className="btn-ghost btn-sm" onClick={() => void saveUrl()}>
                重新探测
              </button>
            </div>
          </div>
        </Card>
      )}

      <Card>
        <CardHeader title="四合一订阅" icon={<Link2 size={14} />}
          subtitle="只需保存一条主链接；同步时按内核分别调用原生导入"
 />

        <div className="space-y-3 p-4">
          {sub?.configured && (
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-elevated px-3 py-1.5 text-[11px]">
              <span className="text-muted">拉取通道</span>
              {proxy
                ? <><Badge tone="ok" dot>本地代理</Badge>
                    <code className="font-mono text-[10.5px]">{proxy.host}:{proxy.port}</code>
                    <span className="text-faint">（利用本机内核已有的稳定连接，避免直连公网抖动）</span></>
                : <><Badge tone="warn" dot>直连</Badge>
                    <span className="text-faint">未发现可用的本地 HTTP 代理端口</span></>}
            </div>
          )}
          {!sub?.configured ? (
            <>
              <Field label="订阅地址" hint="形如 https://<server>/sub/<token>">
                <input className="input" value={url} placeholder="https://…/sub/…"
                  onChange={(e) => setUrl(e.target.value)} />
              </Field>
              <Field label="标签（可选）">
                <input className="input" value={label} onChange={(e) => setLabel(e.target.value)}
                  placeholder="RN 主力" />
              </Field>
              <button className="btn-primary btn-sm" onClick={() => void saveUrl()} disabled={saving || !url}>
                {saving ? <Spinner /> : <Save size={14} />} 保存并验证
              </button>
            </>
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2 text-[12px]">
                <Badge tone="ok">已配置</Badge>
                <span className="font-mono text-[11px] text-muted">{sub.url_masked}</span>
                {sub.label && <Badge>{sub.label}</Badge>}
              </div>
              <div className="grid grid-cols-2 gap-2 text-[11px] text-muted sm:grid-cols-3">
                <div>保存于 {fmtTime(sub.saved_at)}</div>
                <div>上次同步 {sub.last_sync ? fmtTime(sub.last_sync) : '从未'}</div>
                <div>结果 {sub.last_result || '—'}</div>
              </div>

              {manifest?.kernels && (
                <div className="grid gap-1.5 sm:grid-cols-2">
                  {manifest.kernels.map((k: any) => (
                    <div key={k[0]} className={clsx('flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-[11.5px]',
                      k[1] ? 'border-emerald-500/25' : 'border-line/60 opacity-70')}>
                      <ProjectMark projectId={k[0]} name={KERNEL_LABEL[k[0]]} size="sm" />
                      <span className="flex-1">{KERNEL_LABEL[k[0]] ?? k[0]}</span>
                      <span className="text-muted">{k[1] ? `${k[2]} 个` : '无内容'}</span>
                    </div>
                  ))}
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2 border-t border-line/60 pt-3">
                <button className="btn-primary btn-sm" disabled={!!syncing}
                  onClick={() => void sync([...KERNELS], false)}>
                  {syncing === 'all' ? <Spinner /> : <Download size={14} />} 同步全部
                </button>
                {KERNELS.map((k) => (
                  <button key={k} className="btn-ghost btn-sm" disabled={!!syncing}
                    onClick={() => void sync([k], false)}>
                    {syncing === k ? <Spinner /> : null} 仅 {KERNEL_LABEL[k]}
                  </button>
                ))}
                <button className="btn-ghost btn-sm" disabled={!!syncing}
                  onClick={() => void sync([...KERNELS], true)}>
                  预览（不落盘）
                </button>
              </div>
              <div className="text-[10.5px] leading-relaxed text-muted">
                计数规则：一次同步（含四个通道）只扣 1 次额度；单内核同步也是 1 次；
                失败请求不计次数。同步会先校验再原子替换，失败自动回滚旧配置。
              </div>
            </>
          )}
        </div>
      </Card>

      {results && (
        <Card>
          <CardHeader title="同步结果" subtitle="逐个内核独立记录" />
          <div className="space-y-1.5 p-4">
            {results.map((r) => (
              <div key={r.kernel} className={clsx('rounded-lg border px-3 py-2',
                r.ok ? 'border-emerald-500/25 bg-emerald-500/5' : 'border-red-500/25 bg-red-500/5')}>
                <div className="flex items-center gap-2">
                  {r.ok ? <CheckCircle2 size={13} className="text-emerald-400" />
                    : <XCircle size={13} className="text-red-400" />}
                  <span className="text-[12.5px] font-medium">{KERNEL_LABEL[r.kernel] ?? r.kernel}</span>
                  <Badge tone={r.ok ? 'ok' : 'bad'}>{r.stage}</Badge>
                  {r.rolled_back && <Badge tone="warn">已回滚</Badge>}
                </div>
                <div className="mt-0.5 text-[11.5px] text-muted">{r.message}</div>
                {r.validation?.detail && (
                  <div className="mt-0.5 font-mono text-[10px] text-muted">
                    {r.validation.cmd}: {r.validation.detail.slice(0, 120)}
                  </div>
                )}
              </div>
            ))}
          </div>
        </Card>
      )}

      {probe && !probe.ok && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/8 px-3 py-2 text-[11.5px] text-amber-300">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> {probe.message}
        </div>
      )}
    </div>
  )
}
