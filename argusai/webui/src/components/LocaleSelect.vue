<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { t, i18n, LOCALES, currentLocaleMeta } from '../i18n.js'
import { isImeKeydown } from '../ime.js'
import { applyLocale } from '../composables/useLocale.js'

const props = defineProps({
  /** titlebar: compact chrome control. sidebar: full-width rail control. */
  variant: { type: String, default: 'sidebar' },
  collapsed: { type: Boolean, default: false },
})

const open = ref(false)
const root = ref(null)
const triggerEl = ref(null)
const menuEl = ref(null)
const menuStyle = ref({})

const current = computed(() => {
  void i18n.locale
  return currentLocaleMeta()
})

const triggerLabel = computed(() => current.value?.native || 'English')

function focusOption(index) {
  const opts = Array.from(menuEl.value?.querySelectorAll?.('.locale-dd-opt') || [])
  if (!opts.length) return
  const clamped = ((index % opts.length) + opts.length) % opts.length
  opts[clamped]?.focus?.()
}

function closeMenu({ restoreFocus = false } = {}) {
  open.value = false
  if (restoreFocus) {
    nextTick(() => triggerEl.value?.focus?.())
  }
}

function pick(id) {
  applyLocale(id)
  closeMenu({ restoreFocus: true })
}

function placeMenu() {
  const trigger = triggerEl.value || root.value?.querySelector?.('.locale-dd-trigger')
  if (!trigger) return
  const r = trigger.getBoundingClientRect()
  const width = Math.min(260, Math.max(r.width, props.variant === 'titlebar' ? 220 : 168))
  const menuH = Math.min(360, LOCALES.length * 46 + 16)
  const titlebarH = parseFloat(getComputedStyle(document.body).getPropertyValue('--titlebar-h')) || 0
  const spaceBelow = window.innerHeight - r.bottom - 8
  const spaceAbove = r.top - titlebarH - 8
  const up = props.variant === 'sidebar'
    ? spaceAbove >= menuH || spaceAbove >= spaceBelow
    : spaceBelow < menuH && spaceAbove > spaceBelow
  let left = props.variant === 'titlebar'
    ? r.right - width
    : r.left
  left = Math.min(Math.max(8, left), window.innerWidth - width - 8)
  menuStyle.value = {
    position: 'fixed',
    left: `${left}px`,
    width: `${width}px`,
    zIndex: 'var(--z-dropdown)',
    maxHeight: `${Math.min(360, Math.max(120, up ? spaceAbove : spaceBelow))}px`,
    overflowY: 'auto',
    ...(up
      ? { bottom: `${window.innerHeight - r.top + 6}px`, top: 'auto' }
      : { top: `${r.bottom + 6}px`, bottom: 'auto' }),
  }
}

async function toggle() {
  open.value = !open.value
  if (open.value) {
    await nextTick()
    placeMenu()
    const opts = Array.from(menuEl.value?.querySelectorAll?.('.locale-dd-opt') || [])
    const activeIdx = opts.findIndex(el => el.classList.contains('on'))
    focusOption(activeIdx >= 0 ? activeIdx : 0)
  }
}

function onDoc(e) {
  if (!open.value) return
  const target = e.target
  if (root.value?.contains(target) || menuEl.value?.contains(target)) return
  closeMenu()
}

function onKey(e) {
  if (!open.value || isImeKeydown(e)) return
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    closeMenu({ restoreFocus: true })
    return
  }
  const opts = Array.from(menuEl.value?.querySelectorAll?.('.locale-dd-opt') || [])
  if (!opts.length) return
  const curIdx = opts.indexOf(document.activeElement)
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    e.stopPropagation()
    focusOption(curIdx < 0 ? 0 : curIdx + 1)
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    e.stopPropagation()
    focusOption(curIdx < 0 ? opts.length - 1 : curIdx - 1)
  } else if (e.key === 'Home') {
    e.preventDefault()
    e.stopPropagation()
    focusOption(0)
  } else if (e.key === 'End') {
    e.preventDefault()
    e.stopPropagation()
    focusOption(opts.length - 1)
  }
}

function onReposition() {
  if (open.value) placeMenu()
}

watch(open, (v) => {
  if (v) nextTick(placeMenu)
})

onMounted(() => {
  document.addEventListener('pointerdown', onDoc, true)
  document.addEventListener('keydown', onKey, true)
  window.addEventListener('resize', onReposition)
  window.addEventListener('scroll', onReposition, true)
})
onUnmounted(() => {
  document.removeEventListener('pointerdown', onDoc, true)
  document.removeEventListener('keydown', onKey, true)
  window.removeEventListener('resize', onReposition)
  window.removeEventListener('scroll', onReposition, true)
})
</script>

<template>
  <div
    ref="root"
    class="locale-dd"
    :class="[`variant-${variant}`, { open, collapsed }]"
  >
    <button
      ref="triggerEl"
      type="button"
      class="locale-dd-trigger"
      :class="{ 'titlebar-btn': variant === 'titlebar' }"
      :title="t('lang.choose')"
      :aria-label="t('lang.choose')"
      :aria-expanded="open"
      aria-haspopup="listbox"
      @click.stop="toggle"
    >
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <circle cx="12" cy="12" r="9"/>
        <path d="M3 12h18M12 3c2.5 3 2.5 15 0 18M12 3c-2.5 3-2.5 15 0 18"/>
      </svg>
      <span class="locale-dd-label">{{ triggerLabel }}</span>
      <span class="locale-dd-caret" aria-hidden="true">▾</span>
    </button>
    <Teleport to="body">
      <div
        v-if="open"
        ref="menuEl"
        class="locale-dd-menu"
        role="listbox"
        :aria-label="t('lang.choose')"
        :style="menuStyle"
      >
        <button
          v-for="opt in LOCALES"
          :key="opt.id"
          type="button"
          class="locale-dd-opt"
          :class="{ on: opt.id === i18n.locale }"
          role="option"
          :aria-selected="opt.id === i18n.locale"
          @click="pick(opt.id)"
        >
          <span class="locale-dd-opt-copy">
            <strong>{{ opt.native }}</strong>
            <small v-if="opt.english !== opt.native">{{ opt.english }}</small>
          </span>
        </button>
      </div>
    </Teleport>
  </div>
</template>
