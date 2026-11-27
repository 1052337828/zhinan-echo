<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { splitPptxSlides } from '../utils/docxPreview'
import PdfViewer from './PdfViewer.vue'

const props = withDefaults(defineProps<{
  fileId: number
  initialPage?: number
  detail?: { content?: string; outline?: any[] }
}>(), { initialPage: 0 })

const url = ref('')
const text = ref(props.detail?.content || '')
const outline = ref(props.detail?.outline || [])
const mode = ref<'slides' | 'outline'>('slides')
const loading = ref(false)
const failure = ref('')
const slides = computed(() => splitPptxSlides(text.value, outline.value))

async function showSlides() {
  mode.value = 'slides'
  failure.value = ''
  url.value = ''
  loading.value = true
  try {
    const path = `/api/files/${props.fileId}/slide-preview`
    url.value = (await api.tickets([path]))[path] || ''
    if (!url.value) failure.value = '无法打开版式预览'
  } catch {
    failure.value = '无法打开版式预览'
  } finally {
    loading.value = false
  }
}

async function showOutline() {
  mode.value = 'outline'
  if (props.detail?.content !== undefined || text.value) return
  loading.value = true
  try {
    const detail = await api.fileDetail(props.fileId)
    text.value = detail?.content || ''
    outline.value = Array.isArray(detail?.outline) ? detail.outline : []
  } catch {
    failure.value = '无法读取文本大纲'
  } finally {
    loading.value = false
  }
}

onMounted(showSlides)
</script>

<template>
  <div class="slide-viewer">
    <PdfViewer v-if="mode === 'slides' && url" :url="url" :initial-page="initialPage"
               initial-mode="single" height="68vh" show-text-fallback
               @fallback-text="showOutline" />
    <div v-else-if="loading" class="slide-state">正在打开课件预览…</div>
    <div v-else-if="mode === 'slides'" class="slide-state">
      <p>{{ failure }}</p>
      <el-button size="small" @click="showSlides">重新加载</el-button>
      <el-button size="small" @click="showOutline">查看文本大纲</el-button>
    </div>
    <template v-else>
      <div class="slide-actions">
        <span>文本大纲</span>
        <el-button link type="primary" @click="showSlides">返回版式预览</el-button>
      </div>
      <div v-if="slides.length" class="slide-list">
        <article v-for="slide in slides" :key="slide.page">
          <header><span>第 {{ slide.page }} 页</span><strong>{{ slide.title }}</strong></header>
          <div v-if="slide.body">{{ slide.body }}</div>
        </article>
      </div>
      <div v-else class="slide-state">{{ text || failure || '这份课件没有可展示的文本大纲' }}</div>
    </template>
  </div>
</template>

<style scoped>
.slide-viewer { width: 100%; min-width: 0; }
.slide-actions {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
  margin-bottom: 8px; color: var(--ink-2); font-size: 13px;
}
.slide-list { display: grid; gap: 10px; max-height: 62vh; overflow: auto; }
.slide-list article {
  padding: 12px 15px; border-radius: var(--r-sm);
  border: 1px solid var(--line-1); background: var(--white);
}
.slide-list header { display: flex; flex-wrap: wrap; gap: 4px 8px; margin-bottom: 5px; }
.slide-list header span { color: var(--brand); font-size: 12px; }
.slide-list header strong { color: var(--ink-1); font-size: 14px; }
.slide-list article div, .slide-state { color: var(--ink-2); white-space: pre-wrap; overflow-wrap: anywhere; }
.slide-state { padding: 20px 12px; text-align: center; }
</style>
