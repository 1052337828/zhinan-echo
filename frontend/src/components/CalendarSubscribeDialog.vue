<script setup lang="ts">
/** 「订阅到手机 / 本机日历」弹窗：看板导出菜单和主页快捷入口都会打开它。内容在 CalendarSubscribePanel 里。 */
import { computed, ref, watch } from 'vue'
import CalendarSubscribePanel from './CalendarSubscribePanel.vue'
import { isDesktopApp } from '../utils/desktop'
import '../views/features.css'

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void }>()

const isDesktop = isDesktopApp()
const title = isDesktop ? '订阅到本机日历' : '订阅到手机日历'

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const rendered = ref(false)
const openCount = ref(0)
watch(() => props.modelValue, (v) => {
  if (v) {
    rendered.value = true
    openCount.value++      // 每次打开都重新向服务器要一次链接
  }
}, { immediate: true })
</script>

<template>
  <el-dialog v-model="visible" :title="title" width="min(600px, 94vw)" align-center append-to-body
             class="fx-dialog fx-scope fx-touch">
    <div v-if="rendered" class="fx-dialog-body">
      <CalendarSubscribePanel :key="openCount" />
    </div>
    <template #footer>
      <div class="fx-dialog-footer">
        <div class="fx-grow" />
        <el-button text @click="visible = false">关闭</el-button>
      </div>
    </template>
  </el-dialog>
</template>
