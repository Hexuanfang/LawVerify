const day = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
})
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})

export function formatDay(value: string | Date) {
  const text = value instanceof Date ? day.format(value) : value.slice(0, 10)
  return text.replaceAll('-', '/')
}

export function formatDateTime(value?: string | null) {
  if (!value) return '—'
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return formatDay(value)
  // PostgreSQL 可返回以空格分隔、仅带小时偏移的时间戳。
  const normalized = value.replace(' ', 'T').replace(/([+-]\d{2})$/, '$1:00')
  const date = new Date(normalized)
  return Number.isFinite(date.getTime()) ? `${formatDay(date)} ${clock.format(date)}` : '—'
}
