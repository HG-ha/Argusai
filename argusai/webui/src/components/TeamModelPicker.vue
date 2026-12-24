<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { t } from '../i18n.js'
import { isImeKeydown } from '../ime.js'
import WorkbenchModal from './workbench/WorkbenchModal.vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  models: { type: Array, default: () => [] },
  current: { type: String, default: '' },
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'select', 'refresh'])

const search = ref('')
const isSearchFocused = ref(false)
const searchInput = ref(null)
const pickerRoot = ref(null)
const collapsed = ref(new Set())
const activeIndex = ref(0)

const groups = computed(() => {
  const rows = []
  const byEndpoint = new Map()
  for (const model of props.models || []) {
    const endpoint = String(model.endpoint || model.name || t('team.modelOtherEndpoint'))
    if (!byEndpoint.has(endpoint)) {
      const group = { key: endpoint, title: endpoint, models: [], current: false }
      byEndpoint.set(endpoint, group)
      rows.push(group)
    }
    const group = byEndpoint.get(endpoint)
    group.models.push(model)
    if (String(model.value || '') === props.current) group.current = true
  }
  return rows
})

const query = computed(() => search.value.trim().toLowerCase())
const visibleGroups = computed(() => groups.value
  .map(group => ({
    ...group,
    models: query.value
      ? group.models.filter(model => (
          `${group.title} ${model.label || ''} ${model.model || ''} ${model.value || ''}`
            .toLowerCase()
            .includes(query.value)
        ))
      : group.models,
  }))
  .filter(group => group.models.length))

const flatOptions = computed(() => {
  const rows = [{ value: '', key: '__default__', label: t('team.modelDefault') }]
  for (const group of visibleGroups.value) {
    if (isCollapsed(group.key)) continue
    for (const model of group.models) {
      const value = String(model.value || '')
      rows.push({ value, key: value, label: model.label || model.model || value })
    }
  }
  return rows
})

const optionIndexMap = computed(() => {
  const map = new Map()
  flatOptions.value.forEach((item, idx) => {
    if (item.value && !map.has(item.value)) map.set(item.value, idx)
  })
  return map
})

function optionIndexFor(value) {
  const idx = optionIndexMap.value.get(String(value || ''))
  return idx === undefined ? -1 : idx
}

function activeOptionId() {
  if (query.value && !visibleGroups.value.length) return undefined
  const opt = flatOptions.value[activeIndex.value]
  return opt ? `team-model-opt-${activeIndex.value}` : undefined
}

async function scrollActiveIntoView() {
  await nextTick()
  const el = pickerRoot.value?.querySelector?.(`[data-opt-index="${activeIndex.value}"]`)
  el?.scrollIntoView?.({ block: 'nearest' })
}

function resetActiveIndex({ preferFirstMatch = false } = {}) {
  const options = flatOptions.value
  if (!options.length) {
    activeIndex.value = -1
    return
  }
  if (preferFirstMatch && query.value) {
    activeIndex.value = options.length > 1 ? 1 : -1
    return
  }
  const currentIdx = options.findIndex(item => item.value === String(props.current || ''))
  activeIndex.value = currentIdx >= 0 ? currentIdx : 0
}

function resetCollapse() {
  const next = new Set()
  if (groups.value.length > 2) {
    for (const group of groups.value) {
      if (!group.current) next.add(group.key)
    }
  }
  collapsed.value = next
}

function isCollapsed(key) {
  return !query.value && collapsed.value.has(key)
}

function toggle(key) {
  const next = new Set(collapsed.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  collapsed.value = next
  if (activeIndex.value >= flatOptions.value.length) {
    activeIndex.value = Math.max(0, flatOptions.value.length - 1)
  }
}

function pick(value) {
  emit('select', value)
  emit('close')
}

async function clearSearch() {
  search.value = ''
  await nextTick()
  searchInput.value?.focus?.()
}

function moveActive(delta) {
  if (query.value && !visibleGroups.value.length) return
  const len = flatOptions.value.length
  if (!len) return
  if (activeIndex.value < 0 || activeIndex.value >= len) {
    activeIndex.value = delta > 0 ? 0 : len - 1
  } else {
    activeIndex.value = (activeIndex.value + delta + len) % len
  }
  scrollActiveIntoView()
}

function onPickerKeydown(event) {
  if (isImeKeydown(event)) return
  if (event.key === 'Escape' && search.value && event.target === searchInput.value) {
    event.preventDefault()
    event.stopPropagation()
    clearSearch()
    return
  }
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    moveActive(1)
    return
  }
  if (event.key === 'ArrowUp') {
    event.preventDefault()
    moveActive(-1)
    return
  }
  if (event.key === 'Enter') {
    const tag = event.target?.tagName
    if (tag === 'BUTTON') return
    if (query.value && !visibleGroups.value.length) {
      event.preventDefault()
      event.stopPropagation()
      return
    }
    const opt = flatOptions.value[activeIndex.value]
    if (!opt || props.loading) return
    event.preventDefault()
    event.stopPropagation()
    pick(opt.value)
  }
}

function onSearchKeydown(event) {
  if (isImeKeydown(event)) return
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    // Handled by capture handler on picker root
    return
  }
  if (event.key !== 'Enter') return
  if (query.value && !visibleGroups.value.length) {
    event.preventDefault()
    return
  }
  const opt = flatOptions.value[activeIndex.value]
  if (opt && !props.loading) {
    event.preventDefault()
    pick(opt.value)
    return
  }
  const first = visibleGroups.value[0]?.models?.[0]
  if (!first || props.loading) return
  event.preventDefault()
  pick(String(first.value || ''))
}

watch(query, () => {
  resetActiveIndex({ preferFirstMatch: true })
})

watch(
  () => props.open,
  async open => {
    if (!open) {
      isSearchFocused.value = false
      return
    }
    search.value = ''
    resetCollapse()
    resetActiveIndex()
    await nextTick()
    if (!props.open) return
    searchInput.value?.focus?.()
    scrollActiveIntoView()
  },
)

watch(
  () => props.models,
  async (nextModels, prevModels) => {
    if (!props.open) return
    if (!nextModels?.length) isSearchFocused.value = false
    const becameLoaded = !(prevModels?.length) && Boolean(nextModels?.length)
    const searchFocused = typeof document !== 'undefined' && document.activeElement === searchInput.value
    if (becameLoaded) {
      resetCollapse()
    }
    if (becameLoaded || searchFocused || activeIndex.value >= flatOptions.value.length || (query.value && !visibleGroups.value.length) || (activeIndex.value < 0 && visibleGroups.value.length > 0)) {
      resetActiveIndex({ preferFirstMatch: Boolean(query.value) })
    }
    if (!becameLoaded && !searchFocused) return
    await nextTick()
    if (!props.open) return
    searchInput.value?.focus?.()
    scrollActiveIntoView()
  },
)
</script>

<template>
  <WorkbenchModal
    :open="open"
    size="md"
    :title="t('assistant.acpModelTitle')"
    :close-label="t('common.close')"
    :close-on-esc="!(search && isSearchFocused)"
    @close="emit('close')"
  >
    <div ref="pickerRoot" class="team-model-picker" @keydown.capture="onPickerKeydown">
      <label v-if="models.length" class="team-model-search">
        <svg viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="7" cy="7" r="4.2"/>
          <path d="m10.2 10.2 3.3 3.3"/>
        </svg>
        <input
          ref="searchInput"
          v-model="search"
          type="search"
          role="combobox"
          aria-expanded="true"
          :aria-activedescendant="activeOptionId()"
          aria-controls="team-model-listbox"
          autocomplete="off"
          spellcheck="false"
          :placeholder="t('assistant.acpModelSearchPlaceholder')"
          @focus="isSearchFocused = true"
          @blur="isSearchFocused = false"
          @keydown="onSearchKeydown"
        />
        <button v-if="search" type="button" class="search-clear" :aria-label="t('assistant.acpModelSearchClear')" @click="clearSearch">×</button>
      </label>

      <p class="model-hint">{{ t('team.memberModelPickerHint') }}</p>

      <div id="team-model-listbox" class="model-listbox" role="listbox" :aria-label="t('assistant.acpModelTitle')">
      <button
        id="team-model-opt-0"
        data-opt-index="0"
        type="button"
        role="option"
        :aria-selected="!current"
        class="default-model"
        :class="{ active: !current, 'is-highlighted': activeIndex === 0 && !(query && !visibleGroups.length) }"
        @mouseenter="!(query && !visibleGroups.length) && (activeIndex = 0)"
        @click="pick('')"
      >
        <strong :title="t('team.modelDefault')">{{ t('team.modelDefault') }}</strong>
        <span v-if="!current" class="current-label">{{ t('assistant.acpModelCurrent') }}</span>
      </button>

      <p v-if="loading && !models.length" class="model-hint">{{ t('common.loading') }}</p>
      <div v-else-if="visibleGroups.length" class="model-groups">
        <section
          v-for="group in visibleGroups"
          :key="group.key"
          class="model-group"
          :class="{ current: group.current, collapsed: isCollapsed(group.key) }"
        >
          <button type="button" class="group-toggle" :aria-expanded="!isCollapsed(group.key)" @click="toggle(group.key)">
            <span class="group-chevron" aria-hidden="true"></span>
            <span class="group-title" :title="group.title">{{ group.title }}</span>
            <span class="group-meta">{{ t('assistant.acpModelCount', { n: group.models.length }) }}</span>
            <span v-if="group.current" class="current-label">{{ t('assistant.acpModelCurrent') }}</span>
          </button>
          <ul v-show="!isCollapsed(group.key)" class="model-list" role="group" :aria-label="group.title">
            <li v-for="model in group.models" :key="model.value" role="none">
              <button
                :id="optionIndexFor(model.value) >= 0 ? `team-model-opt-${optionIndexFor(model.value)}` : undefined"
                :data-opt-index="optionIndexFor(model.value)"
                type="button"
                role="option"
                :aria-selected="String(model.value || '') === current"
                :class="{
                  active: String(model.value || '') === current,
                  'is-highlighted': optionIndexFor(model.value) === activeIndex && activeIndex >= 0,
                }"
                :disabled="loading"
                @mouseenter="optionIndexFor(model.value) >= 0 && (activeIndex = optionIndexFor(model.value))"
                @click="pick(String(model.value || ''))"
              >
                <strong>{{ model.label || model.model || model.value }}</strong>
                <span v-if="String(model.value || '') === current" class="current-label">
                  {{ t('assistant.acpModelCurrent') }}
                </span>
              </button>
            </li>
          </ul>
        </section>
      </div>
      <p v-else class="model-empty">
        {{ query ? t('assistant.acpModelNoMatch') : t('assistant.modelNoneNative') }}
      </p>
      </div>
    </div>
    <template #footer>
      <button type="button" class="ghost" :disabled="loading" @click="emit('refresh')">
        {{ t('assistant.acpModelRefresh') }}
      </button>
      <button type="button" class="ghost" @click="emit('close')">{{ t('common.close') }}</button>
    </template>
  </WorkbenchModal>
</template>

<style scoped>
.team-model-picker { display: flex; flex-direction: column; gap: 12px; }
.team-model-search {
  height: 34px; display: flex; align-items: center; gap: 8px; padding: 0 10px;
  border: 1px solid var(--border); border-radius: 9px; background: var(--input-bg);
  color: var(--muted-2);
}
.team-model-search:focus-within { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.team-model-search svg { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.4; }
.team-model-search input { min-width: 0; flex: 1; padding: 0; border: 0; outline: 0; box-shadow: none; background: transparent; color: var(--fg); }
.team-model-search input:focus,
.team-model-search input:focus-visible { outline: none; box-shadow: none; }
.search-clear { width: 20px; height: 20px; flex: none; padding: 0; border: 0; background: transparent; color: var(--muted); }
.model-hint { margin: 0; color: var(--muted-2); font-size: 11px; line-height: 1.5; }
.default-model {
  display: flex; align-items: center; gap: 8px; width: 100%; padding: 9px 11px;
  border: 1px solid var(--border); border-radius: 9px; background: var(--card-bg); text-align: left;
}
.default-model strong { min-width: 0; flex: 1; color: var(--fg-strong); font-size: 12px; overflow: hidden; text-overflow: ellipsis; }
.model-listbox { display: flex; flex-direction: column; gap: 10px; }
.default-model.active { border-color: color-mix(in srgb, var(--accent) 32%, var(--border)); background: color-mix(in srgb, var(--accent) 8%, var(--card-bg)); }
.default-model.is-highlighted { border-color: var(--accent); background: var(--accent-soft); box-shadow: 0 0 0 2px var(--accent-soft); }
.model-groups { display: flex; max-height: min(420px, calc(100dvh - var(--titlebar-h, 0px) - 310px)); flex-direction: column; gap: 8px; overflow-y: auto; }
.model-group { border: 1px solid var(--border); border-radius: 10px; background: var(--bg-sunken); }
.model-group.current { border-color: color-mix(in srgb, var(--accent) 40%, var(--border)); }
.group-toggle {
  width: 100%; display: flex; align-items: center; gap: 8px; padding: 9px 11px;
  border: 0; background: transparent; color: var(--fg); text-align: left;
}
.group-toggle:hover { background: color-mix(in srgb, var(--accent) 6%, transparent); }
.group-chevron {
  width: 8px; height: 8px; flex: none; border-right: 1.5px solid var(--muted);
  border-bottom: 1.5px solid var(--muted); transform: rotate(45deg); transition: transform .16s ease;
}
.model-group.collapsed .group-chevron { transform: rotate(-45deg); }
.group-title { min-width: 0; flex: 1; color: var(--fg-strong); font-size: 12px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; }
.group-meta { color: var(--muted-2); font-size: 10px; }
.current-label { flex: none; padding: 2px 7px; border-radius: 999px; background: var(--accent-soft); color: var(--accent); font-size: 10px; font-weight: 600; }
.model-list { display: flex; flex-direction: column; gap: 6px; margin: 0; padding: 0 8px 8px; list-style: none; }
.model-list button {
  width: 100%; display: flex; align-items: center; gap: 8px; padding: 8px 10px;
  border: 1px solid var(--border); border-radius: 8px; background: var(--card-bg); color: var(--fg); text-align: left;
  white-space: normal;
}
.model-list button:hover:not(:disabled) { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); }
.model-list button.active { border-color: color-mix(in srgb, var(--accent) 32%, var(--border)); background: color-mix(in srgb, var(--accent) 8%, var(--card-bg)); }
.model-list button.is-highlighted { border-color: var(--accent); background: var(--accent-soft); box-shadow: 0 0 0 2px var(--accent-soft); }
.model-list strong { min-width: 0; flex: 1; font-size: 12px; overflow-wrap: anywhere; }
.model-empty { padding: 22px 12px; color: var(--muted); font-size: 12px; text-align: center; }
</style>
