/**
 * Word (.docx) 懒加载排版预览与 PPTX 幻灯片分节工具。
 * mammoth 体积较大，仅在实际打开 .docx 预览时动态加载。
 */
import { sanitizeHtml } from '../components/viewUtils'

export async function renderDocxFromUrl(url: string): Promise<string> {
  const resp = await fetch(url)
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
  const arrayBuffer = await resp.arrayBuffer()
  const mammoth = await import('mammoth')
  const result = await mammoth.convertToHtml({ arrayBuffer })
  return sanitizeHtml(result?.value || '') || '<p>（文档内容为空）</p>'
}

export interface PptxSlideCard {
  page: number
  title: string
  body: string
}

export type PptxOutlineEntry = string | { title?: string; page?: number }

/**
 * 把后端解析出的 PPTX 全文与大纲拆分成按页展示的幻灯片卡片，提升阅读清晰度。
 * 兼容后端返回的 string[] 与 { title, page }[] 两种大纲结构。
 */
export function splitPptxSlides(content: string, outline?: PptxOutlineEntry[]): PptxSlideCard[] {
  const raw = String(content || '').trim()
  if (!raw) return []
  const items = Array.isArray(outline)
    ? outline
        .map((o, i) => {
          if (typeof o === 'string') return { title: o.trim(), page: i + 1 }
          if (o && typeof o.title === 'string') return { title: o.title.trim(), page: Number(o.page) || i + 1 }
          return { title: '', page: i + 1 }
        })
        .filter(o => o.title)
    : []
  if (items.length < 2) {
    return [{ page: 1, title: items[0]?.title || '幻灯片内容', body: raw }]
  }

  // 按每页标题在全文中依次出现的位置切分
  const positions: Array<{ page: number; title: string; start: number }> = []
  let cursor = 0
  for (let i = 0; i < items.length; i++) {
    const title = items[i].title
    const idx = raw.indexOf(title, cursor)
    if (idx < 0) continue
    positions.push({ page: items[i].page, title, start: idx })
    cursor = idx + title.length
  }
  if (positions.length < 2) {
    return [{ page: 1, title: items[0]?.title || '幻灯片内容', body: raw }]
  }

  return positions.map((pos, i) => {
    const end = i + 1 < positions.length ? positions[i + 1].start : raw.length
    const slice = raw.slice(pos.start + pos.title.length, end).trim()
    return { page: pos.page, title: pos.title, body: slice }
  })
}
