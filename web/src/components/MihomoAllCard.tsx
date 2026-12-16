import React, { useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, Layers, Link2, Share2, XCircle } from 'lucide-react'
import {
  api, fmtTime, KERNEL_LABEL, MIHOMO_ALL, type ChannelStatus, type NodeShareLink,
} from '../lib/api'
import { absoluteShareUrl } from '../lib/shareUrl'
import { Badge, Card, CardHeader, CopyButton, Field, Modal, Spinner, useToast } from './ui'

const TTL_OPTIONS = [
  { value: 1, label: '1 小时' },
  { value: 24, label: '24 小时（默认）' },
  { value: 168, label: '7 天' },
  { value: 720, label: '30 天' },
]
const USE_OPTIONS = [
  { value: 1, label: '1 次（默认）' },
  { value: 10, label: '10 次' },
  { value: 100, label: '100 次' },
]

interface ContentShareResult {
  ok: boolean
  channel: string
  label: string
  ttl_hours: number
  max_uses: number
  shares: NodeShareLink[]
  share_port?: string
}

function kernelNames(ids: string[]): string {
  return ids.map((id) => KERNEL_LABEL[id] || id).join('、') || '（无）'
}

/** 「Mihomo 总配置（四内核合集）」卡片。
 *
 *  展示的是订阅里的 `mihomo-all` 通道：四内核各自写好的 mihomo 兼容产物聚合成
 *  一份完整客户端配置（proxies + proxy-groups + rules）。来源内核、节点数、
 *  最近更新、缺了哪个内核或解析失败都**如实显示**；生成分享走 `/api/sub-content/shares`
 *  （复用 Share-Service，TTL / 次数必须 > 0）。
 */
export default function MihomoAllCard({ channels }:
  { channels?: Record<string, ChannelStatus> }) {
  const { push } = useToast()
  const [local, setLocal] = useState<Record<string, ChannelStatus> | null>(null)
  const [loadErr, setLoadErr] = useState('')
  const [loading, setLoading] = useState(false)
  const [openShare, setOpenShare] = useState(false)
  const [ttl, setTtl] = useState(24)
  const [maxUses, setMaxUses] = useState(1)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<ContentShareResult | null>(null)

  useEffect(() => {
    if (channels) return
    let alive = true
    setLoading(true)
    api.get<{ channels?: Record<string, ChannelStatus> }>('/api/subscriptions')
      .then((r) => { if (alive) { setLocal(r.channels ?? {}); setLoadErr('') } })
      .catch((e) => {
        if (alive) setLoadErr(e instanceof Error ? e.message : String(e))
      })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [channels])

  const status = (channels ?? local ?? {})[MIHOMO_ALL]
  const sources = (status?.sources ?? []).filter(Boolean)
  const missing = (status?.missing_kernels ?? []).filter(Boolean)
  const updatedAt = status?.updated_at || status?.generated_at || null

  const submit = async () => {
    if (busy) return
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const res = await api.post<ContentShareResult>('/api/sub-content/shares', {
        channel: MIHOMO_ALL, ttl_hours: ttl, max_uses: maxUses,
      })
      setResult(res)
      push('ok', `已生成 ${res.shares?.length ?? 0} 条总配置分享链接`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card data-mihomo-all-card className="border-accent/40">
      <CardHeader
        icon={<Layers size={15} className="text-accent" />}
        title="Mihomo 总配置（四内核合集）"
        subtitle="四内核各自写好的 mihomo 兼容产物聚合成一份完整客户端配置（proxies + 代理组 + 规则）"
        right={<div className="flex flex-wrap items-center gap-2">
          {status?.available
            ? <Badge tone="ok" dot>可用</Badge>
            : <Badge tone="warn">缺产物</Badge>}
          <button className="btn-primary btn-sm" data-mihomo-all-share
            disabled={!status?.available}
            onClick={() => { setOpenShare(true); setResult(null); setError('') }}>
            <Share2 size={13} /> 生成分享
          </button>
        </div>}
      />
      <div className="space-y-2 px-4 py-3 text-[11.5px] leading-relaxed">
        {loading && !channels && (
          <div className="flex items-center gap-2 text-muted"><Spinner /> 正在读取聚合通道…</div>
        )}
        {loadErr && (
          <div className="tone-danger tone-panel rounded-md border px-2.5 py-2">
            读不到聚合通道：{loadErr}
          </div>
        )}
        {!loading && !loadErr && !status && (
          <div className="tone-warn tone-panel rounded-md border px-2.5 py-2">
            后端没有返回 `mihomo-all` 通道状态；无法确认四内核总配置是否可用。
          </div>
        )}
        {status && !status.available && (
          <div className="tone-warn tone-panel rounded-md border px-2.5 py-2">
            <div className="flex items-start gap-1.5">
              <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
              <span>当前总配置不可用：{status.reason || '内核没有给出原因'}</span>
            </div>
          </div>
        )}
        {status?.available && (
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-lg border border-line px-2.5 py-2">
              <div className="text-[10.5px] text-faint">节点数</div>
              <div className="mt-0.5 font-semibold tabular-nums">{status.count} 个</div>
            </div>
            <div className="rounded-lg border border-line px-2.5 py-2">
              <div className="text-[10.5px] text-faint">来源内核</div>
              <div className="mt-0.5">{kernelNames(sources)}</div>
            </div>
            <div className="rounded-lg border border-line px-2.5 py-2">
              <div className="text-[10.5px] text-faint">最近更新</div>
              <div className="mt-0.5">{updatedAt ? fmtTime(updatedAt) : '读不到'}</div>
            </div>
            <div className="rounded-lg border border-line px-2.5 py-2">
              <div className="text-[10.5px] text-faint">产物大小 / 格式</div>
              <div className="mt-0.5 truncate">{status.bytes} B · {status.format}</div>
            </div>
          </div>
        )}
        {status && missing.length > 0 && (
          <div className="tone-warn tone-panel rounded-md border px-2.5 py-2">
            <div className="flex items-start gap-1.5">
              <AlertTriangle size={12} className="mt-0.5 shrink-0 text-warn" />
              <span>
                缺来源内核：{kernelNames(missing)}。这份总配置只包含已有产物的内核，
                不会用空文件冒充缺的那一个。
              </span>
            </div>
          </div>
        )}
        {status && (status.skipped_count ?? 0) > 0 && (
          <div className="tone-warn tone-panel rounded-md border px-2.5 py-2"
            title={(status.skipped ?? []).map((s) => `${s.file || '?'}: ${s.reason}`).join('\n')}>
            {status.skipped_count} 个产物/节点未能聚合（悬停看原因）。
          </div>
        )}
        {status?.available && (
          <div className="text-[10.5px] leading-relaxed text-faint">
            这里与「统一订阅」的 `mihomo-all` 通道同源；命名固定为
            「Mihomo 总配置（四内核合集）」。生成分享后链接带 TTL 和次数，可在「分享」页单独撤销。
          </div>
        )}
      </div>

      <Modal open={openShare} onClose={() => setOpenShare(false)}
        title={<span className="flex items-center gap-2"><Layers size={14} /> 分享 Mihomo 总配置（四内核合集）</span>}
        footer={<>
          <button className="btn-outline btn-sm" onClick={() => setOpenShare(false)}>关闭</button>
          <button className="btn-primary btn-sm" onClick={() => void submit()}
            disabled={busy || !status?.available}>
            {busy ? <Spinner /> : <Link2 size={13} />} 生成分享
          </button>
        </>}>
        <div className="space-y-3" data-mihomo-all-share-dialog>
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="有效期">
              <select className="input" value={String(ttl)} data-mihomo-all-ttl
                onChange={(e) => { setTtl(Number(e.target.value)); setResult(null) }}>
                {TTL_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </Field>
            <Field label="最多领取次数">
              <select className="input" value={String(maxUses)} data-mihomo-all-uses
                onChange={(e) => { setMaxUses(Number(e.target.value)); setResult(null) }}>
                {USE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </Field>
          </div>
          <div className="text-[10.5px] leading-relaxed text-faint">
            分享内容 = 当前四内核聚合产物（{status?.count ?? 0} 个节点）；TTL / 次数必须大于 0，
            不提供永久或不限次。失败原因原样显示。
          </div>
          {error && (
            <div className="tone-danger tone-panel flex items-start gap-1.5 rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
              <XCircle size={12} className="mt-0.5 shrink-0" />
              <span className="whitespace-pre-wrap break-words">{error}</span>
            </div>
          )}
          {result && (
            <div className="space-y-2 rounded-lg border border-line bg-ok-soft/20 px-3 py-2.5"
              data-mihomo-all-share-result>
              <div className="flex items-center gap-1.5 text-[12px] font-medium">
                <CheckCircle2 size={13} className="text-ok" />
                已生成 · 全部 {result.shares?.length ?? 0} 条 · 最多 {result.max_uses} 次
              </div>
              {(result.shares ?? []).map((s, i) => {
                const abs = absoluteShareUrl(s.url, result.share_port)
                return (
                  <div key={`${s.format}-${i}`} className="rounded-md border border-line bg-surface px-2.5 py-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[11.5px] font-medium">{s.label}</span>
                      <div className="flex items-center gap-1.5">
                        {s.expires_at ? (
                          <span className="text-[10.5px] text-faint">到期 {fmtTime(s.expires_at)}</span>
                        ) : null}
                        <CopyButton text={abs} label="复制链接" />
                      </div>
                    </div>
                    <a className="mt-1 block break-all font-mono text-[10.5px] text-accent"
                      href={abs} target="_blank" rel="noreferrer">{abs}</a>
                  </div>
                )
              })}
              {result.share_port
                ? <div className="text-[10.5px] leading-relaxed text-faint">
                    链接拼在分享服务端口 {result.share_port} 上；若地址不可达，请确认 Share-Service 在运行。
                  </div>
                : <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[10.5px] leading-relaxed">
                    没读到分享服务端口：上面的链接可能打不开，先到「分享」页确认分享服务状态。
                  </div>}
            </div>
          )}
        </div>
      </Modal>
    </Card>
  )
}
