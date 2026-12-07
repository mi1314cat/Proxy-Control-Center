/** 品牌标记：优先用后台传的 logo（数据目录）。没有 logo 时用主色字母块。 */
import React from 'react'
import clsx from 'clsx'
import { withBase } from '../lib/base'
import { useStore } from '../lib/store'
import { DEFAULT_BRAND } from '../lib/theme'

export function BrandMark({ size = 40, className }: { size?: number; className?: string }) {
  const { appearance } = useStore()
  const brand = appearance.brand || DEFAULT_BRAND
  const initial = (brand.trim().match(/[A-Za-z0-9\u4e00-\u9fa5]/)?.[0] ?? 'P').toUpperCase()

  if (appearance.logo_url) {
    return (
      <img
        src={withBase(appearance.logo_url)}
        alt={brand}
        width={size}
        height={size}
        style={{ width: size, height: size }}
        className={clsx('shrink-0 rounded-xl object-contain', className)}
      />
    )
  }
  return (
    <div
      className={clsx('flex shrink-0 items-center justify-center rounded-xl bg-accent font-black text-white',
        className)}
      style={{ width: size, height: size, fontSize: Math.max(11, Math.round(size * 0.44)) }}
      aria-hidden
    >
      {initial}
    </div>
  )
}
