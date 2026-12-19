<script setup>
import { nextTick, onMounted, onUnmounted, ref } from 'vue'

const tooltipEl = ref(null)
const visible = ref(false)
const text = ref('')
const placement = ref('top')
const position = ref({ left: '-9999px', top: '-9999px' })
const tooltipId = `workbench-tooltip-${Math.random().toString(36).slice(2)}`

let activeTrigger = null
let previousDescribedBy = null
let showTimer = null
let lastPointerDownAt = 0

function triggerFrom(node) {
  return node instanceof Element
    ? node.closest('[title], [data-workbench-tooltip]')
    : null
}

function hasAccessibleName(el) {
  if (el.getAttribute('aria-label')?.trim() || el.getAttribute('aria-labelledby')?.trim()) return true
  return Boolean(el.textContent?.trim())
}

function claimTooltipText(trigger) {
  if (trigger.hasAttribute('title')) {
    const raw = trigger.getAttribute('title') || ''
    const normalized = raw.trim()
    trigger.dataset.workbenchTooltipOrigTitle = raw
    if (normalized) {
      trigger.dataset.workbenchTooltip = normalized
      if (!hasAccessibleName(trigger)) {
        trigger.dataset.workbenchTooltipAria = '1'
        trigger.setAttribute('aria-label', normalized)
      }
    } else {
      delete trigger.dataset.workbenchTooltip
    }
    trigger.removeAttribute('title')
  }
  return String(trigger.dataset.workbenchTooltip || '').trim()
}

function releaseTrigger(trigger, { restoreTitle = true } = {}) {
  if (!trigger) return
  if (previousDescribedBy == null) trigger.removeAttribute('aria-describedby')
  else trigger.setAttribute('aria-describedby', previousDescribedBy)
  previousDescribedBy = null
  if (restoreTitle) {
    if (trigger.dataset.workbenchTooltipAria === '1') {
      trigger.removeAttribute('aria-label')
      delete trigger.dataset.workbenchTooltipAria
    }
    if (trigger.dataset.workbenchTooltipOrigTitle !== undefined && !trigger.hasAttribute('title')) {
      trigger.setAttribute('title', trigger.dataset.workbenchTooltipOrigTitle)
    }
    delete trigger.dataset.workbenchTooltipOrigTitle
  }
}

function isTriggerOccluded(trigger) {
  if (typeof document.elementFromPoint !== 'function') return false
  const rect = trigger.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return true
  const cx = Math.min(window.innerWidth - 1, Math.max(0, rect.left + rect.width / 2))
  const cy = Math.min(window.innerHeight - 1, Math.max(0, rect.top + rect.height / 2))
  const hit = document.elementFromPoint(cx, cy)
  if (!hit) return false
  return !trigger.contains(hit) && !hit.contains(trigger)
}

function clearShowTimer() {
  if (!showTimer) return
  window.clearTimeout(showTimer)
  showTimer = null
}

function hideTooltip({ restoreTitle = true } = {}) {
  clearShowTimer()
  releaseTrigger(activeTrigger, { restoreTitle })
  activeTrigger = null
  visible.value = false
}

function updatePosition() {
  if (!activeTrigger || !tooltipEl.value || !document.contains(activeTrigger)) {
    hideTooltip()
    return
  }
  const triggerRect = activeTrigger.getBoundingClientRect()
  const tooltipRect = tooltipEl.value.getBoundingClientRect()
  const gap = 9
  const viewportPadding = 8
  const titlebarInset = parseFloat(getComputedStyle(document.body).getPropertyValue('--titlebar-h')) || 0
  const minTop = titlebarInset + viewportPadding
  const fitsAbove = triggerRect.top >= tooltipRect.height + gap + minTop
  placement.value = fitsAbove ? 'top' : 'bottom'
  const idealLeft = triggerRect.left + (triggerRect.width - tooltipRect.width) / 2
  const left = Math.min(
    window.innerWidth - tooltipRect.width - viewportPadding,
    Math.max(viewportPadding, idealLeft),
  )
  const top = fitsAbove
    ? triggerRect.top - tooltipRect.height - gap
    : triggerRect.bottom + gap
  position.value = {
    left: `${Math.round(left)}px`,
    top: `${Math.round(Math.max(minTop, top))}px`,
  }
}

function showTooltip(trigger, { immediate = false } = {}) {
  const content = claimTooltipText(trigger)
  if (!content) {
    if (activeTrigger === trigger) hideTooltip()
    return
  }
  if (activeTrigger !== trigger) {
    releaseTrigger(activeTrigger)
    activeTrigger = trigger
    previousDescribedBy = trigger.getAttribute('aria-describedby')
    trigger.setAttribute(
      'aria-describedby',
      [previousDescribedBy, tooltipId].filter(Boolean).join(' '),
    )
  }
  text.value = content
  clearShowTimer()
  showTimer = window.setTimeout(async () => {
    showTimer = null
    if (activeTrigger !== trigger) return
    const fresh = claimTooltipText(trigger)
    if (!fresh || isTriggerOccluded(trigger)) {
      hideTooltip()
      return
    }
    text.value = fresh
    visible.value = true
    await nextTick()
    updatePosition()
  }, immediate ? 0 : 280)
}

function onPointerOver(event) {
  const trigger = triggerFrom(event.target)
  if (!trigger) return
  if (trigger === activeTrigger) {
    const updated = claimTooltipText(trigger)
    if (!updated) hideTooltip()
    else if (visible.value && updated !== text.value) {
      text.value = updated
      nextTick(updatePosition)
    }
    return
  }
  showTooltip(trigger)
}

function onPointerOut(event) {
  if (!activeTrigger) return
  const next = event.relatedTarget
  if (next instanceof Node && activeTrigger.contains(next)) return
  if (triggerFrom(next) === activeTrigger) return
  hideTooltip()
}

function onFocusIn(event) {
  if (performance.now() - lastPointerDownAt < 500) return
  const trigger = triggerFrom(event.target)
  if (trigger) showTooltip(trigger, { immediate: true })
}

function onFocusOut(event) {
  if (!activeTrigger) return
  const next = event.relatedTarget
  if (next instanceof Node && activeTrigger.contains(next)) return
  hideTooltip()
}

function onPointerDown() {
  lastPointerDownAt = performance.now()
  hideTooltip({ restoreTitle: false })
}

function onKeydown(event) {
  if (event.key === 'Escape' && visible.value) hideTooltip()
}

onMounted(() => {
  document.addEventListener('pointerover', onPointerOver, true)
  document.addEventListener('pointerout', onPointerOut, true)
  document.addEventListener('pointerdown', onPointerDown, true)
  document.addEventListener('keydown', onKeydown, true)
  document.addEventListener('focusin', onFocusIn, true)
  document.addEventListener('focusout', onFocusOut, true)
  window.addEventListener('resize', updatePosition)
  window.addEventListener('scroll', updatePosition, true)
})

onUnmounted(() => {
  document.removeEventListener('pointerover', onPointerOver, true)
  document.removeEventListener('pointerout', onPointerOut, true)
  document.removeEventListener('pointerdown', onPointerDown, true)
  document.removeEventListener('keydown', onKeydown, true)
  document.removeEventListener('focusin', onFocusIn, true)
  document.removeEventListener('focusout', onFocusOut, true)
  window.removeEventListener('resize', updatePosition)
  window.removeEventListener('scroll', updatePosition, true)
  hideTooltip()
})
</script>

<template>
  <Teleport to="body">
    <Transition name="workbench-tooltip">
      <div
        v-if="visible"
        :id="tooltipId"
        ref="tooltipEl"
        class="workbench-tooltip"
        :class="`is-${placement}`"
        :style="position"
        role="tooltip"
      >
        {{ text }}
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.workbench-tooltip {
  position: fixed;
  z-index: var(--z-tooltip);
  width: max-content;
  max-width: min(320px, calc(100vw - 16px));
  padding: 6px 9px;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  background: var(--popover-bg);
  color: var(--fg-strong);
  font: 500 11px/1.45 var(--ui);
  letter-spacing: .01em;
  overflow-wrap: anywhere;
  pointer-events: none;
  white-space: pre-line;
  box-shadow: var(--shadow-sm);
}

.workbench-tooltip-enter-active,
.workbench-tooltip-leave-active {
  transition: opacity 100ms ease, transform 100ms ease;
}

.workbench-tooltip-enter-from,
.workbench-tooltip-leave-to {
  opacity: 0;
}

.workbench-tooltip-enter-from.is-top,
.workbench-tooltip-leave-to.is-top {
  transform: translateY(2px);
}

.workbench-tooltip-enter-from.is-bottom,
.workbench-tooltip-leave-to.is-bottom {
  transform: translateY(-2px);
}

@media (prefers-reduced-motion: reduce) {
  .workbench-tooltip-enter-active,
  .workbench-tooltip-leave-active {
    transition: none;
  }
}
</style>
