<script setup lang="ts">
/**
 * 统一课程选择器：支持选择已有课程，也支持直接输入新课程名就地创建（调用 POST /api/courses）。
 * 全站（DDL 看板、资料上传、复习计划等）共用，彻底消除「新账号下拉框为空、不知去哪建课」的断点。
 */
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import { broadcast } from './echoBus'

export interface CourseOption {
  id: number
  name: string
  color?: string
  file_count?: number
  ddl_count?: number
  exam_count?: number
}

const CREATE_SENTINEL = '__create_new_course__'

const props = withDefaults(defineProps<{
  modelValue: number | null
  courses: CourseOption[]
  placeholder?: string
  clearable?: boolean
  showFileCount?: boolean
  size?: 'small' | 'default' | 'large'
  allowCreate?: boolean
}>(), {
  placeholder: '选择或输入新建课程',
  clearable: true,
  showFileCount: false,
  size: 'default',
  allowCreate: true,
})

const emit = defineEmits<{
  (e: 'update:modelValue', v: number | null): void
  (e: 'created', course: CourseOption): void
}>()

const creatingMode = ref(false)
const newName = ref('')
const creating = ref(false)

const labelOf = (c: CourseOption) => {
  if (!props.showFileCount) return c.name
  return c.file_count ? `${c.name}（${c.file_count} 份资料）` : `${c.name}（暂无资料）`
}

const selectVal = computed<number | string | null>({
  get: () => props.modelValue,
  set: async (val) => {
    if (val === null || val === undefined || val === '') {
      emit('update:modelValue', null)
      return
    }
    if (val === CREATE_SENTINEL) {
      creatingMode.value = true
      newName.value = ''
      return
    }
    if (typeof val === 'number') {
      emit('update:modelValue', val)
      return
    }
    // 用户通过 filterable + allow-create 直接敲了一个新名字并回车
    const name = String(val).trim()
    if (!name) return
    const exists = props.courses.find(c => c.name === name)
    if (exists) {
      emit('update:modelValue', exists.id)
      return
    }
    await submitNewCourse(name)
  },
})

async function submitNewCourse(rawName?: string) {
  const name = (rawName ?? newName.value).trim()
  if (!name) {
    ElMessage.warning('请输入课程名称')
    return
  }
  if (name.length > 40) {
    ElMessage.warning('课程名最多 40 个字符')
    return
  }
  const exists = props.courses.find(c => c.name === name)
  if (exists) {
    emit('update:modelValue', exists.id)
    creatingMode.value = false
    newName.value = ''
    return
  }
  creating.value = true
  try {
    const created: CourseOption = await api.createCourse(name)
    emit('created', created)
    emit('update:modelValue', created.id)
    creatingMode.value = false
    newName.value = ''
    ElMessage.success(`已新建课程「${created.name}」`)
    broadcast('courses', 'CourseSelect')
  } catch { /* api 层已提示 */ } finally {
    creating.value = false
  }
}

function cancelCreate() {
  creatingMode.value = false
  newName.value = ''
}
</script>

<template>
  <div class="course-select-wrap">
    <div v-if="creatingMode" class="cs-create-row">
      <el-input
        v-model="newName"
        :size="size"
        maxlength="40"
        placeholder="输入新课程名，回车确认"
        autofocus
        @keyup.enter="submitNewCourse()"
        @keyup.esc="cancelCreate"
      />
      <el-button :size="size" type="primary" :loading="creating" @click="submitNewCourse()">创建</el-button>
      <el-button :size="size" text @click="cancelCreate">取消</el-button>
    </div>
    <el-select
      v-else
      v-model="selectVal"
      :size="size"
      :clearable="clearable"
      filterable
      :allow-create="allowCreate"
      default-first-option
      :placeholder="placeholder"
      no-data-text="暂无课程，直接输入名称按回车即可新建"
      style="width: 100%"
      popper-class="fx-popper"
    >
      <el-option v-for="c in courses" :key="c.id" :label="labelOf(c)" :value="c.id" />
      <el-option
        v-if="allowCreate"
        :value="CREATE_SENTINEL"
        label="+ 新建课程…"
        class="cs-add-opt"
      />
    </el-select>
  </div>
</template>

<style scoped>
.course-select-wrap { width: 100%; }
.cs-create-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
}
.cs-create-row :deep(.el-button + .el-button) { margin-left: 0; }
</style>
