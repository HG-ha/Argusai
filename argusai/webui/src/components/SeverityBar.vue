<script setup>
import { t } from '../i18n.js'
const props = defineProps({ severity: { type: Object, default: () => ({}) } })
function pillLabel(sev) {
  return t('tasks.severityCount', { label: t(`severity.${sev}`), n: props.severity[sev] })
}
</script>
<template>
  <div class="sev-bar">
    <span v-for="sev in ['critical','high','medium','low','info']" :key="sev"
          v-show="severity[sev] > 0"
          :class="['sev-pill', sev]"
          :title="pillLabel(sev)"
          :aria-label="pillLabel(sev)">
      {{ severity[sev] }}
    </span>
  </div>
</template>
