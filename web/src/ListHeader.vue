<script setup lang="ts">
import { ElButton } from 'element-plus'
import { RefreshCw } from '@lucide/vue'
import { stamp } from './api'

defineProps<{ title: string; count?: number; refreshed?: Date; loading: boolean; compact?: boolean }>()
defineEmits<{ refresh: [] }>()
</script>

<template>
  <div class="page-heading" :class="{ compact }">
    <h1>{{ title }}<span v-if="count !== undefined" class="count">{{ count }}</span></h1>
    <div class="actions">
      <time v-if="refreshed" :datetime="refreshed.toISOString()" :title="stamp(refreshed) + ' · 每 10 秒自动刷新'">
        上次刷新 {{ stamp(refreshed).slice(-8) }}
      </time>
      <ElButton :loading="loading" class="refresh" aria-label="刷新" title="刷新" @click="$emit('refresh')">
        <RefreshCw v-if="!loading" />
      </ElButton>
      <slot />
    </div>
  </div>
</template>
