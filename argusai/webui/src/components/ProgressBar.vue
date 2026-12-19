<script setup>
import { computed } from 'vue'

const props = defineProps({
  value: { type: Number, default: 0 },
  label: { type: String, default: '' },
  ariaLabel: { type: String, default: '' },
  compact: { type: Boolean, default: false },
  indeterminate: { type: Boolean, default: false },
})

const pct = computed(() => Math.min(100, Math.max(0, Number(props.value) || 0)))
</script>
<template>
  <div
    :class="['progress', { compact, indeterminate }]"
    role="progressbar"
    :aria-valuenow="indeterminate ? undefined : Math.round(pct)"
    aria-valuemin="0"
    aria-valuemax="100"
    :aria-label="ariaLabel || label || undefined"
  >
    <div class="progress-track">
      <div class="progress-fill" :style="{ width: indeterminate ? undefined : pct + '%' }"></div>
    </div>
    <div v-if="label || (!compact && !indeterminate)" class="progress-caption">
      <span>{{ label }}</span>
      <span v-if="!indeterminate">{{ Math.round(pct) }}%</span>
    </div>
  </div>
</template>
