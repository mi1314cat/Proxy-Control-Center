import React, { useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { AlertTriangle, Code2, FileQuestion } from 'lucide-react'
import type { NodeClientConfig as NodeClientConfigData, NodeClientFormat } from '../lib/api'
import { Badge, CopyButton } from './ui'
import { formatDisplayLabel, visibleFormats } from '../lib/shareFormats'

const KIND_LABEL: Record<string, string> = {
  uri: 'URI',
  yaml: 'YAML',
  json: 'JSON',
  text: '文本',
}

function formatLabel(project: string | undefined, format: NodeClientFormat): string {
  return formatDisplayLabel(project, format)
    || KIND_LABEL[format.id] || format.id || '配置'
}

function sizeLabel(bytes: number | undefined): string {
  const n = Number(bytes || 0)
  if (!n) return ''
  if (n < 1024) return `${n} B`
  return `${(n / 1024).toFixed(1)} KB`
}

/** 单个节点的客户端配置：格式切换 + 复制 + 按需展开。
 *
 *  数据形状见 `web/src/lib/api.ts` 的 `NodeClientConfig`。组件**不解析**内容，
 *  也不判断哪种格式"更好"：标签和内容都来自后端对内核产物的转述。
 *  大内容默认折叠（避免一进页面就铺满整屏），需要时再展开或直接复制。
 */
export function NodeClientConfig({ config, className }:
  { config?: NodeClientConfigData | null; className?: string }) {
  const formats = useMemo(() => visibleFormats(config?.project, config?.formats),
    [config])
  const [active, setActive] = useState(0)

  useEffect(() => {
    setActive(0)
  }, [config])

  if (!config) {
    return (
      <div className={clsx('rounded-lg border border-dashed border-line px-3 py-2.5',
        className)}>
        <div className="flex items-center gap-1.5 text-[12px] font-medium text-ink">
          <FileQuestion size={14} /> 还没有客户端配置
        </div>
        <div className="mt-1 text-[11.5px] leading-relaxed text-muted">
          入口或节点已经建好，但这次响应没有带上这个节点的配置。
          刷新页面或从节点表重新点「查看客户端配置」；这里不会拿别的节点顶替。
        </div>
      </div>
    )
  }

  if (!config.ok) {
    return (
      <div className={clsx('tone-warn tone-panel rounded-lg border px-3 py-2.5',
        className)}>
        <div className="flex items-center gap-1.5 text-[12px] font-medium">
          <AlertTriangle size={14} /> 这次拿不到这个节点的客户端配置
        </div>
        <div className="mt-1 whitespace-pre-wrap break-words text-[11.5px] leading-relaxed">
          {config.reason || '后端没有给出原因'}
        </div>
        <div className="mt-1 text-[11px] text-faint">
          这里不会用别的节点或整份订阅顶替；产物生成后再试一次即可。
        </div>
      </div>
    )
  }

  if (!formats.length) {
    return (
      <div className={clsx('rounded-lg border border-dashed border-line px-3 py-2.5',
        className)}>
        <div className="flex items-center gap-1.5 text-[12px] font-medium text-ink">
          <FileQuestion size={14} /> 没有可展示的客户端配置
        </div>
        <div className="mt-1 text-[11.5px] leading-relaxed text-muted">
          这个节点没有「本内核格式」或「Mihomo YAML」的产物。
          这里不会拿别的格式或别的节点顶替；产物生成后再试一次即可。
        </div>
      </div>
    )
  }

  const current = formats[Math.min(Math.max(active, 0), formats.length - 1)] ?? formats[0]
  const size = sizeLabel(current.bytes)

  return (
    <div className={clsx('overflow-hidden rounded-lg border border-line', className)}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-elevated/35 px-2.5 py-2">
        <div className="flex flex-wrap items-center gap-1" role="tablist"
          aria-label="客户端配置格式">
          {formats.map((f, i) => (
            <button key={`${f.id}-${i}`} type="button" role="tab"
              aria-selected={i === active}
              className={clsx('btn-sm rounded-md px-2 py-1 text-[11.5px]',
                i === active ? 'btn-primary' : 'btn-ghost text-muted')}
              onClick={() => setActive(i)}>
              {formatLabel(config.project, f)}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-1.5">
          {size && <span className="text-[10.5px] text-faint">{size}</span>}
          {current.truncated && <Badge tone="warn">已截断</Badge>}
          <CopyButton text={current.content} label="复制配置" />
        </div>
      </div>

      <div className="space-y-1.5 px-2.5 py-2" role="tabpanel"
        aria-label={formatLabel(config.project, current)}>
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] text-faint">
          <span className="inline-flex items-center gap-1">
            <Code2 size={12} /> {formatLabel(config.project, current)}
          </span>
          {current.source && (
            <span className="max-w-full truncate font-mono" title={current.source}>
              来源：{current.source}
            </span>
          )}
        </div>

        {current.truncated && (
          <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11px] leading-relaxed">
            内容超过 256KB，已截断；这不是完整配置，先别直接导入。请重新生成产物后再取一次。
          </div>
        )}

        {current.content ? (
          // 默认折叠：URI 一行也不占版面，JSON/YAML 更不会一进页面就铺满。
          <details className="rounded-md border border-line bg-elevated/20">
            <summary className="cursor-pointer px-2.5 py-1.5 text-[11px] text-muted">
              展开查看内容
            </summary>
            <pre className="scroll-thin max-h-72 overflow-auto border-t border-line px-2.5 py-2 text-[11px] leading-relaxed text-ink">
              {current.content}
            </pre>
          </details>
        ) : (
          <div className="tone-warn tone-panel rounded-md border px-2.5 py-2 text-[11px]">
            这个格式的内容是空的：内核产物里没有可复制的内容。
          </div>
        )}
      </div>
    </div>
  )
}
