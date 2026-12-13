/** 内核发布版（`vendor/` 里的内核仓库副本）：一致 / 落后 N 个提交 / 读不到源码仓库。
 *
 *  用户原话（担心的事）：「某个内核如果更新了，它可能有些东西不一样了…如果我们这边
 *  没有同步，就很难受」。这一块就把这句话变成可操作的两件事：
 *
 *    1. **如实显示**：拿 `vendor/kctl/sources.json` 记的 commit 与内核仓库当前的 HEAD 比，
 *       一致 / 落后 N 个提交 / **读不到源码仓库**三态各自一句话。
 *       最后那一态是**验收重点**：读不到绝不显示成「一致」（后端 `drift=null` +
 *       `known=false`，前端据此画灰态，不许折算成绿色）。
 *    2. **同步**：点一下把内核仓库的发布文件刷进 `vendor/`。回执逐核列出
 *       旧 commit → 新 commit、字节数、是否变化；内核仓库有未提交改动时后端
 *       整批拒绝，这里把拒绝原因原样显示出来（不翻译成成功）。
 *
 *  三条硬约定：
 *    * 这一块**只管发布版**，不进内核计数、不影响内核的服务状态；
 *    * 后端给什么就显示什么 —— 前端不猜 commit、不猜"应该是最新的"；
 *    * 读不到时把 `why`（找过哪些位置）显示出来，用户才知道该去哪配置。
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, CheckCircle2, GitBranch, RefreshCw, Upload } from 'lucide-react'
import { api, KERNEL_LABEL } from '../lib/api'
import { AsyncButton } from './AsyncButton'
import { Badge, Card, CardHeader, useToast } from './ui'

/** 一行漂移结论（`/api/kernels/vendor-status` 的 `kernels[]` / `trees[]`）。
 *
 *  `drift === null && known === false` = **判不了**（读不到源码仓库）：界面必须按
 *  「未知」画，不许当成「一致」。 */
export interface VendorRow {
  kernel: string
  kind?: string
  repo: string
  repo_readable: boolean
  vendor_commit: string
  vendor_commit_short: string
  repo_commit: string
  repo_commit_short: string
  repo_commit_date?: string
  repo_commit_subject?: string
  known: boolean
  drift: boolean | null
  behind_by: number | null
  ahead_by: number | null
  dirty: boolean
  dirty_files: string[]
  /** 未跟踪文件（不在发布范围）：只提示，不阻塞同步 */
  untracked?: boolean
  untracked_files?: string[]
  why: string
  vendor_bytes?: number
  vendor_files?: number
}

export interface VendorStatus {
  ok?: boolean
  headline: string
  summary: { total: number; consistent: number; drift: number; unreadable: number }
  kernels: VendorRow[]
  trees: VendorRow[]
  vendor_dir: string
  kernel_projects: { path: string; source: string; probed: string[] }
  argo_projects: { path: string; source: string; probed: string[] }
  generated_at: string
}

/** 同步回执里的一行（每核一条；`artifacts` / `trees` 同形）。 */
export interface VendorSyncRow {
  kernel: string
  name?: string
  old_commit: string
  old_commit_short: string
  new_commit: string
  new_commit_short: string
  commit_changed: boolean
  bytes: number
  old_bytes: number
  changed: boolean
  status: string
  files?: number
  why?: string
}

export interface VendorSyncResult {
  ok: boolean
  refused: boolean
  dry_run: boolean
  refusals: { kernel: string; reason: string; files?: string[] }[]
  warnings: { kernel: string; reason: string; files?: string[] }[]
  kernels: VendorSyncRow[]
  artifacts: VendorSyncRow[]
  trees: VendorSyncRow[]
  changed: { kernels: string[]; artifacts: string[]; trees: string[]; count: number }
  sources: { path: string; written: boolean; unchanged: boolean }
  summary: string
}

const PROJECT_LABEL: Record<string, string> = {
  ...KERNEL_LABEL,
  argo: 'Argo（隧道）',
}

function labelOf(pid: string): string {
  return PROJECT_LABEL[pid] ?? pid
}

/** 一行结论 → 徽标。三态：一致 / 落后 N 个提交（或"与仓库不同"）/ 读不到。 */
export function driftBadge(row: VendorRow): { tone: 'ok' | 'warn' | 'neutral'
  label: string } {
  if (!row.known || row.drift === null) {
    return { tone: 'neutral', label: '读不到源码仓库' }
  }
  if (!row.drift) return { tone: 'ok', label: '一致' }
  if (row.behind_by && row.behind_by > 0) {
    return { tone: 'warn', label: `落后 ${row.behind_by} 个提交` }
  }
  if (row.ahead_by && row.ahead_by > 0) {
    return { tone: 'warn', label: '发布版比仓库新' }
  }
  return { tone: 'warn', label: '与内核仓库不同' }
}

export function VendorSyncBlock() {
  const { push } = useToast()
  const [doc, setDoc] = useState<VendorStatus | null>(null)
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)
  const [receipt, setReceipt] = useState<VendorSyncResult | null>(null)

  const load = useCallback(async () => {
    try {
      const r = await api.get<VendorStatus>('/api/kernels/vendor-status')
      setDoc(r)
      setErr('')
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const rows = useMemo(() => [...(doc?.kernels ?? []), ...(doc?.trees ?? [])], [doc])
  const summary = doc?.summary
  const drifted = (summary?.drift ?? 0) > 0
  const hasUnreadable = (summary?.unreadable ?? 0) > 0

  /** 同步：**不自动跑**，只在用户点按钮时发生（一个动作，全量对齐四内核 + argo）。 */
  const doSync = async () => {
    const r = await api.post<VendorSyncResult>('/api/kernels/vendor-sync', {})
    setReceipt(r)
    if (r.refused) push('err', r.summary || '同步被拒绝')
    else if (r.changed?.count) push('ok', r.summary || '已同步')
    else push('ok', r.summary || '已是最新')
    await load()
  }

  return (
    <Card>
      <CardHeader
        dense
        icon={<GitBranch size={13} />}
        title="内核发布版"
        subtitle={loading ? '正在读取发布版与内核仓库的 commit…'
          : (doc?.headline || '还没有读到发布版信息')}
        right={
          <span className="flex items-center gap-2">
            <AsyncButton variant="outline" size="sm" icon={<RefreshCw size={14} />}
              title="重新比一次发布版与内核仓库的 commit（只读，不改任何文件）"
              onAction={async () => { await load() }}>
              重新检查
            </AsyncButton>
            <AsyncButton variant="primary" size="sm" icon={<Upload size={14} />}
              title={drifted
                ? '把内核仓库的发布文件刷新进 PCC 的发布版副本（四内核 + Argo 一次对齐）'
                : '发布版已经一致时点它只会得到「已是最新」'}
              onAction={doSync}
              onError={(e) => push('err', e instanceof Error ? e.message : String(e))}>
              同步
            </AsyncButton>
          </span>
        }
      />

      <div className="px-4 py-3">
        <div className="text-[11.5px] leading-relaxed text-muted">
          发布版 = 内核仓库在 PCC 里的固定副本（<span className="font-mono text-[11px]">vendor</span>）。
          这里只说一件事：<b className="text-ink">副本和内核仓库现在差多少</b>。
          读不到内核源码仓库时会直说「读不到」，不会显示成一致。
        </div>

        {err && (
          <div className="mt-2 rounded-md border border-danger/30 bg-danger-soft px-2 py-1.5 text-[11px] text-danger">
            {err}
          </div>
        )}

        {!loading && !err && rows.length === 0 && (
          <div className="mt-2 text-[11.5px] text-muted">没有读到发布版记录（sources.json 缺失或为空）。</div>
        )}

        {rows.length > 0 && (
          <div className="mt-2 space-y-1.5">
            {rows.map((row) => {
              const badge = driftBadge(row)
              return (
                <div key={`${row.kind || 'kernel'}-${row.kernel}`}
                  className="rounded-md border border-line bg-elevated px-2 py-1.5">
                  <div className="flex flex-wrap items-center gap-1.5 text-[11.5px]">
                    <span className="font-medium text-ink">{labelOf(row.kernel)}</span>
                    <Badge tone={badge.tone} dot>{badge.label}</Badge>
                    {row.dirty && (
                      <Badge tone="warn" title="内核仓库工作树有未提交改动：同步会被如实拒绝">
                        仓库有未提交改动
                      </Badge>
                    )}
                    <span className="ml-auto font-mono text-[10.5px] text-faint">
                      发布版 {row.vendor_commit_short || '（无记录）'}
                      {' → '}
                      仓库 {row.repo_commit_short || '—'}
                    </span>
                  </div>
                  {(row.why || row.repo_commit_subject) && (
                    <div className="mt-0.5 text-[10.5px] leading-relaxed text-muted">
                      {row.why}
                      {row.repo_commit_subject && row.repo_readable
                        ? ` · 仓库 HEAD：${row.repo_commit_subject}` : ''}
                    </div>
                  )}
                  {row.dirty_files && row.dirty_files.length > 0 && (
                    <div className="mt-0.5 font-mono text-[10px] text-warn">
                      {row.dirty_files.slice(0, 3).join(' / ')}
                      {row.dirty_files.length > 3 ? ` …共 ${row.dirty_files.length} 处` : ''}
                    </div>
                  )}
                  {row.untracked && (row.untracked_files?.length ?? 0) > 0 && (
                    <div className="mt-0.5 text-[10px] text-faint">
                      另有 {row.untracked_files?.length} 个未跟踪文件（不在发布范围，不挡同步）
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}

        {/* 汇总一行：落后的时候把重点说在明面上 */}
        {summary && (
          <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px]">
            <Badge tone={drifted ? 'warn' : hasUnreadable ? 'neutral' : 'ok'} dot>
              {drifted
                ? `${summary.drift} 个落后`
                : hasUnreadable
                  ? `${summary.unreadable} 个读不到源码仓库`
                  : `全部一致（${summary.consistent}/${summary.total}）`}
            </Badge>
            {hasUnreadable && (
              <span className="text-muted">
                读不到的分支不算一致：{doc?.kernel_projects?.path
                  ? `内核仓库在 ${doc.kernel_projects.path}`
                  : '内核源码仓库没找到'}
                ；找不到时可设置 <span className="font-mono text-[10.5px]">PCC_KERNEL_PROJECTS</span> 指向它。
              </span>
            )}
            {doc?.generated_at && (
              <span className="ml-auto font-mono text-[10.5px] text-faint"
                title="本次比对的时间（UTC）">比对时间 {doc.generated_at}</span>
            )}
          </div>
        )}

        {/* 同步回执：逐核 旧 → 新 / 字节数 / 是否变化（拒绝时如实列原因） */}
        {receipt && (
          <div className="mt-2 rounded-md border border-line px-2 py-1.5">
            <div className="flex items-center gap-1.5 text-[11.5px] font-medium">
              {receipt.refused
                ? <AlertTriangle size={12} className="text-warn" />
                : <CheckCircle2 size={12} className="text-ok" />}
              <span className={receipt.refused ? 'text-warn' : 'text-ok'}>
                {receipt.dry_run ? '预演结果' : '同步结果'}
              </span>
              <span className="font-normal text-muted">{receipt.summary}</span>
            </div>
            {receipt.refused && receipt.refusals.length > 0 && (
              <div className="mt-1 space-y-1">
                {receipt.refusals.map((r, i) => (
                  <div key={`${r.kernel}-${i}`} className="text-[10.5px] leading-relaxed text-danger">
                    <b>{labelOf(r.kernel)}</b>：{r.reason}
                    {r.files && r.files.length > 0 && (
                      <span className="block font-mono text-[10px] text-muted">
                        {r.files.join(' / ')}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}
            {!receipt.refused && (
              <div className="mt-1 space-y-0.5 font-mono text-[10.5px] text-muted">
                {[...receipt.kernels, ...receipt.artifacts, ...receipt.trees].map((r) => (
                  <div key={`${r.kernel}-${r.name || 'kctl'}`}>
                    {labelOf(r.kernel)}{r.name ? ` ${r.name}` : ''}
                    {' '}
                    {r.old_commit_short || '（无记录）'} → {r.new_commit_short || '—'}
                    {' · '}{r.bytes}B
                    {' · '}
                    <span className={r.changed ? 'text-warn' : 'text-ok'}>
                      {r.changed ? '有变化' : '未变化'}
                    </span>
                    {r.why ? ` · ${r.why}` : ''}
                  </div>
                ))}
                <div className="text-faint">
                  sources.json：{receipt.sources.written ? '已重写' : '内容未变，未重写'}
                </div>
                {(receipt.warnings?.length ?? 0) > 0 && (
                  <div className="text-faint">
                    {receipt.warnings.map((w) => `${labelOf(w.kernel)} ${w.reason}`).join('；')}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </Card>
  )
}
