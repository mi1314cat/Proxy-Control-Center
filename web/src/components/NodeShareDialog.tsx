import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Link2, Share2, XCircle } from 'lucide-react'
import {
  api, fmtTime, type NodeClientConfig, type NodeRow,
  type NodeShareResult,
} from '../lib/api'
import { visibleFormats, formatRole, formatDisplayLabel } from '../lib/shareFormats'
import { absoluteShareUrl } from '../lib/shareUrl'
import {
  CopyButton, Field, LoadingState, Modal, Spinner, useToast,
} from './ui'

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

export interface NodeShareDialogProps {
  open: boolean
  onClose: () => void
  /** 内核项目 id：xray / mihomo / sing-box / hysteria2 */
  project: string
  /** 可预选的节点：节点 id、name 或 node_key 都认 */
  node?: string
  /** 仅用于标题说明（不参与请求） */
  label?: string
}

/** 单节点分享：只问「节点 / 有效期 / 次数 / 本内核格式 + Mihomo 格式」。
 *
 *  内容与格式都来自 `node_client.build()`（经 `/api/nodes/{id}/client-config`），
 *  PCC 不手拼、不拿别的格式顶替；没有产物的格式不会出现在这里。
 *  有效期/次数只给正整数，不提供「永久 / 不限」（与 HY2 同一安全口径）。
 */
export function NodeShareDialog({ open, onClose, project, node, label }:
  NodeShareDialogProps) {
  const { push } = useToast()
  const [nodes, setNodes] = useState<NodeRow[]>([])
  const [nodesLoading, setNodesLoading] = useState(false)
  const [nodesError, setNodesError] = useState('')
  const [nodeId, setNodeId] = useState('')
  const [clientCfg, setClientCfg] = useState<NodeClientConfig | null>(null)
  const [formatsLoading, setFormatsLoading] = useState(false)
  const [ttl, setTtl] = useState(24)
  const [maxUses, setMaxUses] = useState(1)
  const [wantNative, setWantNative] = useState(true)
  const [wantMihomo, setWantMihomo] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<NodeShareResult | null>(null)
  const nodeReq = useRef(0)
  const fmtReq = useRef(0)

  // 打开 / 换项目：重读当前内核的服务端节点，并按传入的 node 预选
  useEffect(() => {
    if (!open || !project) return
    let alive = true
    setNodesLoading(true)
    setNodesError('')
    api.get<{ nodes: NodeRow[] }>(
      `/api/nodes?project_id=${encodeURIComponent(project)}&role=server`)
      .then((r) => {
        if (!alive) return
        const list = r.nodes ?? []
        setNodes(list)
        const want = String(node || '').trim()
        const hit = want
          ? (list.find((n) => n.id === want)
            ?? list.find((n) => (n.name || '') === want)
            ?? list.find((n) => (n.node_key || '') === want))
          : null
        setNodeId((prev) => hit?.id
          ?? (want ? '' : (list.some((n) => n.id === prev) ? prev : (list[0]?.id || ''))))
      })
      .catch((e) => {
        if (!alive) return
        setNodes([])
        setNodeId('')
        setNodesError(e instanceof Error ? e.message : String(e))
      })
      .finally(() => { if (alive) setNodesLoading(false) })
    return () => { alive = false }
  }, [open, project, node])

  // 打开 / 换节点：清掉上一次的结果与错误
  useEffect(() => {
    if (!open) return
    setResult(null)
    setError('')
  }, [open, nodeId])

  // 节点变了：读这个节点自己的产物 → 决定哪两种格式真的存在
  useEffect(() => {
    const seq = fmtReq.current + 1
    fmtReq.current = seq
    setClientCfg(null)
    setResult(null)
    setError('')
    if (!open || !nodeId) {
      setFormatsLoading(false)
      return
    }
    setFormatsLoading(true)
    api.get<NodeClientConfig>(`/api/nodes/${encodeURIComponent(nodeId)}/client-config`)
      .then((cfg) => {
        if (seq !== fmtReq.current) return
        setClientCfg(cfg)
      })
      .catch((e) => {
        if (seq !== fmtReq.current) return
        setClientCfg({ ok: false, reason: e instanceof Error ? e.message : String(e) })
      })
      .finally(() => { if (seq === fmtReq.current) setFormatsLoading(false) })
  }, [open, nodeId])

  const available = useMemo(() => {
    const list = visibleFormats(project, clientCfg?.formats)
    const hasNative = list.some((f) => formatRole(project, f) === 'native')
    const hasMihomo = list.some((f) => formatRole(project, f) === 'mihomo')
    return { hasNative, hasMihomo, list }
  }, [project, clientCfg])

  // 格式可用性变化后，默认勾上存在的两种；不存在的强制取消
  useEffect(() => {
    if (!open) return
    setWantNative(available.hasNative)
    setWantMihomo(available.hasMihomo)
  }, [open, available.hasNative, available.hasMihomo])

  const nativeLabel = useMemo(() => {
    const f = available.list.find((x) => formatRole(project, x) === 'native')
    return f ? formatDisplayLabel(project, f) : '本内核格式'
  }, [available, project])

  const chosenFormats = useMemo(() => {
    const out: ('native' | 'mihomo')[] = []
    if (wantNative && available.hasNative) out.push('native')
    if (wantMihomo && available.hasMihomo) out.push('mihomo')
    return out
  }, [wantNative, wantMihomo, available])

  const submit = async () => {
    if (!nodeId || !chosenFormats.length || busy) return
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const res = await api.post<NodeShareResult>(
        `/api/nodes/${encodeURIComponent(nodeId)}/shares`,
        { ttl_hours: ttl, max_uses: maxUses, formats: chosenFormats })
      setResult(res)
      push('ok', `已生成 ${res.shares?.length ?? 0} 条分享链接`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const selected = nodes.find((n) => n.id === nodeId)
  const title = (
    <span className="flex items-center gap-2">
      <Share2 size={14} /> 分享节点
      {label || selected?.name
        ? <span className="text-[11.5px] font-normal text-muted">· {label || selected?.name}</span>
        : null}
    </span>
  )

  return (
    <Modal open={open} onClose={onClose} title={title} width="lg"
      footer={<>
        <button className="btn-outline btn-sm" onClick={onClose}>关闭</button>
        <button className="btn-primary btn-sm" onClick={() => void submit()}
          disabled={busy || !nodeId || !chosenFormats.length}>
          {busy ? <Spinner /> : <Link2 size={13} />} 生成分享
        </button>
      </>}>
      <div className="space-y-3" data-node-share-dialog>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="节点" hint="当前所选内核里的服务端节点；默认预选你点进来的那一个">
            <select className="input" value={nodeId} data-share-node
              onChange={(e) => setNodeId(e.target.value)} disabled={nodesLoading}>
              {nodes.length === 0 && (
                <option value="">{nodesLoading ? '正在读节点…' : '当前内核没有节点'}</option>
              )}
              {nodes.map((n) => (
                <option key={n.id} value={n.id}>
                  {(n.name || n.node_key)} · {n.protocol || '—'} · {n.port ?? '—'}
                </option>
              ))}
            </select>
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="有效期">
              <select className="input" value={String(ttl)} data-share-ttl
                onChange={(e) => { setTtl(Number(e.target.value)); setResult(null) }}>
                {TTL_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </Field>
            <Field label="最多领取次数">
              <select className="input" value={String(maxUses)} data-share-uses
                onChange={(e) => { setMaxUses(Number(e.target.value)); setResult(null) }}>
                {USE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </Field>
          </div>
        </div>

        <div className="rounded-lg border border-line px-3 py-2.5">
          <div className="text-[11.5px] font-medium text-muted">格式（只显示有产物的）</div>
          {formatsLoading ? (
            <div className="mt-2 flex items-center gap-2 text-[11.5px] text-muted"><Spinner /> 正在读这个节点的产物…</div>
          ) : nodesError ? (
            <div className="mt-2 text-[11.5px] leading-relaxed tone-danger tone-panel rounded-md border px-2.5 py-2">
              读节点失败：{nodesError}
            </div>
          ) : clientCfg && !clientCfg.ok ? (
            <div className="mt-2 text-[11.5px] leading-relaxed tone-warn tone-panel rounded-md border px-2.5 py-2">
              这个节点暂时没有可分享的产物：{clientCfg.reason || '内核没有给出原因'}
            </div>
          ) : (
            <div className="mt-2 flex flex-wrap items-center gap-4 text-[12px]">
              {available.hasNative ? (
                <label className="flex cursor-pointer items-center gap-2">
                  <input type="checkbox" checked={wantNative} data-share-format-native
                    onChange={(e) => { setWantNative(e.target.checked); setResult(null) }} />
                  <span>{nativeLabel}</span>
                </label>
              ) : null}
              {available.hasMihomo ? (
                <label className="flex cursor-pointer items-center gap-2">
                  <input type="checkbox" checked={wantMihomo} data-share-format-mihomo
                    onChange={(e) => { setWantMihomo(e.target.checked); setResult(null) }} />
                  <span>Mihomo YAML</span>
                </label>
              ) : null}
              {!available.hasNative && !available.hasMihomo && (
                <span className="text-[11.5px] text-muted">
                  这个节点没有「本内核格式」或「Mihomo YAML」的产物。
                </span>
              )}
            </div>
          )}
          <div className="mt-1.5 text-[10.5px] leading-relaxed text-faint">
            分享链接无认证：默认 24 小时 / 1 次。PCC 不提供「永久 / 不限次」，避免节点口令被永久泄露。
          </div>
        </div>

        {!nodesLoading && nodes.length === 0 && node && (
          <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11.5px] leading-relaxed">
            当前内核下没找到节点「{node}」：可能刚建完还没清点到，或节点名不匹配。
            先关掉弹窗刷新一次，再从这个节点重新打开分享。
          </div>
        )}

        {error && (
          <div className="tone-danger tone-panel flex items-start gap-1.5 rounded-lg border px-3 py-2 text-[11.5px] leading-relaxed">
            <XCircle size={12} className="mt-0.5 shrink-0" />
            <span className="whitespace-pre-wrap break-words">{error}</span>
          </div>
        )}

        {result && (
          <div className="space-y-2 rounded-lg border border-line bg-ok-soft/20 px-3 py-2.5" data-share-result>
            <div className="text-[12px] font-medium">
              已生成 · {result.node} · {result.ttl_hours >= 24 ? `${Math.round(result.ttl_hours / 24)} 天` : `${result.ttl_hours} 小时`}
              {' '}· 最多 {result.max_uses} 次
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
                      {s.max_uses ? (
                        <span className="text-[10.5px] text-faint">最多 {s.max_uses} 次</span>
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
  )
}
