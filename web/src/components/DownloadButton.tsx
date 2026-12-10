/**
 * 下载/导出按钮：`AsyncButton` + `useDownload()` 的组合，全站只此一份。
 *
 *   <DownloadButton url="/api/kernels/logs/xray/download?lines=2000"
 *                   filename="xray-logs.txt" label="下载" />
 *   <DownloadButton text={config} filename="client.yaml" mime="text/yaml" />
 *
 * 行为（用户点名的"下载动画"）：
 *   - 点击 → 按钮内转圈 + 底部 2px 细进度条（有 Content-Length 走真实百分比，
 *     没有就 30% 宽度来回滑，1.2s 一轮）；
 *   - 拿到 blob、`a[download]` 触发后 → 短暂变「✓ 已下载」，1.2s 回落；
 *   - 失败 → 「!」+ 红边 + 抖动 + toast 人话原因（400/403/404/超时…各不相同），
 *     2.5s 回落。
 */
import React from 'react'
import { Download } from 'lucide-react'
import { AsyncButton, type AsyncButtonVariant, type AsyncPhase } from './AsyncButton'
import { useToast } from './ui'
import { useDownload } from '../lib/download'

export interface DownloadButtonProps {
  /** 服务端地址（相对路径）。与 `text` 二选一 */
  url?: string
  /** 已经在内存里的文本内容 */
  text?: string
  filename?: string
  mime?: string
  label?: React.ReactNode
  /** success 态文案；默认「已下载」 */
  successLabel?: React.ReactNode
  icon?: React.ReactNode
  variant?: AsyncButtonVariant
  size?: 'md' | 'sm'
  className?: string
  disabled?: boolean
  title?: string
  iconSize?: number
  /** 下载成功后回调（比如刷新访问记录） */
  onSuccess?: (filename: string) => void
  /** 下载失败后回调（默认只 toast；需要额外处理时传） */
  onError?: (message: string) => void
}

/** 供页面在外部拿不到 hook 时统一构造四态（例如行内导出按钮）。 */
export type DownloadButtonPhase = AsyncPhase

export function DownloadButton({
  url, text, filename, mime, label = '下载', successLabel = '已下载',
  icon, variant = 'outline', size = 'sm', className, disabled, title,
  iconSize = 14, onSuccess, onError,
}: DownloadButtonProps) {
  const { push } = useToast()
  const dl = useDownload()
  const noSource = !url && text === undefined

  return (
    <AsyncButton
      variant={variant}
      size={size}
      className={className}
      icon={icon ?? <Download size={iconSize} />}
      iconSize={iconSize}
      disabled={disabled || noSource}
      title={dl.error || title || (noSource ? '没有可下载的内容' : undefined)}
      state={dl.phase}
      progress={dl.progress}
      successLabel={successLabel}
      errorLabel="重试"
      onAction={async () => {
        const ok = await dl.download({
          url, text, filename, mime,
          onError: (msg) => { push('err', msg); onError?.(msg) },
          onSuccess,
        })
        // 失败原因由 hook 的 error 态 + toast 呈现；这里不再抛，免得双重报错
        return ok
      }}
    >
      {label}
    </AsyncButton>
  )
}

export default DownloadButton
