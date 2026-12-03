/// <reference types="vite/client" />

// 静态资源导入（官方内核图标等）
declare module '*.png' {
  const src: string
  export default src
}
declare module '*.svg' {
  const src: string
  export default src
}
declare module '*.webp' {
  const src: string
  export default src
}
