<script setup lang="ts">
defineProps<{ size?: number }>()
</script>

<template>
  <svg
    :width="size ?? 32"
    :height="size ?? 32"
    viewBox="0 0 64 64"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    role="img"
    aria-label="知南·Echo"
    class="echo-logo-svg"
  >
    <rect width="64" height="64" rx="16" fill="currentColor" class="logo-bg" />
    <!-- 展开书卷 -->
    <path
      d="M32 45.5C25.5 43.2 18.5 43.4 13.5 45.2V49.2C18.5 47.4 25.5 47.2 32 49.5C38.5 47.2 45.5 47.4 50.5 49.2V45.2C45.5 43.4 38.5 43.2 32 45.5Z"
      fill="#FFFFFF"
      fill-opacity="0.94"
    />
    <path
      d="M15.5 41.8C20.8 40.2 26.8 40.6 32 43C37.2 40.6 43.2 40.2 48.5 41.8"
      stroke="#FFFFFF"
      stroke-width="2"
      stroke-linecap="round"
      stroke-opacity="0.72"
    />
    <!-- 书卷中生出的二月兰花茎与花瓣 -->
    <path
      d="M32 44.5C32 38.5 34.4 34 32.8 27.5"
      stroke="#FFFFFF"
      stroke-width="2.4"
      stroke-linecap="round"
    />
    <path
      d="M32.4 27.5C24.5 25.8 20.5 18.4 24.4 12.2C29.5 13.2 34.1 18.8 32.4 27.5Z"
      fill="#FFFFFF"
    />
    <path
      d="M33.2 27.8C38.2 20.5 45.6 20.4 47.2 27.6C44.2 31.8 38.2 32.2 33.2 27.8Z"
      fill="#FFFFFF"
      fill-opacity="0.92"
    />
    <path
      d="M31.6 30.2C25.4 28.8 19.6 31.8 20.8 37.2C25.2 38.6 29.8 35.8 31.6 30.2Z"
      fill="#FFFFFF"
      fill-opacity="0.86"
    />
    <!-- 花瓣内极简菱形镂空（呼应二月兰意象） -->
    <path d="M27.3 17.8L29.1 20.6L27.3 23.4L25.5 20.6Z" fill="currentColor" class="logo-cut" />
  </svg>
</template>

<style scoped>
.echo-logo-svg {
  display: block;
  flex-shrink: 0;
  color: var(--brand, #6B469B);
}
</style>
