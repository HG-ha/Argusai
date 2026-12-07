<script setup>
import { computed } from 'vue'
import { t } from '../i18n.js'

const props = defineProps({ status: { type: String, default: '' } })
const normalized = computed(() => {
  const raw = String(props.status || '').trim().toLowerCase()
  if (raw === 'failed') return 'error'
  if (raw === 'completed') return 'done'
  return raw || 'pending'
})
</script>
<template>
  <span :class="['badge', normalized]">{{ t('status.' + normalized, null, status || '—') }}</span>
</template>
