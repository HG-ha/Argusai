<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, useAttrs, watch } from 'vue'
import { isImeKeydown } from '../../ime.js'

defineOptions({ inheritAttrs: false })
const attrs = useAttrs()

const props = defineProps({
  modelValue: { type: [String, Number], default: '' },
  options: { type: Array, default: () => [] },
  placeholder: { type: String, default: '' },
  minWidth: { type: String, default: '112px' },
  /** Prefer opening upward (for bottom bars like pager). */
  preferUp: { type: Boolean, default: false },
  ariaLabel: { type: String, default: '' },
})
const triggerAriaLabel = computed(() => props.ariaLabel || attrs['aria-label'] || undefined)
const rootAttrs = computed(() => {
  const out = {}
  for (const [k, v] of Object.entries(attrs)) {
    if (k !== 'aria-label' && k !== 'aria-labelledby') out[k] = v
  }
  return out
})
const emit = defineEmits(['update:modelValue'])

const open = ref(false)
const root = ref(null)
const triggerEl = ref(null)
const menuEl = ref(null)
const menuStyle = ref({})

const current = computed(() =>
  props.options.find((o) => o.value === props.modelValue) || null,
)
const label = computed(() => current.value?.label ?? props.placeholder ?? '—')

function focusOption(index) {
  const opts = Array.from(menuEl.value?.querySelectorAll?.('.list-dd-opt') || [])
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

function pick(value) {
  emit('update:modelValue', value)
  closeMenu({ restoreFocus: true })
}

function placeMenu() {
  const trigger = triggerEl.value || root.value?.querySelector?.('.list-dd-trigger')
  if (!trigger) return
  const r = trigger.getBoundingClientRect()
  const menuH = Math.min(240, (props.options?.length || 1) * 34 + 12)
  const titlebarH = parseFloat(getComputedStyle(document.body).getPropertyValue('--titlebar-h')) || 0
  const spaceBelow = window.innerHeight - r.bottom - 8
  const spaceAbove = r.top - titlebarH - 8
  const up = props.preferUp
    ? spaceAbove >= Math.min(menuH, 120) || spaceAbove > spaceBelow
    : spaceBelow < menuH && spaceAbove > spaceBelow
  const minW = Math.max(r.width, 120)
  const maxW = Math.min(420, window.innerWidth - 16)
  const left = Math.min(Math.max(8, r.left), Math.max(8, window.innerWidth - minW - 8))
  menuStyle.value = {
    position: 'fixed',
    left: `${left}px`,
    minWidth: `${minW}px`,
    maxWidth: `${maxW}px`,
    zIndex: 'var(--z-dropdown)',
    maxHeight: `${Math.min(240, Math.max(100, up ? spaceAbove : spaceBelow))}px`,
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
    const opts = Array.from(menuEl.value?.querySelectorAll?.('.list-dd-opt') || [])
    const activeIdx = opts.findIndex(el => el.classList.contains('on'))
    focusOption(activeIdx >= 0 ? activeIdx : 0)
  }
}

function onDoc(e) {
  if (!open.value) return
  const t = e.target
  if (root.value?.contains(t) || menuEl.value?.contains(t)) return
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
  const opts = Array.from(menuEl.value?.querySelectorAll?.('.list-dd-opt') || [])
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
  <div ref="root" v-bind="rootAttrs" class="list-dd" :class="{ open }" :style="[{ minWidth }, rootAttrs.style]">
    <button
      ref="triggerEl"
      type="button"
      class="list-dd-trigger"
      aria-haspopup="listbox"
      :aria-expanded="open"
      :aria-label="triggerAriaLabel"
      :aria-labelledby="attrs['aria-labelledby'] || undefined"
      @click="toggle"
    >
      <span class="list-dd-label">{{ label }}</span>
      <span class="list-dd-caret" aria-hidden="true">▾</span>
    </button>
    <Teleport to="body">
      <div
        v-if="open"
        ref="menuEl"
        class="list-dd-menu list-dd-menu--portal"
        role="listbox"
        :style="menuStyle"
      >
        <button
          v-for="opt in options"
          :key="String(opt.value)"
          type="button"
          class="list-dd-opt"
          :class="{ on: opt.value === modelValue }"
          role="option"
          :aria-selected="opt.value === modelValue"
          :title="String(opt.label || '')"
          @click="pick(opt.value)"
        >{{ opt.label }}</button>
      </div>
    </Teleport>
  </div>
</template>
