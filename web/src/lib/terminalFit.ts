/**
 * 控制台尺寸计算的小工具（从 Terminal.tsx 抽出来，纯函数、无 DOM 依赖）。
 *
 * 为什么单独放一个文件：
 *  - xterm 的 FitAddon 在容器被隐藏 / 尺寸为 0 时 proposeDimensions() 会返回
 *    undefined，直接 fit() 会把控制台缩成 0 行或保留上一次的过大尺寸；
 *  - 这里把「容器是否已经具备可测量尺寸」和「propose 结果是否可用」的
 *    判断集中起来，ResizeObserver 每次回调都先过这里，再决定是否 fit。
 *  - 纯函数可以在 node 里直接断言（不依赖 jsdom / 浏览器）。
 */

export interface ProposedDimensions {
  cols: number
  rows: number
}

export interface FitLike {
  proposeDimensions: () => ProposedDimensions | undefined
  fit: () => void
}

/** 容器至少要这么大才值得 fit：小于这个尺寸时浏览器还没完成布局。 */
export const MIN_CONTAINER_WIDTH = 40
export const MIN_CONTAINER_HEIGHT = 32

/** 容器是否有可测量的尺寸（宽高都必须是有限正数）。 */
export function containerMeasurable(width: number, height: number): boolean {
  return (
    Number.isFinite(width) &&
    Number.isFinite(height) &&
    width >= MIN_CONTAINER_WIDTH &&
    height >= MIN_CONTAINER_HEIGHT
  )
}

/**
 * 在容器尺寸变化时重算 cols/rows 并执行 fit。
 *
 * 返回 null 表示这次没有 fit（容器不可测量 / proposeDimensions 失败 /
 * 结果非法），调用方可以安全地忽略；返回有效尺寸表示 fit 已执行。
 */
export function fitTerminal(
  fit: FitLike,
  width: number,
  height: number,
): ProposedDimensions | null {
  if (!containerMeasurable(width, height)) return null

  let dims: ProposedDimensions | undefined
  try {
    dims = fit.proposeDimensions()
  } catch {
    return null
  }
  if (
    !dims ||
    !Number.isFinite(dims.cols) ||
    !Number.isFinite(dims.rows) ||
    dims.cols < 2 ||
    dims.rows < 1
  ) {
    return null
  }

  try {
    fit.fit()
  } catch {
    return null
  }
  return { cols: dims.cols, rows: dims.rows }
}
