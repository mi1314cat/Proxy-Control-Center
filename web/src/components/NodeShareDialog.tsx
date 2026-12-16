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
  /** 角色：节点属于该角色的工作区（服务端节点只在 server 创建/分享）。 */
  role?: 'server' | 'client'
}

/** 单节点 / 多节点 / 全部节点分享：问「节点（可多选/全选）/ 有效期 / 次数 /
 *  本内核格式 + Mihomo 格式」。
 *
 *  * 单节点仍走已发布的 `POST /api/nodes/{id}/shares`（语义不变）；
 *  * 多节点 / 全部节点走 `POST /api/node-shares`，生成**一条聚合分享**
 *    （xray=URI 列表、mihomo=YAML、sing-box=outbounds JSON），内容由后端从
 *    `sub_content` 的真实聚合产物里过滤，不在前端手拼；
 *  * 格式可用性来自每个选中节点自己的 `/client-config` 并集；没有产物的格式不出现。
 *  * 有效期/次数只给正整数，不提供「永久 / 不限」（与 HY2 同一安全口径）。
 */
export function NodeShareDialog({ open, onClose, project, node, label, role = 'server' }:
  NodeShareDialogProps) {
  const { push } = useToast()
  const [nodes, setNodes] = useState<NodeRow[]>([])
  const [nodesLoading, setNodesLoading] = useState(false)
  const [nodesError, setNodesError] = useState('')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [avail, setAvail] = useState<{
    hasNative: boolean
    hasMihomo: boolean
    nativeLabel: string
    reason: string
  }>({ hasNative: false, hasMihomo: false, nativeLabel: '本内核格式', reason: '' })
  const [formatsLoading, setFormatsLoading] = useState(false)
  const [ttl, setTtl] = useState(24)
  const [maxUses, setMaxUses] = useState(1)
  const [wantNative, setWantNative] = useState(true)
  const [wantMihomo, setWantMihomo] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState<NodeShareResult | null>(null)
  const fmtReq = useRef(0)

  // 打开 / 换项目：重读当前内核的服务端节点，并按传入的 node 预选。
  // 没传 node（从「分享」页通用入口进来）默认**全选当前内核**——用户要的
  // 就是「全选 / 全部节点」，不再默认只给第一个。
  useEffect(() => {
    if (!open || !project) return
    let alive = true
    setNodesLoading(true)
    setNodesError('')
    api.get<{ nodes: NodeRow[] }>(
      `/api/nodes?project_id=${encodeURIComponent(project)}&role=${encodeURIComponent(role)}`)
      .then((r) => {
        if (!alive) return
        const list = r.nodes ?? []
        setNodes(list)
        const want = String(node || '').trim()
        if (want) {
          const hit = list.find((n) => n.id === want)
            ?? list.find((n) => (n.name || '') === want)
            ?? list.find((n) => (n.node_key || '') === want)
          setSelectedIds(hit ? [hit.id] : [])
        } else {
          setSelectedIds(list.map((n) => n.id))
        }
      })
      .catch((e) => {
        if (!alive) return
        setNodes([])
        setSelectedIds([])
        setNodesError(e instanceof Error ? e.message : String(e))
      })
      .finally(() => { if (alive) setNodesLoading(false) })
    return () => { alive = false }
  }, [open, project, node, role])

  // 选择变了：清掉上一次的结果与错误
  useEffect(() => {
    if (!open) return
    setResult(null)
    setError('')
  }, [open, selectedIds])

  // 选中的节点变了：逐个读它们自己的产物，取并集决定哪两种格式真的存在。
  // 单节点走 `/api/nodes/{id}/client-config`；多节点/全部节点只是把这些产物
  // 的「有没有 native / mihomo」并起来（内容仍由后端聚合接口从 sub_content 读取）。
  useEffect(() => {
    const seq = fmtReq.current + 1
    fmtReq.current = seq
    setResult(null)
    setError('')
    if (!open || !selectedIds.length) {
      setFormatsLoading(false)
      setAvail({ hasNative: false, hasMihomo: false,
        nativeLabel: '本内核格式', reason: '' })
      return
    }
    setFormatsLoading(true)
    Promise.all(selectedIds.map((id) =>
      api.get<NodeClientConfig>(`/api/nodes/${encodeURIComponent(id)}/client-config`)
        .then((cfg) => cfg)
        .catch((e) => ({
          ok: false, reason: e instanceof Error ? e.message : String(e),
        } as NodeClientConfig))))
      .then((cfgs) => {
        if (seq !== fmtReq.current) return
        let hasNative = false
        let hasMihomo = false
        let nativeLabel = '本内核格式'
        const reasons: string[] = []
        for (const cfg of cfgs) {
          if (cfg.ok) {
            const list = visibleFormats(project, cfg.formats)
            const native = list.find((f) => formatRole(project, f) === 'native')
            if (native) {
              hasNative = true
              nativeLabel = formatDisplayLabel(project, native)
            }
            if (list.some((f) => formatRole(project, f) === 'mihomo')) {
              hasMihomo = true
            }
          } else if (cfg.reason) {
            reasons.push(cfg.reason)
          }
        }
        setAvail({
          hasNative, hasMihomo, nativeLabel,
          reason: hasNative || hasMihomo
            ? '' : (reasons[0] || '所选节点暂时没有可分享的产物'),
        })
      })
      .finally(() => { if (seq === fmtReq.current) setFormatsLoading(false) })
  }, [open, project, selectedIds])

  // 格式可用性变化后，默认勾上存在的两种；不存在的强制取消
  useEffect(() => {
    if (!open) return
    setWantNative(avail.hasNative)
    setWantMihomo(avail.hasMihomo)
  }, [open, avail.hasNative, avail.hasMihomo])

  const nativeLabel = avail.nativeLabel || '本内核格式'

  const chosenFormats = useMemo(() => {
    const out: ('native' | 'mihomo')[] = []
    if (wantNative && avail.hasNative) out.push('native')
    if (wantMihomo && avail.hasMihomo) out.push('mihomo')
    return out
  }, [wantNative, wantMihomo, avail])

  const nodeId = selectedIds.length === 1 ? selectedIds[0] : ''
  const allSelected = nodes.length > 0 && selectedIds.length === nodes.length

  const submit = async () => {
    if (!selectedIds.length || !chosenFormats.length || busy) return
    setBusy(true)
    setError('')
    setResult(null)
    try {
      let res: NodeShareResult
      if (allSelected || selectedIds.length > 1) {
        // 多节点 / 全部节点：一条聚合分享，内容由后端从 sub_content 过滤/聚合，
        // 不是每个节点发一条链接。全选走 all:true，子集走 node_ids。
        res = await api.post<NodeShareResult>('/api/node-shares', {
          project,
          ...(allSelected ? { all: true } : { node_ids: selectedIds }),
          ttl_hours: ttl, max_uses: maxUses, formats: chosenFormats,
        })
      } else {
        res = await api.post<NodeShareResult>(
          `/api/nodes/${encodeURIComponent(nodeId)}/shares`,
          { ttl_hours: ttl, max_uses: maxUses, formats: chosenFormats })
      }
      setResult(res)
      push('ok', `已生成 ${res.shares?.length ?? 0} 条分享链接`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const selected = nodes.filter((n) => selectedIds.includes(n.id))
  const titleSuffix = label
    || (selected.length === 1 ? selected[0].name : undefined)
    || (selected.length > 1 ? (allSelected
      ? `全部 ${nodes.length} 个节点` : `已选 ${selected.length} 个节点`) : '')
  const title = (
    <span className="flex items-center gap-2">
      <Share2 size={14} /> 分享节点
      {titleSuffix
        ? <span className="text-[11.5px] font-normal text-muted">· {titleSuffix}</span>
        : null}
    </span>
  )

  return (
    <Modal open={open} onClose={onClose} title={title} width="lg"
      footer={<>
        <button className="btn-outline btn-sm" onClick={onClose}>关闭</button>
        <button className="btn-primary btn-sm" onClick={() => void submit()}
          disabled={busy || !selectedIds.length || !chosenFormats.length}>
          {busy ? <Spinner /> : <Link2 size={13} />} 生成分享
        </button>
      </>}>
      <div className="space-y-3" data-node-share-dialog>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="节点" hint="勾选要一起分享的节点；全选生成一条聚合链接，不是每个节点一条">
            <div className="space-y-1.5">
              <label className="flex cursor-pointer items-center gap-2 text-[12px]">
                <input type="checkbox" checked={allSelected}
                  data-share-all
                  disabled={nodesLoading || nodes.length === 0}
                  onChange={(e) => setSelectedIds(e.target.checked
                    ? nodes.map((n) => n.id) : [])} />
                <span>
                  全选当前内核（{nodes.length} 个节点）
                  {selectedIds.length > 0 && (
                    <span className="ml-1 text-[10.5px] text-faint">
                      已选 {selectedIds.length} 个
                    </span>
                  )}
                </span>
              </label>
              <div className="max-h-40 space-y-1 overflow-y-auto rounded-md border border-line px-2 py-1.5 scroll-thin"
                data-share-node>
                {nodesLoading && (
                  <div className="flex items-center gap-1.5 text-[11.5px] text-muted">
                    <Spinner /> 正在读节点…
                  </div>
                )}
                {!nodesLoading && nodes.length === 0 && (
                  <div className="text-[11.5px] text-muted">当前内核没有节点</div>
                )}
                {nodes.map((n) => (
                  <label key={n.id} className="flex cursor-pointer items-center gap-2 text-[11.5px]">
                    <input type="checkbox" data-share-node-id={n.id}
                      checked={selectedIds.includes(n.id)}
                      onChange={(e) => setSelectedIds((prev) => e.target.checked
                        ? (prev.includes(n.id) ? prev : [...prev, n.id])
                        : prev.filter((id) => id !== n.id))} />
                    <span className="truncate">
                      {(n.name || n.node_key)} · {n.protocol || '—'} · {n.port ?? '—'}
                    </span>
                  </label>
                ))}
              </div>
            </div>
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
            <div className="mt-2 flex items-center gap-2 text-[11.5px] text-muted"><Spinner /> 正在读所选节点的产物…</div>
          ) : nodesError ? (
            <div className="mt-2 text-[11.5px] leading-relaxed tone-danger tone-panel rounded-md border px-2.5 py-2">
              读节点失败：{nodesError}
            </div>
          ) : avail.reason && !avail.hasNative && !avail.hasMihomo ? (
            <div className="mt-2 text-[11.5px] leading-relaxed tone-warn tone-panel rounded-md border px-2.5 py-2">
              所选节点暂时没有可分享的产物：{avail.reason}
            </div>
          ) : (
            <div className="mt-2 flex flex-wrap items-center gap-4 text-[12px]">
              {avail.hasNative ? (
                <label className="flex cursor-pointer items-center gap-2">
                  <input type="checkbox" checked={wantNative} data-share-format-native
                    onChange={(e) => { setWantNative(e.target.checked); setResult(null) }} />
                  <span>{nativeLabel}</span>
                </label>
              ) : null}
              {avail.hasMihomo ? (
                <label className="flex cursor-pointer items-center gap-2">
                  <input type="checkbox" checked={wantMihomo} data-share-format-mihomo
                    onChange={(e) => { setWantMihomo(e.target.checked); setResult(null) }} />
                  <span>Mihomo YAML</span>
                </label>
              ) : null}
              {!selectedIds.length && (
                <span className="text-[11.5px] text-muted">先选择节点，再决定分享格式。</span>
              )}
              {selectedIds.length > 0 && !avail.hasNative && !avail.hasMihomo && (
                <span className="text-[11.5px] text-muted">
                  所选节点没有「本内核格式」或「Mihomo YAML」的产物。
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
              已生成 ·
              {' '}
              {result.scope === 'all'
                ? `全部 ${result.node_count ?? selectedIds.length} 个节点`
                : result.scope === 'node'
                  ? `已选 ${result.node_count ?? selectedIds.length} 个`
                  : result.node}
              {' '}· {result.ttl_hours >= 24 ? `${Math.round(result.ttl_hours / 24)} 天` : `${result.ttl_hours} 小时`}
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
