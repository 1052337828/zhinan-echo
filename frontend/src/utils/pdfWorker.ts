/**
 * PDF.js 按需初始化工具：
 *  1) 懒加载配置 GlobalWorkerOptions.workerSrc，避免把 800KB+ 预览库打进首屏；
 *  2) 显式引用 pdf.worker.min.mjs?url，确保构建产物包含 dist/assets/pdf.worker.min-*.mjs（桌面端打包脚本会校验）；
 *  3) 统一构造包含本地 cMapUrl 与 standardFontDataUrl 的 source 对象，彻底解决无嵌入字体中文 PDF 渲染空白问题。
 */
import { GlobalWorkerOptions } from 'pdfjs-dist/legacy/build/pdf.mjs'
import pdfWorkerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'

let initialized = false

export function ensurePdfWorker(): void {
  if (initialized) return
  GlobalWorkerOptions.workerSrc = pdfWorkerUrl
  initialized = true
}

export interface PdfDocumentSource {
  url: string
  cMapUrl: string
  cMapPacked: boolean
  standardFontDataUrl: string
  useSystemFonts: boolean
}

export function buildPdfSource(url: string): PdfDocumentSource {
  ensurePdfWorker()
  // 去掉 URL 里的 #page=... hash，页码定位交由 PdfViewer 统一控制
  const cleanUrl = String(url || '').split('#')[0]
  return {
    url: cleanUrl,
    cMapUrl: '/pdfjs/cmaps/',
    cMapPacked: true,
    standardFontDataUrl: '/pdfjs/standard_fonts/',
    useSystemFonts: true,
  }
}
