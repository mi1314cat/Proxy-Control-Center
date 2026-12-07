/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        bg: 'rgb(var(--bg) / <alpha-value>)',
        surface: 'rgb(var(--surface) / <alpha-value>)',
        elevated: 'rgb(var(--elevated) / <alpha-value>)',
        line: 'rgb(var(--line) / <alpha-value>)',
        'line-strong': 'rgb(var(--line-strong) / <alpha-value>)',
        ink: 'rgb(var(--ink) / <alpha-value>)',
        muted: 'rgb(var(--muted) / <alpha-value>)',
        faint: 'rgb(var(--faint) / <alpha-value>)',
        accent: 'rgb(var(--accent) / <alpha-value>)',
        'accent-soft': 'rgb(var(--accent-soft) / <alpha-value>)',
        'accent-ink': 'rgb(var(--accent-ink) / <alpha-value>)',
        ok: 'rgb(var(--ok) / <alpha-value>)',
        'ok-soft': 'rgb(var(--ok-soft) / <alpha-value>)',
        warn: 'rgb(var(--warn) / <alpha-value>)',
        'warn-soft': 'rgb(var(--warn-soft) / <alpha-value>)',
        danger: 'rgb(var(--danger) / <alpha-value>)',
        'danger-soft': 'rgb(var(--danger-soft) / <alpha-value>)',
        info: 'rgb(var(--info) / <alpha-value>)',
        'info-soft': 'rgb(var(--info-soft) / <alpha-value>)',
        // 代码块 / 终端类深色面板（固定深色，不跟随主题）
        'code-bg': 'rgb(var(--code-bg) / <alpha-value>)',
        'code-ink': 'rgb(var(--code-fg) / <alpha-value>)',
        'code-dim': 'rgb(var(--log-dim) / <alpha-value>)',
        'code-meta': 'rgb(var(--log-meta) / <alpha-value>)',
        'code-progress': 'rgb(var(--log-progress) / <alpha-value>)',
        'code-ok': 'rgb(var(--code-ok) / <alpha-value>)',
        'code-err': 'rgb(var(--log-err) / <alpha-value>)',
        // 身份色：头像预设（不是状态语义）
        'tag-violet': 'rgb(var(--tag-violet) / <alpha-value>)',
        'tag-slate': 'rgb(var(--tag-slate) / <alpha-value>)',
      },
      fontFamily: {
        sans: ['Inter', 'ui-sans-serif', 'system-ui', '-apple-system', 'Segoe UI', 'sans-serif'],
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', 'monospace'],
      },
      borderRadius: { xl: '0.75rem', '2xl': '0.875rem' },
      ringOffsetColor: { DEFAULT: 'rgb(var(--bg))' },
    },
  },
  plugins: [],
}
