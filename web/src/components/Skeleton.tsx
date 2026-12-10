/**
 * 页面骨架屏：形状贴真实布局的灰块，替代"加载中…"那行字。
 *
 * 用户口径："清爽一点" + 加载时不要一闪一闪的空白。
 *   - 四个页面各有一份专用骨架：总览 / 内核管理 / 节点表（内核工作区）/ 订阅；
 *   - 块用设计系统既有的 `.skel`（1.3s 微光，只在 background-position 上动）；
 *   - 真实内容回来时用 `.fade-in-150`（150ms 淡入），不做位移、不做缩放；
 *   - `prefers-reduced-motion: reduce` 时 `.skel` 与 `.fade-in-150` 全部静止
 *     （见 index.css 的 reduced-motion 段）。
 */
import React from 'react'
import clsx from 'clsx'

/** 一个灰块。`w` 接受任意 CSS 宽度（"60%" / 120 / "12rem"）。 */
export function Skel({ w = '100%', h = 12, r = 6, className }:
  { w?: string | number; h?: number; r?: number; className?: string }) {
  return (
    <div className={clsx('skel', className)}
      style={{ width: typeof w === 'number' ? `${w}px` : w, height: h, borderRadius: r }} />
  )
}

/** 多行文字占位：最后一行短一点，像真实段落。 */
export function SkelLines({ lines = 3, gap = 8, h = 10, widths }:
  { lines?: number; gap?: number; h?: number; widths?: string[] }) {
  return (
    <div className="w-full" style={{ display: 'grid', gap }}>
      {Array.from({ length: lines }).map((_, i) => (
        <Skel key={i} h={h} w={widths?.[i] ?? (i === lines - 1 ? '62%' : '100%')} />
      ))}
    </div>
  )
}

function SkelPageHead() {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div className="space-y-2">
        <Skel w={168} h={20} r={7} />
        <Skel w={260} h={11} />
      </div>
      <div className="flex items-center gap-2">
        <Skel w={92} h={32} r={8} />
        <Skel w={92} h={32} r={8} />
      </div>
    </div>
  )
}

function SkeletonFrame({ label, children }:
  { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-4 fade-in-150" role="status" aria-live="polite"
      aria-busy="true" aria-label={label}>
      {children}
      <span className="sr-only">{label}</span>
    </div>
  )
}

/** 总览：页头 + 四个状态卡 + 两张信息卡。 */
export function DashboardSkeleton() {
  return (
    <SkeletonFrame label="正在读取本机状态">
      <SkelPageHead />
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <div key={i} className="card space-y-3 p-4">
            <div className="flex items-center justify-between">
              <Skel w={64} h={11} />
              <Skel w={20} h={20} r={6} />
            </div>
            <Skel w={88} h={22} r={6} />
            <Skel h={6} r={999} />
            <Skel w="70%" h={10} />
          </div>
        ))}
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        {Array.from({ length: 2 }).map((_, i) => (
          <div key={i} className="card space-y-3 p-4">
            <div className="flex items-center justify-between">
              <Skel w={112} h={13} />
              <Skel w={56} h={20} r={6} />
            </div>
            <SkelLines lines={5} widths={['92%', '84%', '88%', '70%', '52%']} />
          </div>
        ))}
      </div>
    </SkeletonFrame>
  )
}

/** 内核管理：页头 + 四张同模板内核卡（与真实布局同高）。 */
export function CoresSkeleton() {
  return (
    <SkeletonFrame label="正在读取内核状态">
      <SkelPageHead />
      <Skel h={44} r={8} />
      <div className="grid gap-3 lg:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <div key={i} className="card flex flex-col gap-3 p-4">
            <div className="flex items-start gap-3">
              <Skel w={36} h={36} r={8} />
              <div className="flex-1 space-y-2">
                <Skel w="62%" h={14} />
                <Skel w="78%" h={10} />
              </div>
            </div>
            <div className="grid grid-cols-2 gap-x-2 gap-y-2">
              {Array.from({ length: 6 }).map((__, j) => (
                <div key={j} className="space-y-1.5">
                  <Skel w="52%" h={8} />
                  <Skel w="72%" h={11} />
                </div>
              ))}
            </div>
            <Skel h={34} r={6} />
            <div className="flex items-center justify-between">
              <Skel w="45%" h={9} />
              <Skel w={64} h={9} />
            </div>
          </div>
        ))}
      </div>
    </SkeletonFrame>
  )
}

/** 节点表（内核工作区首屏 / 节点页）：页头 + Tab 条 + 表格骨架。 */
export function NodeTableSkeleton({ rows = 8 }: { rows?: number }) {
  return (
    <SkeletonFrame label="正在读取节点">
      <SkelPageHead />
      <div className="flex items-center gap-2">
        {Array.from({ length: 5 }).map((_, i) => (
          <Skel key={i} w={68} h={30} r={6} />
        ))}
      </div>
      <div className="card overflow-hidden">
        <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-2.5">
          <Skel w={220} h={32} r={8} />
          <div className="flex items-center gap-2">
            <Skel w={92} h={32} r={8} />
            <Skel w={92} h={32} r={8} />
          </div>
        </div>
        <div className="flex items-center gap-3 border-b border-line bg-surface px-3 py-2">
          {[18, 26, 12, 12, 22, 10, 12, 14].map((w, i) => (
            <Skel key={i} w={`${w}%`} h={9} />
          ))}
        </div>
        {Array.from({ length: rows }).map((_, i) => (
          <div key={i} className="flex items-center gap-3 border-b border-line/60 px-3 py-2.5 last:border-b-0">
            <Skel w={14} h={14} r={4} />
            <Skel w="22%" h={11} />
            <Skel w="10%" h={11} />
            <Skel w="12%" h={11} />
            <Skel w="16%" h={11} />
            <Skel w="7%" h={11} />
            <Skel w="8%" h={11} />
            <Skel w="10%" h={11} />
          </div>
        ))}
      </div>
    </SkeletonFrame>
  )
}

/** 订阅页：页头 + 通道状态格 + 订阅表。 */
export function SubscriptionSkeleton() {
  return (
    <SkeletonFrame label="正在读取订阅">
      <SkelPageHead />
      <Skel h={36} r={8} />
      <div className="card">
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <Skel w={132} h={13} />
          <Skel w={56} h={20} r={6} />
        </div>
        <div className="grid gap-2 p-4 sm:grid-cols-2 lg:grid-cols-5">
          {Array.from({ length: 5 }).map((_, i) => (
            <div key={i} className="space-y-2 rounded-lg border border-line p-3">
              <div className="flex items-center justify-between">
                <Skel w="58%" h={11} />
                <Skel w={14} h={14} r={999} />
              </div>
              <Skel h={9} />
            </div>
          ))}
        </div>
      </div>
      <div className="card">
        <div className="flex items-center justify-between border-b border-line px-4 py-3">
          <Skel w={80} h={13} />
          <Skel w={132} h={11} />
        </div>
        <div className="flex items-center gap-3 border-b border-line bg-surface px-3 py-2">
          {[16, 18, 10, 12, 12, 18, 12].map((w, i) => (
            <Skel key={i} w={`${w}%`} h={9} />
          ))}
        </div>
        {Array.from({ length: 4 }).map((_, i) => (
          <div key={i} className="flex items-center gap-3 border-b border-line/60 px-3 py-2.5 last:border-b-0">
            <Skel w="18%" h={11} />
            <Skel w="16%" h={11} />
            <Skel w="10%" h={11} />
            <Skel w="12%" h={11} />
            <Skel w="14%" h={11} />
            <Skel w="16%" h={11} />
            <div className="ml-auto flex gap-1.5">
              <Skel w={24} h={24} r={6} />
              <Skel w={24} h={24} r={6} />
            </div>
          </div>
        ))}
      </div>
    </SkeletonFrame>
  )
}
