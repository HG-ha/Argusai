<script setup>
import { computed, onMounted, onUnmounted, provide, ref, watch } from 'vue'
import { api } from '../api.js'
import { t } from '../i18n.js'
import { useProxyWorkbench } from '../composables/useProxyWorkbench.js'
import ProxyActionMenu from './proxy/ProxyActionMenu.vue'
import ProxySettingsView from './proxy/ProxySettingsView.vue'
import ProxyTrafficView from './proxy/ProxyTrafficView.vue'
import ProxyBreakpoints from './proxy/ProxyBreakpoints.vue'

const wb = useProxyWorkbench()
provide('proxyWorkbench', wb)
const { status, busy } = wb

const view = ref('traffic')
const tabTrafficEl = ref(null)
const tabSettingsEl = ref(null)
const settingsMounted = ref(false)
watch(view, (v) => { if (v === 'settings') settingsMounted.value = true }, { immediate: true })
const settingsNeedAttention = computed(() => !wb.caTrusted.value || wb.configDirty.value)

function onTabKeydown(e) {
  const order = ['traffic', 'settings']
  const idx = order.indexOf(view.value)
  let nextIdx = -1
  if (e.key === 'ArrowRight') nextIdx = (idx + 1) % order.length
  else if (e.key === 'ArrowLeft') nextIdx = (idx - 1 + order.length) % order.length
  else if (e.key === 'Home') nextIdx = 0
  else if (e.key === 'End') nextIdx = order.length - 1
  if (nextIdx < 0) return
  e.preventDefault()
  const nextView = order[nextIdx]
  view.value = nextView
  ;(nextView === 'traffic' ? tabTrafficEl.value : tabSettingsEl.value)?.focus?.()
}

const ioItems = computed(() => [
  { key: 'exportHar', label: t('proxy.exportHar'), disabled: !status.flow_count },
  { key: 'importHar', label: t('proxy.importHar') },
  { key: 'importBurp', label: t('proxy.importBurpLog') },
  { divider: true },
  { key: 'openExports', label: t('proxy.openExportsDir') },
  { key: 'openCaptures', label: t('proxy.openCapturesDir') },
])

function onIo(key) {
  if (key === 'exportHar') {
    wb.runFileAction(() => api.exportProxyHar(0, status.flow_cap || 500, ''), (r) => t('proxy.harExported', { n: r.entry_count || 0 }))
  } else if (key === 'importHar') {
    wb.runFileAction(() => api.importProxyHar(''), (r) => t('proxy.harImported', { n: r.entry_count || 0 }))
  } else if (key === 'importBurp') {
    wb.runFileAction(() => api.importProxyBurpLog(''), (r) => t('proxy.burpImported', { n: r.entry_count || 0 }))
  } else if (key === 'openExports') {
    wb.runFileAction(() => api.openProxyExportsDir())
  } else if (key === 'openCaptures') {
    wb.runFileAction(() => api.openProxyCapturesDir())
  }
}

onMounted(() => { wb.init() })
onUnmounted(() => { wb.stopPolling() })
</script>

<template>
  <div class="page proxy-page">
    <header class="proxy-head">
      <div class="proxy-head-title">
        <h1>{{ t('proxy.title') }}</h1>
        <span class="proxy-state" :class="{ on: status.running }">
          <span class="proxy-state-dot" aria-hidden="true"></span>
          {{ status.running ? t('proxy.stateRunning', { endpoint: wb.endpoint.value }) : t('proxy.stateStopped') }}
        </span>
        <span v-if="status.system_proxy_active" class="proxy-head-chip">{{ t('proxy.systemProxyOn') }}</span>
        <button
          v-if="status.ca && !wb.caTrusted.value"
          type="button"
          class="proxy-head-chip warn"
          @click="view = 'settings'"
        >{{ t('proxy.caNeedsTrust') }}</button>
      </div>
      <div class="proxy-head-actions">
        <ProxyActionMenu :label="t('proxy.importExport')" :items="ioItems" :disabled="busy.io" @select="onIo" />
        <button v-if="!status.running" type="button" class="primary" :disabled="busy.start" @click="wb.start()">{{ t('proxy.start') }}</button>
        <button v-else type="button" class="danger" :disabled="busy.stop" @click="wb.stop()">{{ t('proxy.stop') }}</button>
      </div>
    </header>

    <nav class="proxy-tabs" role="tablist" :aria-label="t('proxy.title')" @keydown="onTabKeydown">
      <button
        id="proxy-tab-traffic"
        ref="tabTrafficEl"
        type="button"
        role="tab"
        class="proxy-tab"
        :class="{ on: view === 'traffic' }"
        :aria-selected="view === 'traffic'"
        aria-controls="proxy-panel-traffic"
        :tabindex="view === 'traffic' ? 0 : -1"
        @click="view = 'traffic'"
      >
        {{ t('proxy.tabTraffic') }}
        <span class="proxy-tab-count mono">{{ status.flow_count }}</span>
      </button>
      <button
        id="proxy-tab-settings"
        ref="tabSettingsEl"
        type="button"
        role="tab"
        class="proxy-tab"
        :class="{ on: view === 'settings' }"
        :aria-selected="view === 'settings'"
        aria-controls="proxy-panel-settings"
        :tabindex="view === 'settings' ? 0 : -1"
        @click="view = 'settings'"
      >
        {{ t('proxy.tabSettings') }}
        <span v-if="settingsNeedAttention" class="proxy-tab-alert" :title="t('proxy.settingsNeedAttention')">
          <span class="sr-only">{{ t('proxy.settingsNeedAttention') }}</span>
        </span>
      </button>
    </nav>

    <div
      v-show="view === 'traffic'"
      id="proxy-panel-traffic"
      role="tabpanel"
      aria-labelledby="proxy-tab-traffic"
      class="proxy-tabpanel"
    >
      <ProxyBreakpoints />
      <ProxyTrafficView @open-settings="view = 'settings'" />
    </div>
    <div
      v-if="settingsMounted"
      v-show="view === 'settings'"
      id="proxy-panel-settings"
      role="tabpanel"
      aria-labelledby="proxy-tab-settings"
      class="proxy-tabpanel"
    >
      <ProxySettingsView />
    </div>
  </div>
</template>

<style scoped>
.proxy-page {
  height: 100%;
  min-height: 0;
  overflow: hidden !important;
  padding-bottom: 14px;
}
.proxy-head {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 16px;
}
.proxy-head-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  min-width: 0;
}
.proxy-head-title h1 {
  margin: 0;
  color: var(--fg-strong);
  font-size: 20px;
  font-weight: 650;
}
.proxy-state {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--muted);
  font-family: var(--mono);
  font-size: 12px;
}
.proxy-state-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--muted-2);
}
.proxy-state.on { color: var(--fg); }
.proxy-state.on .proxy-state-dot {
  background: var(--ok);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 20%, transparent);
}
.proxy-head-chip {
  height: 22px;
  padding: 0 8px;
  border: 0;
  border-radius: 6px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11px;
  line-height: 22px;
}
.proxy-head-chip.warn {
  background: color-mix(in srgb, var(--warn) 14%, transparent);
  color: var(--warn);
}
.proxy-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.proxy-tabs {
  flex: 0 0 auto;
  display: flex;
  gap: 4px;
  margin: 14px 0 12px;
  border-bottom: 1px solid var(--border);
}
.proxy-tab {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 34px;
  margin-bottom: -1px;
  padding: 0 12px;
  border: 0;
  border-bottom: 2px solid transparent;
  border-radius: 0;
  background: transparent;
  color: var(--muted);
  font-size: 13px;
}
.proxy-tab:hover:not(:disabled) {
  background: transparent;
  color: var(--fg);
}
.proxy-tab.on {
  border-bottom-color: var(--accent);
  color: var(--fg-strong);
  font-weight: 600;
}
.proxy-tab-count {
  padding: 0 6px;
  border-radius: 999px;
  background: var(--panel-2);
  color: var(--muted);
  font-size: 11px;
  font-weight: 500;
}
.proxy-tabpanel {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.proxy-tab-alert {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--warn);
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
</style>
