/** HY2 一键体检（PCC 2.1 · 用户诉求："…但要有很高的防呆，而且要足够简洁"）。

 *  产品形态（一行 + 一盏灯，点开才看详情）：
 *    [🩺 体检]  ·  3 项正常 · 2 项需要注意 · 1 项异常 · 1 项无法检查
 *    ├ ● 首端口已放行       UDP 59860 没有在本机防火墙上放行 …   [详情] [放行端口]
 *    └ ● ECH 配置           configList 解析成功，public_name=…     [详情]
 *  展开后才是：evidence（格式化）+ why（一句中文）+ 文档章节 + 修复入口。
 *
 *  硬边界（防呆的第二道闸在这里）：
 *    * error 项**默认展开**（异常第一眼看到）；ok 项默认折叠（简洁）；
 *    * unknown 项**不给修复按钮**（后端已强制 kind=none，这里再判一次），只给"先去这里看"；
 *    * 修复按钮一律先弹窗：显示"会执行什么 / 影响预览 / 不会自动执行"，确认后才走既有写端点；
 *    * 全部正常 → 只说一句"未发现问题"，不铺一排绿条（想看细节再点开）。
 */
import { useCallback, useMemo, useState } from 'react'
import {
  AlertTriangle, ChevronDown, ChevronRight, CircleHelp, Loader2, RefreshCw,
  Stethoscope, Wrench, XCircle, CheckCircle2,
} from 'lucide-react'
import { Badge, Modal, Spinner, useToast } from './ui'
import { ApiError } from '../lib/api'
import {
  checkTitle, doctorBadgeText, doctorScopeText, doctorSummaryText, doctorSummaryTone, evidenceRows,
  fixEntryLabel, hasFixEntry, levelMeta, levelTone, openDoctorPanel, refreshDoctor, runDoctorFix,
  setDoctorFocus, setDoctorOpen, sortDoctorChecks, toggleDoctorShowOk, useDoctor,
  type DoctorCheck, type DoctorLevel,
} from '../lib/hy2Doctor'
import clsx from 'clsx'

const DOT: Record<string, string> = {
  ok: 'bg-ok',
  warn: 'bg-warn',
  bad: 'bg-danger',
  neutral: 'bg-faint',
}

/** 详情里的一行：`键：值`（长值自动换行，不撑破布局）。 */
function EvidenceList({ ev }: { ev: Record<string, unknown> }) {
  const rows = evidenceRows(ev)
  if (!rows.length) return <div className="text-[11px] text-faint">内核没有给出原始证据。</div>
  return (
    <div className="grid gap-x-3 gap-y-0.5 rounded-lg border border-line bg-elevated/60 px-2 py-1.5 font-mono text-[10.5px] leading-relaxed">
      {rows.map((r) => (
        <div key={r.key} className="flex gap-2">
          <span className="w-40 shrink-0 truncate text-faint" title={r.key}>{r.key}</span>
          <span className="min-w-0 break-all text-muted">{r.value}</span>
        </div>
      ))}
    </div>
  )
}

/** 单项修复入口 + 二次确认弹窗。 */
function FixBlock({ check, onDone }: { check: DoctorCheck; onDone: () => void }) {
  const { push } = useToast()
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const fix = check.fix
  const canRun = check.level !== 'unknown' && fix?.kind === 'action' && !!fix.dispatch
  const canCopy = check.level !== 'unknown' && fix?.kind === 'command' && !!fix.command

  const doRun = useCallback(async () => {
    if (!canRun) return
    setBusy(true)
    setErr('')
    try {
      await runDoctorFix(fix)
      setOpen(false)
      push('ok', `已执行：${fix.dispatch?.label || fix.label}（体检会自动刷新）`)
      onDone()
    } catch (e) {
      const ae = e instanceof ApiError ? e : null
      setErr(ae?.message || (e instanceof Error ? e.message : String(e)))
    } finally {
      setBusy(false)
    }
  }, [canRun, fix, onDone, push])

  if (check.level === 'unknown') {
    // 防呆硬约束：unknown 不给修复按钮，只给"先去这里看"
    return (
      <div className="rounded-lg border border-line bg-elevated/50 px-2 py-1.5 text-[11px] leading-relaxed text-muted">
        这一项**读不到状态**，所以 PCC 不提供修复按钮（乱修比不修更糟）。
        {fix?.hint ? <div className="mt-0.5">先确认：{fix.hint}</div> : null}
        <div className="mt-0.5">
          先去这里看：<span className="font-mono text-[10.5px] text-info">{fix?.look_at || check.docs}</span>
        </div>
      </div>
    )
  }
  if (!canRun && !canCopy) {
    return (
      <div className="rounded-lg border border-line bg-elevated/50 px-2 py-1.5 text-[11px] leading-relaxed text-muted">
        这一项没有可自动执行的修复：{fix?.hint || '按上面的说明手工处理。'}
        {fix?.look_at ? (
          <div className="mt-0.5">先去这里看：<span className="font-mono text-[10.5px] text-info">{fix.look_at}</span></div>
        ) : null}
      </div>
    )
  }
  return (
    <div className="rounded-lg border border-line bg-elevated/50 px-2 py-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        {canRun ? (
          <button className="btn-primary btn-sm" onClick={() => { setErr(''); setOpen(true) }}>
            <Wrench size={11} /> 修复：{fix.dispatch?.label || fix.label}
          </button>
        ) : null}
        {canCopy ? (
          <button className="btn-outline btn-sm" onClick={() => { setErr(''); setOpen(true) }}>
            <Wrench size={11} /> 查看修复命令
          </button>
        ) : null}
        <span className="text-[10.5px] text-faint">不会自动执行；点开先看影响预览</span>
      </div>
      <div className="mt-1 text-[11px] leading-relaxed text-muted">影响：{fix.impact || '—'}</div>
      {fix.why_no_dispatch ? (
        <div className="mt-1 rounded border border-warn/25 bg-warn-soft px-2 py-1 text-[10.5px] text-warn">
          {fix.why_no_dispatch}
        </div>
      ) : null}

      <Modal open={open} onClose={() => (busy ? undefined : setOpen(false))}
        title={<span className="flex items-center gap-1.5"><Wrench size={13} /> 确认执行修复：{check.title}</span>}
        width="md"
        footer={<>
          <button className="btn-outline btn-sm" disabled={busy} onClick={() => setOpen(false)}>取消</button>
          {canRun ? (
            <button className="btn-primary btn-sm" disabled={busy} onClick={() => void doRun()}>
              {busy ? <Loader2 size={12} className="animate-spin" /> : <Wrench size={12} />}
              {busy ? '执行中…' : `确认${fix.dispatch?.label || '执行'}`}
            </button>
          ) : null}
        </>}>
        <div className="space-y-2 text-[12px] leading-relaxed">
          <div className="rounded-lg border border-line bg-elevated px-2.5 py-2">
            <div className="text-[11px] text-faint">会执行什么（就这一条，不做别的）</div>
            <pre className="mt-1 whitespace-pre-wrap break-all font-mono text-[10.5px] text-ink">
              {canRun && fix.dispatch
                ? `${fix.dispatch.method} ${fix.dispatch.path}\n${JSON.stringify(fix.dispatch.body)}\n# 等价的命令行：${fix.command || '（内核没给命令文本）'}`
                : fix.command || '（没有命令）'}
            </pre>
          </div>
          <div className="rounded-lg border border-line bg-elevated px-2.5 py-2">
            <div className="text-[11px] text-faint">影响预览</div>
            <div className="mt-1">
              {fix.impact || '—'}
              {fix.dispatch?.restarts
                ? <div className="mt-1 text-warn">会重启服务：这个节点上的在线连接会短暂断开。</div> : null}
              {fix.dispatch?.path.includes('/firewall/')
                ? <div className="mt-1 text-muted">只改**本机**防火墙（改前备份规则集；撤销只删 PCC 自己加的规则）。</div>
                : null}
            </div>
          </div>
          <div className="text-[11px] text-muted">
            为什么重要：{check.why || '—'}
          </div>
          {err ? (
            <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] text-danger">
              修复失败（内核原文保留）：{err}
            </div>
          ) : null}
        </div>
      </Modal>
    </div>
  )
}

/** 一行：彩色圆点 + 标题 + 一行说明 + 右侧「详情 / 修复」。 */
function CheckRow({ check, onDone }: { check: DoctorCheck; onDone: () => void }) {
  // error 项默认展开（异常第一眼看到）；其它默认折叠（简洁）
  const [open, setOpen] = useState(check.level === 'error')
  const meta = levelMeta(check.level)
  const entry = hasFixEntry(check)
  const tone = levelTone(check.level)
  return (
    <div className={clsx('rounded-lg border px-2 py-1.5',
      check.level === 'error' ? 'border-danger/30 bg-danger-soft/30'
        : check.level === 'warn' ? 'border-warn/25 bg-warn-soft/20'
          : 'border-line bg-surface')}>
      <div className="flex items-start gap-2">
        <span className={clsx('mt-[6px] h-1.5 w-1.5 shrink-0 rounded-full', DOT[tone])} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[12px] font-medium">{checkTitle(check.id, check.title)}</span>
            <span className={clsx('text-[10.5px]',
              tone === 'bad' ? 'text-danger' : tone === 'warn' ? 'text-warn'
                : tone === 'ok' ? 'text-ok' : 'text-muted')}>
              {meta.label}
            </span>
            <span className="font-mono text-[10px] text-faint">{check.id}</span>
          </div>
          <div className={clsx('text-[11px] leading-relaxed text-muted',
            open ? '' : 'line-clamp-1')} title={check.detail}>{check.detail}</div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {entry ? (
            <button className="btn-ghost btn-sm" onClick={() => setOpen(true)} title="展开看修复入口">
              <Wrench size={11} /> {fixEntryLabel(check).replace('修复：', '')}
            </button>
          ) : null}
          <button className="btn-ghost btn-sm" onClick={() => setOpen((v) => !v)}>
            {open ? <ChevronDown size={11} /> : <ChevronRight size={11} />} 详情
          </button>
        </div>
      </div>
      {open ? (
        <div className="mt-1.5 space-y-1.5 border-t border-line pt-1.5">
          <div className="text-[11px] leading-relaxed text-muted">
            <span className="text-faint">为什么这一项重要：</span>{check.why || '—'}
          </div>
          <EvidenceList ev={check.evidence} />
          <div className="text-[10.5px] text-faint">
            文档：<span className="font-mono text-info">{check.docs}</span>
          </div>
          <FixBlock check={check} onDone={onDone} />
        </div>
      ) : null}
    </div>
  )
}

/** HY2 工作区顶部的体检面板：默认收起成一个按钮 + 一行摘要。 */
export function Hy2Doctor() {
  const { view, loading, error, open, showOk, focus } = useDoctor()
  const { push } = useToast()
  // 体检**必须带当前选中的节点**：没有选中节点时后端会取"首个运行中的节点"（不会落到
  // 模板节点 default 上去误报），这里把 focus 原样透传。
  const reload = useCallback(async (announce = false) => {
    await refreshDoctor(focus || undefined)
    if (announce) push('info', '已重新体检')
  }, [focus, push])

  const summary = view?.summary || { ok: 0, warn: 0, error: 0, unknown: 0, info: 0 }
  const total = view?.total || 0
  const sorted = useMemo(() => sortDoctorChecks(view?.checks || []), [view])
  const tone = doctorSummaryTone(summary, total)
  const scopeText = doctorScopeText(view)

  if (!open) {
    return (
      <div id="hy2-doctor" className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-surface px-3 py-2">
        <Stethoscope size={14} className="text-muted" />
        <button className="btn-outline btn-sm" onClick={openDoctorPanel}
          title="一次检查 14 项：哪里不对、为什么、怎么修（只读，不会自动修）">
          <Stethoscope size={12} /> 体检
        </button>
        {/* 体检范围：让"这次到底查的是哪个节点"一眼可见（点击可展开换节点） */}
        <span className="text-[11px] text-muted" title="体检范围跟着「节点」Tab 里选中的节点走">
          当前体检范围：<b className="text-ink">{focus || (scopeText || '整机（自动取首个运行中的节点）')}</b>
        </span>
        {loading ? <span className="flex items-center gap-1 text-[11.5px] text-muted"><Spinner /> 正在体检…</span>
          : error ? <span className="text-[11.5px] text-danger">体检失败：{error}</span>
            : view ? (
              <span className="flex items-center gap-1.5 text-[11.5px]"
                title={view.all_ok ? `${total} 项全部正常` : '点「体检」看是哪几项'}>
                <span className={clsx('h-1.5 w-1.5 rounded-full', DOT[tone])} />
                <span className={tone === 'bad' ? 'text-danger' : tone === 'warn' ? 'text-warn'
                  : tone === 'ok' ? 'text-ok' : 'text-muted'}>
                  {view.available ? doctorSummaryText(summary, total) : '无法体检'}
                </span>
              </span>
            ) : (
              <span className="text-[11.5px] text-faint">点一下就知道这台机器哪里不对（只读，不会自动修）</span>
            )}
        <span className="ml-auto text-[10.5px] text-faint">体检只读 · 未知≠正常</span>
      </div>
    )
  }

  return (
    <div id="hy2-doctor" className="rounded-xl border border-line bg-surface">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-3 py-2">
        <Stethoscope size={14} className="text-muted" />
        <span className="text-[12.5px] font-semibold">Hysteria2 体检</span>
        {/* 体检范围单独一行、字号够大：这是"结论到底是针对谁的"的前提 */}
        <span className="rounded border border-accent/30 bg-accent-soft px-1.5 py-0.5 text-[11px] text-accent-ink"
          title="范围 = 你在「节点」Tab 选中的节点；没选时后端取首个运行中的节点">
          当前体检范围：<b>{scopeText || '（还没体检）'}</b>
        </span>
        {focus ? (
          <button className="btn-ghost btn-sm" title="改回整机口径（由后端取首个运行中的节点）"
            onClick={() => setDoctorFocus('')}>改回整机</button>
        ) : null}
        {loading ? <span className="flex items-center gap-1 text-[11px] text-muted"><Spinner /> 正在读…</span>
          : view?.available === false
            ? <Badge tone="neutral">无法体检</Badge>
            : view ? (
              <>
                <span className={clsx('flex items-center gap-1.5 text-[11.5px]',
                  tone === 'bad' ? 'text-danger' : tone === 'warn' ? 'text-warn'
                    : tone === 'ok' ? 'text-ok' : 'text-muted')}>
                  <span className={clsx('h-1.5 w-1.5 rounded-full', DOT[tone])} />
                  {doctorSummaryText(summary, total)}
                </span>
                <span className="text-[10.5px] text-faint">
                  内核 {view.version?.core || '—'} · kctl rev {view.version?.kctl || '—'}
                  {view.duration_ms ? ` · ${view.duration_ms}ms` : ''}
                </span>
              </>
            ) : null}
        <button className="btn-ghost btn-sm ml-auto" disabled={loading} onClick={() => void reload(true)}>
          <RefreshCw size={11} /> 重新体检
        </button>
        <button className="btn-ghost btn-sm" onClick={() => setDoctorOpen(false)}>收起</button>
      </div>

      <div className="space-y-2 px-3 py-2">
        {error ? (
          <div className="rounded-lg border border-danger/30 bg-danger-soft px-2.5 py-2 text-[11.5px] text-danger">
            体检请求失败：{error}
          </div>
        ) : null}
        {view?.available === false ? (
          <div className="rounded-lg border border-warn/30 bg-warn-soft px-2.5 py-2 text-[11.5px] leading-relaxed text-warn">
            <div className="font-medium">这台机器上没法做体检（不是"一切正常"）</div>
            <div className="mt-0.5">{view.reason || 'kctl 不可用或版本旧。'}</div>
            <div className="mt-1 text-[10.5px] text-muted">
              PCC 不会自己去读 systemd / ss / /etc/hysteria 顶替内核做检查：那会变成第二套真相。
            </div>
          </div>
        ) : null}
        {view?.available && view.partial && !view.checks.length ? (
          <div className="rounded-lg border border-warn/30 bg-warn-soft px-2.5 py-2 text-[11.5px] text-warn">
            {view.reason || '内核返回的体检数据不完整，这次什么也不能断言。'}
          </div>
        ) : null}

        {view?.scope?.note ? <div className="text-[10.5px] text-faint">{view.scope.note}</div> : null}

        {view?.available && view.can_fix === false ? (
          <div className="rounded-lg border border-warn/25 bg-warn-soft px-2.5 py-1.5 text-[11px] text-warn">
            {view.fix_blocked_reason || '当前角色只能看，不能修'}（体检结果照常显示，命令可复制）
          </div>
        ) : null}

        {view?.available && view.all_ok ? (
          <div className="rounded-lg border border-ok/25 bg-ok-soft px-2.5 py-2 text-[12px] text-ok">
            <div className="flex flex-wrap items-center gap-2">
              <CheckCircle2 size={13} /> 未发现问题（{view.total} 项检查通过）
              <button className="btn-ghost btn-sm ml-auto" onClick={() => toggleDoctorShowOk()}>
                {showOk ? '收起明细' : '查看明细'}
              </button>
            </div>
          </div>
        ) : null}

        {view?.available && !view.all_ok && sorted.length ? (
          <div className="space-y-1.5">
            {sorted.map((c) => <CheckRow key={c.id} check={c} onDone={() => void reload()} />)}
          </div>
        ) : null}

        {view?.available && view.all_ok && showOk && sorted.length ? (
          <div className="space-y-1.5">
            {sorted.map((c) => <CheckRow key={c.id} check={c} onDone={() => void reload()} />)}
          </div>
        ) : null}

        {view?.available ? (
          <details className="text-[10.5px] text-faint">
            <summary className="cursor-pointer">体检说明（只读 · unknown≠正常 · 不会自动修）</summary>
            <ul className="mt-1 list-disc space-y-0.5 pl-4 leading-relaxed">
              {(view.notes || []).map((n, i) => <li key={i}>{n}</li>)}
            </ul>
            {view.kctl ? <div className="mt-1 font-mono">kctl: {view.kctl}</div> : null}
          </details>
        ) : null}
      </div>
    </div>
  )
}

/** 其它 Tab 顶部的体检徽标：与顶部面板同一份 level/摘要。 */
export function Hy2DoctorChip() {
  const { view, loading } = useDoctor()
  if (!view) {
    return (
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-surface px-3 py-1.5 text-[11.5px]">
        <Stethoscope size={12} className="text-muted" />
        <span className="text-faint">还没体检：点一下就知道这台机器哪里不对</span>
        <button className="btn-outline btn-sm ml-auto" disabled={loading} onClick={openDoctorPanel}>
          <Stethoscope size={11} /> {loading ? '体检中…' : '体检'}
        </button>
      </div>
    )
  }
  const summary = view.summary || { ok: 0, warn: 0, error: 0, unknown: 0, info: 0 }
  const total = view.total || 0
  const tone = doctorSummaryTone(summary, total)
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-surface px-3 py-1.5 text-[11.5px]">
      <Stethoscope size={12} className="text-muted" />
      <span className="text-faint">体检（范围：{doctorScopeText(view) || '整机'}）：</span>
      <span className={clsx('flex items-center gap-1.5',
        tone === 'bad' ? 'text-danger' : tone === 'warn' ? 'text-warn' : tone === 'ok' ? 'text-ok' : 'text-muted')}>
        <span className={clsx('h-1.5 w-1.5 rounded-full', DOT[tone])} />
        {view.available ? doctorBadgeText(summary, total) : '无法体检'}
      </span>
      <button className="btn-ghost btn-sm ml-auto" onClick={openDoctorPanel}>去体检</button>
    </div>
  )
}

/** 节点行的小健康灯：直接用体检 `nodes[]` 的 level（不再另算一套口径）。
 *  点击 = 把这个节点设为「当前体检范围」（体检结论必须针对一个明确的节点）。 */
export function DoctorNodeLamp({ name }: { name: string }) {
  const { view, focus } = useDoctor()
  const hit = (view?.nodes || []).find((n) => n.name === name)
  if (!hit) return null
  const tone = levelTone(hit.level)
  const label = levelMeta(hit.level).label
  const isFocus = !!focus && focus === name
  return (
    <button type="button" onClick={() => setDoctorFocus(name)}
      className={clsx('ml-1.5 inline-flex items-center gap-1 align-middle',
        isFocus ? 'rounded bg-accent-soft px-1' : '')}
      title={`体检：${label}${hit.reasons.length ? `（${hit.reasons.join('、')}）` : ''}`
        + (isFocus ? '｜当前体检范围就是这个节点' : '｜点击把它设为当前体检范围')}>
      <span className={clsx('h-1.5 w-1.5 rounded-full', DOT[tone])} />
      <span className={clsx('text-[10px]',
        tone === 'bad' ? 'text-danger' : tone === 'warn' ? 'text-warn' : tone === 'ok' ? 'text-ok' : 'text-muted')}>
        {label}
      </span>
    </button>
  )
}

/** 体检 level 的图例（供帮助/概览用；保持与后端 DOCTOR_LEVELS 同一套词）。 */
export function DoctorLevelsLegend() {
  const { view } = useDoctor()
  const levels = view?.levels || {}
  const order: DoctorLevel[] = ['error', 'warn', 'unknown', 'ok']   // info 只在明细里出现（中性）
  return (
    <div className="flex flex-wrap gap-2 text-[10.5px] text-muted">
      {order.map((l) => {
        const meta = levels[l] || levelMeta(l)
        const tone = levelTone(l, levels)
        return (
          <span key={l} className="inline-flex items-center gap-1">
            <span className={clsx('h-1.5 w-1.5 rounded-full', DOT[tone])} />
            <span className="font-medium">{meta.label}</span>
            <span className="text-faint">{meta.what}</span>
          </span>
        )
      })}
    </div>
  )
}
