/**
 * 功能视图共用的小工具：本地时间格式化、文件大小、剪贴板。
 * 所有日期都按浏览器本地时区处理 —— 后端存的就是不带时区的本地时间。
 */

const pad2 = (n: number) => String(n).padStart(2, '0')

export const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

/** 解析后端给的时间；"YYYY-MM-DD" 这种纯日期按本地零点算（直接 new Date 会被当成 UTC） */
export function parseDate(v: any): Date | null {
  if (v instanceof Date) return isNaN(v.getTime()) ? null : v
  if (typeof v !== 'string' || !v.trim()) return null
  const s = v.trim()
  const d = /^\d{4}-\d{1,2}-\d{1,2}$/.test(s) ? new Date(`${s}T00:00:00`) : new Date(s)
  return isNaN(d.getTime()) ? null : d
}

/** 本地日期 YYYY-MM-DD。不能用 toISOString：那是 UTC，晚上八点以后会变成第二天 */
export function localYMD(d: Date = new Date()): string {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
}

export function startOfDay(d: Date): Date {
  const x = new Date(d)
  x.setHours(0, 0, 0, 0)
  return x
}

/** a - b 相差几个自然日（按本地日历） */
export function dayDiff(a: Date, b: Date): number {
  return Math.round((startOfDay(a).getTime() - startOfDay(b).getTime()) / 86400000)
}

/** YYYY-MM-DD HH:mm */
export function fmtDT(v: any): string {
  const d = parseDate(v)
  return d ? `${localYMD(d)} ${pad2(d.getHours())}:${pad2(d.getMinutes())}` : ''
}

/** HH:mm */
export function fmtHM(v: any): string {
  const d = parseDate(v)
  return d ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}` : ''
}

/** M月D日（周X） */
export function fmtMD(v: any, withWeekday = false): string {
  const d = parseDate(v)
  if (!d) return ''
  return `${d.getMonth() + 1}月${d.getDate()}日${withWeekday ? `（${WEEKDAYS[d.getDay()]}）` : ''}`
}

export function weekdayOf(v: any): string {
  const d = parseDate(v)
  return d ? WEEKDAYS[d.getDay()] : ''
}

/** 把 "2026-12-01T22:00" / "2026-12-01 22:00:00" 这类写法统一成 "2026-12-01 22:00:00"（日期选择器的 value-format） */
export function toPickerValue(v: any): string {
  if (typeof v !== 'string') return ''
  const m = v.trim().match(/^(\d{4})-(\d{1,2})-(\d{1,2})[T ](\d{1,2}):(\d{2})(?::(\d{2}))?/)
  if (!m) return ''
  return `${m[1]}-${pad2(+m[2])}-${pad2(+m[3])} ${pad2(+m[4])}:${m[5]}:${m[6] || '00'}`
}

/** 优先级中文 */
export function prioLabel(p: string): string {
  return { high: '高', medium: '中', low: '低' }[p] || '中'
}

/** 文件大小：接口给 size_kb 就用它，否则由字节数换算 */
export function fmtSize(f: any): string {
  let kb = typeof f?.size_kb === 'number' ? f.size_kb : null
  if (kb === null && typeof f?.size === 'number') kb = f.size / 1024
  if (kb === null) return ''
  return kb >= 1024 ? `${(kb / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(kb))} KB`
}

/** 复制文字到剪贴板。非 HTTPS 环境下 navigator.clipboard 不可用，退回到 execCommand */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch { /* 继续尝试下面的办法 */ }
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  } catch {
    return false
  }
}

/** api 层抛出的错误里带着 HTTP 状态码（ApiError）；不认识的状态返回 null */
export function statusOf(err: any): number | null {
  return err && typeof err.status === 'number' ? err.status : null
}

// ---------- 复习计划每日任务分类 ----------

export type ReviewTopic = { chapter?: string; section?: string; point?: string; review?: boolean }

export type ReviewDaySummary = {
  learn: number
  review: number
  filler: number
  /** 纯预热 / 机动 / 考前回顾日时的展示名，否则为空字符串 */
  fillerLabel: string
  /** 合并后的一句话摘要，例如「3 个知识点 · 2 次回顾」「预热」「机动」 */
  label: string
  /** 这一天是不是只有预热/机动/考前回顾这类轻度安排 */
  fillerOnly: boolean
}

const REVIEW_FILLER_CHAPTERS = new Set(['预热', '缓冲', '考前回顾'])

/**
 * 把一天的复习任务分成三类：新学知识点、回顾、预热/机动（含考前回顾）。
 * 避免预热日/机动日被误显示为「1 个知识点」。
 */
export function summarizeReviewDay(topics: ReviewTopic[] | null | undefined): ReviewDaySummary {
  const list = Array.isArray(topics) ? topics : []
  let learn = 0
  let review = 0
  let filler = 0
  const fillerKinds = new Set<string>()

  for (const item of list) {
    if (!item || typeof item !== 'object') continue
    if (item.review) {
      review += 1
      continue
    }
    const ch = String(item.chapter || '').trim()
    if (REVIEW_FILLER_CHAPTERS.has(ch)) {
      filler += 1
      fillerKinds.add(ch)
      continue
    }
    if (String(item.point || item.section || '').trim()) {
      learn += 1
    }
  }

  let fillerLabel = ''
  if (filler > 0 && learn === 0 && review === 0) {
    if (fillerKinds.size === 1) {
      const only = Array.from(fillerKinds)[0]
      fillerLabel = only === '缓冲' ? '机动' : only
    } else {
      fillerLabel = '预热/机动'
    }
  }

  const parts: string[] = []
  if (learn > 0) parts.push(`${learn} 个知识点`)
  if (review > 0) parts.push(`${review} 次回顾`)
  if (!parts.length && fillerLabel) parts.push(fillerLabel)

  return {
    learn,
    review,
    filler,
    fillerLabel,
    label: parts.join(' · '),
    fillerOnly: filler > 0 && learn === 0 && review === 0,
  }
}

// ---------- Word 预览用的 HTML 净化 ----------
// mammoth 把 .docx 转成的 HTML 只能按「不可信内容」对待：
//   - 标签：只保留下面白名单里的；不认识的去掉标签、留下文字；script / style / iframe 这类连内容一起丢
//   - 属性：全部丢弃，只重建三样 —— 链接地址（只放行 http/https）、表格合并格数、内嵌图片（只放行 data:image）
//     所以 on* 事件属性、style、javascript: 链接都不可能进到最终的 HTML 里
const KEEP_TAGS = new Set([
  'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption',
  'strong', 'b', 'em', 'i', 'u', 's', 'del', 'ins', 'sub', 'sup', 'mark', 'code', 'pre', 'kbd',
  'a', 'br', 'hr', 'span', 'div', 'blockquote', 'img', 'dl', 'dt', 'dd', 'figure', 'figcaption',
])
const DROP_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'form', 'input', 'button', 'select', 'textarea', 'option',
  'link', 'meta', 'base', 'title', 'head', 'svg', 'math', 'template', 'noscript', 'frame', 'frameset',
  'applet', 'canvas', 'audio', 'video', 'source', 'track', 'map', 'area', 'dialog', 'slot',
])

/** 链接地址：只放行完整的 http(s) 地址（javascript:、data:、协议相对地址一律不要） */
function safeHref(raw: string | null): string {
  if (!raw) return ''
  const v = raw.replace(/[\u0000-\u0020\u007f]+/g, '')     // 去掉控制字符和空白：「java\nscript:」这种拆开写的也要防
  return /^https?:\/\/[^\s<>]+$/i.test(v) ? v : ''
}

export function sanitizeHtml(html: string): string {
  if (!html) return ''
  const src = new DOMParser().parseFromString(`<body>${html}</body>`, 'text/html')
  const out = document.implementation.createHTMLDocument('')
  const walk = (node: Node, parent: Node) => {
    for (const child of Array.from(node.childNodes)) {
      if (child.nodeType === 3) { parent.appendChild(out.createTextNode(child.nodeValue || '')); continue }
      if (child.nodeType !== 1) continue                     // 注释等
      const el = child as Element
      const tag = el.tagName.toLowerCase()
      if (DROP_TAGS.has(tag)) continue
      if (!KEEP_TAGS.has(tag)) { walk(el, parent); continue }
      const clean = out.createElement(tag)
      if (tag === 'a') {
        const href = safeHref(el.getAttribute('href'))
        if (href) {
          clean.setAttribute('href', href)
          clean.setAttribute('target', '_blank')
          clean.setAttribute('rel', 'noopener noreferrer')
        }
      } else if (tag === 'img') {
        const srcAttr = (el.getAttribute('src') || '').replace(/\s+/g, '')
        if (!/^data:image\/[a-z0-9.+-]+;base64,[a-z0-9+/=]+$/i.test(srcAttr)) continue
        clean.setAttribute('src', srcAttr)
        clean.setAttribute('alt', el.getAttribute('alt') || '')
        clean.setAttribute('loading', 'lazy')
      } else if (tag === 'td' || tag === 'th') {
        for (const attr of ['colspan', 'rowspan']) {
          const n = parseInt(el.getAttribute(attr) || '', 10)
          if (n >= 1 && n <= 50) clean.setAttribute(attr, String(n))
        }
      }
      walk(el, clean)
      parent.appendChild(clean)
    }
  }
  walk(src.body, out.body)
  return out.body.innerHTML
}
