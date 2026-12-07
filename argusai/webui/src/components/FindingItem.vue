<script setup>
import { computed, ref } from 'vue'
import { t } from '../i18n.js'

const props = defineProps({ finding: { type: Object, required: true } })
const open = ref(false)

const sevClass = computed(() => (props.finding.severity || 'info').toLowerCase())
const cweId = computed(() => String(props.finding.cwe || '').replace(/^CWE-/i, '').trim())
const cweUrl = computed(() => (/^\d+$/.test(cweId.value) ? `https://cwe.mitre.org/data/definitions/${cweId.value}.html` : null))
</script>
<template>
  <div :class="['finding', { open }]">
    <div
      class="head"
      role="button"
      tabindex="0"
      :aria-expanded="open"
      @click="open = !open"
      @keydown.enter.prevent="open = !open"
      @keydown.space.prevent="open = !open"
    >
      <span>
        <span :class="['sev-dot', sevClass]"></span>
        <span class="title">{{ finding.title }}</span>
      </span>
      <code class="small">{{ finding.id }}</code>
    </div>
    <div class="body">
      <div v-if="finding.url" class="url">{{ finding.url }}</div>
      <p v-if="finding.description">{{ finding.description }}</p>
      <a v-if="cweUrl" :href="cweUrl" target="_blank" rel="noopener" style="font-size:12px">
        {{ t('finding.cwe') }}: {{ finding.cwe }}
      </a>
      <div v-if="finding.evidence && Object.keys(finding.evidence).length">
        <details>
          <summary>{{ t('finding.evidence') }}</summary>
          <pre>{{ JSON.stringify(finding.evidence, null, 2) }}</pre>
        </details>
      </div>
      <div v-if="finding.remediation" class="remediation">
        <strong>{{ t('finding.remediation') }}</strong>{{ finding.remediation }}
      </div>
    </div>
  </div>
</template>
