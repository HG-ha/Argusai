<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { navigate } from '../../router.js'
import { t } from '../../i18n.js'
import { formatShortcut, state } from '../../state.js'
import { theme, setPreferred } from '../../theme.js'
import { isImeKeydown } from '../../ime.js'
import { useAssistantTabs } from '../../composables/useAssistantTabs.js'
import { useSandboxBrowser } from '../../composables/useSandboxBrowser.js'
import WorkbenchOverlay from './WorkbenchOverlay.vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  assistantOpen: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'toggle-assistant', 'toggle-dock'])

const query = ref('')
const activeIndex = ref(0)
const inputEl = ref(null)
const listEl = ref(null)

const { sessions, activeTab } = useAssistantTabs()
const sandboxBrowser = useSandboxBrowser()

const navItems = computed(() => [
  { id: 'page-tasks', group: 'pages', label: t('nav.tasks'), hint: '/', run: () => navigate('/') },
  { id: 'page-proxy', group: 'pages', label: t('nav.proxy'), hint: '/proxy', run: () => navigate('/proxy') },
  { id: 'page-browser', group: 'pages', label: t('nav.browser'), hint: '/browser', run: () => navigate('/browser') },
  { id: 'page-reverse', group: 'pages', label: t('nav.reverse'), hint: '/reverse', run: () => navigate('/reverse') },
  { id: 'page-sessions', group: 'pages', label: t('nav.assistantSessions'), hint: '/assistant', run: () => navigate('/assistant') },
  { id: 'page-team', group: 'pages', label: t('nav.team'), hint: '/team', run: () => navigate('/team') },
  { id: 'page-cron', group: 'pages', label: t('nav.cron'), hint: '/cron', run: () => navigate('/cron') },
  { id: 'page-knowledge', group: 'pages', label: t('nav.knowledge'), hint: '/knowledge', run: () => navigate('/knowledge') },
  { id: 'page-skills', group: 'pages', label: t('nav.skills'), hint: '/skills', run: () => navigate('/skills') },
  { id: 'page-todos', group: 'pages', label: t('nav.userTodos'), hint: '/user-todos', run: () => navigate('/user-todos') },
  { id: 'page-mcp', group: 'pages', label: t('nav.mcp'), hint: '/mcp', run: () => navigate('/mcp') },
  { id: 'page-local-agents', group: 'pages', label: t('nav.localAgents'), hint: '/local-agents', run: () => navigate('/local-agents') },
  { id: 'page-channels', group: 'pages', label: t('nav.channels'), hint: '/channels', run: () => navigate('/channels') },
  { id: 'page-settings', group: 'pages', label: t('nav.settings'), hint: '/settings', run: () => navigate('/settings') },
  { id: 'page-about', group: 'pages', label: t('nav.about'), hint: '/about', run: () => navigate('/about') },
])

const actionItems = computed(() => [
  {
    id: 'act-chat',
    group: 'actions',
    label: t('nav.openChatPanel'),
    shortcut: formatShortcut('Mod+Shift+A'),
    run: () => emit('toggle-assistant'),
  },
  {
    id: 'act-dock',
    group: 'actions',
    label: state.assistantDocked ? t('nav.undockAssistant') : t('nav.dockAssistant'),
    run: () => emit('toggle-dock'),
  },
  {
    id: 'act-sandbox',
    group: 'actions',
    label: t('nav.openSandboxExplorer'),
    run: () => sandboxBrowser.openPanel(activeTab.value?.sessionId || ''),
  },
  {
    id: 'act-theme',
    group: 'actions',
    label: `${t('theme.label')} · ${theme.effective === 'dark' ? t('theme.light') : t('theme.dark')}`,
    run: () => setPreferred(theme.effective === 'dark' ? 'light' : 'dark'),
  },
])

const sessionItems = computed(() =>
  (sessions.value || []).slice(0, 8).map(s => ({
    id: `sess-${s.id}`,
    group: 'sessions',
    label: s.name || s.id.slice(0, 12),
    hint: s.note || s.id.slice(0, 8),
    run: () => {
      window.dispatchEvent(new CustomEvent('argusai:open-assistant-session', { detail: { sessionId: s.id } }))
    },
  })),
)

const filteredSections = computed(() => {
  const q = query.value.trim().toLowerCase()
  const match = item =>
    !q
    || String(item.label || '').toLowerCase().includes(q)
    || String(item.hint || '').toLowerCase().includes(q)

  const sections = [
    { key: 'actions', title: t('nav.commandPaletteActions'), items: actionItems.value.filter(match) },
    { key: 'pages', title: t('nav.commandPalettePages'), items: navItems.value.filter(match) },
    { key: 'sessions', title: t('nav.commandPaletteSessions'), items: sessionItems.value.filter(match) },
  ].filter(sec => sec.items.length > 0)

  let flatIdx = 0
  return sections.map(sec => ({
    ...sec,
    items: sec.items.map(item => ({ ...item, flatIndex: flatIdx++ })),
  }))
})

const flatItems = computed(() => filteredSections.value.flatMap(sec => sec.items))

watch(query, () => {
  activeIndex.value = 0
})

watch(
  () => props.open,
  async open => {
    if (!open) return
    query.value = ''
    activeIndex.value = 0
    await nextTick()
    inputEl.value?.focus?.()
  },
)

function scrollActiveIntoView() {
  nextTick(() => {
    const activeEl = listEl.value?.querySelector?.('[data-active="true"]')
    activeEl?.scrollIntoView?.({ block: 'nearest' })
  })
}

function executeItem(item) {
  if (!item) return
  emit('close')
  item.run?.()
}

function onKeydown(e) {
  if (isImeKeydown(e)) return
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    if (query.value) {
      query.value = ''
      return
    }
    emit('close')
    return
  }
  const total = flatItems.value.length
  if (!total) return
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    activeIndex.value = (activeIndex.value + 1) % total
    scrollActiveIntoView()
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    activeIndex.value = (activeIndex.value - 1 + total) % total
    scrollActiveIntoView()
  } else if (e.key === 'Enter') {
    e.preventDefault()
    executeItem(flatItems.value[activeIndex.value])
  }
}
</script>

<template>
  <WorkbenchOverlay :open="open" level="modal" @close="emit('close')">
    <section
      class="cmd-palette"
      role="dialog"
      aria-modal="true"
      :aria-label="t('nav.commandPalette')"
      @pointerdown.stop
      @keydown="onKeydown"
    >
      <div class="cmd-search">
        <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true">
          <circle cx="7" cy="7" r="4.6" fill="none" stroke="currentColor" stroke-width="1.5" />
          <path d="m10.6 10.6 3.4 3.4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        </svg>
        <input
          ref="inputEl"
          v-model="query"
          type="search"
          autocomplete="off"
          spellcheck="false"
          :placeholder="t('nav.commandPalettePlaceholder')"
          :aria-label="t('nav.commandPalettePlaceholder')"
        />
        <kbd class="cmd-esc">ESC</kbd>
      </div>
      <div ref="listEl" class="cmd-body" role="listbox">
        <div v-if="!flatItems.length" class="cmd-empty">
          {{ t('nav.commandPaletteEmpty') }}
        </div>
        <template v-else>
          <div v-for="sec in filteredSections" :key="sec.key" class="cmd-section">
            <div class="cmd-section-title">{{ sec.title }}</div>
            <button
              v-for="item in sec.items"
              :key="item.id"
              type="button"
              class="cmd-item"
              :class="{ active: item.flatIndex === activeIndex }"
              :data-active="item.flatIndex === activeIndex ? 'true' : undefined"
              role="option"
              :aria-selected="item.flatIndex === activeIndex"
              @mouseenter="activeIndex = item.flatIndex"
              @click="executeItem(item)"
            >
              <span class="cmd-item-label">{{ item.label }}</span>
              <kbd v-if="item.shortcut" class="cmd-item-kbd">{{ item.shortcut }}</kbd>
              <span v-else-if="item.hint" class="cmd-item-hint mono">{{ item.hint }}</span>
            </button>
          </div>
        </template>
      </div>
    </section>
  </WorkbenchOverlay>
</template>

<style scoped>
.cmd-palette {
  align-self: flex-start;
  margin-top: min(9vh, 64px);
  width: min(560px, calc(100vw - 32px));
  max-height: min(480px, calc(100dvh - var(--titlebar-h, 0px) - 88px));
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--border-strong);
  border-radius: 14px;
  background: var(--popover-bg);
  color: var(--fg);
  box-shadow: var(--shadow-md);
}
.cmd-search {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
  color: var(--muted);
}
.cmd-search:focus-within {
  border-bottom-color: var(--accent);
  box-shadow: inset 0 -2px 0 var(--accent);
}
.cmd-search input {
  flex: 1 1 auto;
  min-width: 0;
  padding: 0;
  border: 0;
  outline: none;
  box-shadow: none;
  background: transparent;
  color: var(--fg-strong);
  font-size: 13.5px;
}
.cmd-search input:focus,
.cmd-search input:focus-visible {
  border: 0;
  outline: none;
  box-shadow: none;
}
.cmd-esc,
.cmd-item-kbd {
  flex: 0 0 auto;
  padding: 2px 6px;
  border: 1px solid var(--border);
  border-radius: 5px;
  background: var(--panel-2);
  color: var(--muted-2);
  font: 600 10.5px/1.3 var(--mono);
}
.cmd-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 6px;
}
.cmd-empty {
  padding: 28px 16px;
  text-align: center;
  color: var(--muted);
  font-size: 12.5px;
}
.cmd-section + .cmd-section {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--border);
}
.cmd-section-title {
  padding: 4px 10px;
  color: var(--muted-2);
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}
.cmd-item {
  width: 100%;
  min-height: 34px;
  padding: 6px 10px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--fg);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.cmd-item:hover,
.cmd-item.active {
  background: var(--accent-soft);
  color: var(--fg-strong);
  transform: none;
}
.cmd-item-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.cmd-item-hint {
  flex: 0 0 auto;
  color: var(--muted-2);
  font-size: 11px;
}
</style>
