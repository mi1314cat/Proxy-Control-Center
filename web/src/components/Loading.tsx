/**
 * 路由级 loading（Task 3.2）：页面切换时不出现白屏。
 *
 * - `RouteProgress`：顶部 2px 细进度条，随路径变化重放一次（CSS 动画，无定时器）
 * - `PageSkeleton`：内容区骨架屏（拆包后首个 chunk 还没到时的占位）
 * - `BootSkeleton`：整页骨架（首屏/登录后的外壳正在加载）
 */
import React from 'react'
import { useLocation } from 'react-router-dom'

export function RouteProgress() {
  const loc = useLocation()
  return <div key={loc.pathname} className="pcc-route-progress" aria-hidden="true" />
}

function SkelLine({ w = '100%', h = 12 }: { w?: string; h?: number }) {
  return <div className="skel" style={{ width: w, height: h }} />
}

export function PageSkeleton({ cards = 2 }: { cards?: number }) {
  return (
    <div className="animate-in space-y-4" role="status" aria-live="polite"
      aria-busy="true" aria-label="页面加载中">
      <div className="space-y-2">
        <SkelLine w="180px" h={18} />
        <SkelLine w="280px" h={11} />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        {Array.from({ length: cards }).map((_, i) => (
          <div key={i} className="card space-y-3 p-4">
            <SkelLine w="35%" h={13} />
            <SkelLine w="70%" h={10} />
            <SkelLine w="55%" h={10} />
            <SkelLine w="80%" h={10} />
          </div>
        ))}
      </div>
      <div className="card space-y-2.5 p-4">
        <SkelLine w="25%" h={13} />
        {Array.from({ length: 4 }).map((_, i) => (
          <SkelLine key={i} w={`${90 - i * 8}%`} h={10} />
        ))}
      </div>
      <span className="sr-only">正在加载页面…</span>
    </div>
  )
}

export function BootSkeleton() {
  return (
    <div className="flex min-h-screen bg-bg" aria-busy="true" aria-label="正在加载">
      <div className="hidden w-[228px] shrink-0 border-r border-line bg-surface p-3 sm:block">
        <div className="mb-4 flex items-center gap-2.5">
          <div className="skel h-7 w-7" />
          <SkelLine w="90px" h={11} />
        </div>
        {Array.from({ length: 7 }).map((_, i) => (
          <div key={i} className="mb-1.5"><SkelLine h={26} /></div>
        ))}
      </div>
      <div className="min-w-0 flex-1 px-4 py-6 sm:px-6">
        <div className="mx-auto w-full max-w-[1400px]">
          <PageSkeleton />
        </div>
      </div>
    </div>
  )
}
