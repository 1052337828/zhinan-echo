<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
import LoginView from './views/LoginView.vue'
import MainView from './views/MainView.vue'
import { AUTH_EXPIRED_EVENT } from './api'

const authed = ref(!!localStorage.getItem('echo_token'))
const onAuthed = () => (authed.value = true)
const onLogout = () => (authed.value = false)
/** 接口层发现登录态失效时会广播这个事件：回到登录页，不整页刷新 */
const onAuthExpired = () => (authed.value = false)

// 在 setup 阶段就挂上，避免首屏子组件的请求先失败、事件比 onMounted 更早到达
window.addEventListener(AUTH_EXPIRED_EVENT, onAuthExpired)
onBeforeUnmount(() => window.removeEventListener(AUTH_EXPIRED_EVENT, onAuthExpired))
</script>

<template>
  <LoginView v-if="!authed" @authed="onAuthed" />
  <MainView v-else @logout="onLogout" />
</template>
