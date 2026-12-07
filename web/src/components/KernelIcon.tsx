import React from 'react'
import clsx from 'clsx'

import xrayLogo from '../assets/kernels/xray.png'
import mihomoLogo from '../assets/kernels/mihomo.png'
import singboxLogo from '../assets/kernels/sing-box.svg'
import hysteria2Logo from '../assets/kernels/hysteria2.svg'

/**
 * 内核官方图标（见 assets/kernels/README.md 的来源与许可说明）。
 * 未收录的服务（如 Share-Service）回退为首字母色块，避免出现"空图标"。
 */
const LOGOS: Record<string, { src: string; bg?: string }> = {
  xray: { src: xrayLogo },
  mihomo: { src: mihomoLogo },
  'sing-box': { src: singboxLogo },
  hysteria2: { src: hysteria2Logo },
}

// 身份色（不是状态语义）：未收录图标的服务用首字母色块，颜色走 --tag-* token
const FALLBACK_COLORS: Record<string, string> = {
  'share-service': 'rgb(var(--tag-red))',
  default: 'rgb(var(--tag-slate))',
}

const SIZES = {
  sm: { box: 'h-5 w-5 rounded', img: 'h-4 w-4' },
  md: { box: 'h-7 w-7 rounded-md', img: 'h-5.5 w-5.5' },
  lg: { box: 'h-10 w-10 rounded-lg', img: 'h-8 w-8' },
} as const

export function KernelIcon({ projectId, name, size = 'md' }: {
  projectId: string
  name?: string
  size?: 'sm' | 'md' | 'lg'
}) {
  const s = SIZES[size] ?? SIZES.md
  const logo = LOGOS[projectId]

  if (logo) {
    return (
      <span className={clsx('inline-flex shrink-0 items-center justify-center bg-elevated/70', s.box)}
        title={name ?? projectId}>
        <img src={logo.src} alt={name ?? projectId} className={clsx('object-contain', s.img)}
          draggable={false} />
      </span>
    )
  }

  const label = (name ?? projectId).replace(/[^A-Za-z]/g, '').slice(0, 2).toUpperCase() || '?'
  return (
    <span className={clsx('inline-flex shrink-0 items-center justify-center font-bold text-white', s.box)}
      style={{ backgroundColor: FALLBACK_COLORS[projectId] ?? FALLBACK_COLORS.default }}
      title={name ?? projectId}>
      <span className={size === 'lg' ? 'text-sm' : size === 'sm' ? 'text-[9px]' : 'text-[10px]'}>
        {label}
      </span>
    </span>
  )
}

export default KernelIcon
