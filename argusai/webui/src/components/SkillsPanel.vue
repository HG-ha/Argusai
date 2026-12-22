<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { NSelect, NSwitch } from 'naive-ui'
import { api } from '../api.js'
import { navigate, route } from '../router.js'
import { t } from '../i18n.js'
import { showToast } from '../state.js'
import { useConfirm } from '../composables/useConfirm.js'
import { useLiveChannel } from '../composables/useLiveChannel.js'
import MarkdownText from './assistant/MarkdownText.vue'
import SkillMarketplaceModal from './SkillMarketplaceModal.vue'
import WorkbenchModal from './workbench/WorkbenchModal.vue'

const confirmDialog = useConfirm()
const LIST_CHUNK = 30

const skills = ref([])
const toolOptions = ref([])
const loading = ref(false)
const saving = ref(false)
const searchText = ref('')
const sourceFilter = ref('all') // 'all' | 'builtin' | 'override' | 'custom'
const visibleCount = ref(LIST_CHUNK)
const skillsListEl = ref(null)
const selectedName = ref('')
const activeSkill = ref(null)
const activeTab = ref('edit') // 'edit' | 'files' | 'preview'
const editorMode = ref('form') // 'form' | 'raw'
const dirty = ref(false)
const skillsRoot = ref('')
const importInput = ref(null)
const showMarketModal = ref(false)

// Form draft for SKILL.md
const draft = ref(emptyDraft())

// Resource file browser state
const selectedFile = ref('')
const fileContent = ref('')
const fileIsBinary = ref(false)
const fileSize = ref(0)
const fileLoading = ref(false)
const fileSaving = ref(false)
const fileDirty = ref(false)
const newFileBucket = ref('references')
const newFileName = ref('')
const showNewFile = ref(false)

// New skill modal state
const showCreateModal = ref(false)
const createForm = ref({ name: '', description: '', keywords: '', body: '' })
const creating = ref(false)

function emptyDraft() {
  return {
    name: '',
    description: '',
    injectPriority: 0,
    triggerKeywordsText: '',
    triggerTools: [],
    disableModelInvocation: false,
    userInvocable: true,
    body: '',
    raw: '',
  }
}

const sourceCounts = computed(() => {
  const counts = { all: skills.value.length, builtin: 0, override: 0, custom: 0 }
  for (const s of skills.value) {
    if (s.source === 'override') counts.override += 1
    else if (s.source === 'custom') counts.custom += 1
    else counts.builtin += 1
  }
  return counts
})

const filteredSkills = computed(() => {
  const q = searchText.value.trim().toLowerCase()
  return skills.value.filter((s) => {
    if (sourceFilter.value !== 'all' && s.source !== sourceFilter.value) return false
    if (!q) return true
    const hay = [
      s.name,
      s.dir_name,
      s.description,
      ...(s.trigger_keywords || []),
      ...(s.trigger_tools || []),
    ].join(' ').toLowerCase()
    return hay.includes(q)
  })
})

const visibleSkills = computed(() => filteredSkills.value.slice(0, visibleCount.value))
const hasMoreSkills = computed(() => filteredSkills.value.length > visibleSkills.value.length)

function loadMoreSkills() {
  if (!hasMoreSkills.value) return
  visibleCount.value = Math.min(filteredSkills.value.length, visibleCount.value + LIST_CHUNK)
}

function onSkillsListScroll(ev) {
  const el = ev.target
  if (!el || !hasMoreSkills.value) return
  if (el.scrollTop + el.clientHeight >= el.scrollHeight - 100) {
    loadMoreSkills()
  }
}

async function ensureSkillVisible(dirName) {
  const idx = filteredSkills.value.findIndex((s) => s.dir_name === dirName || s.name === dirName)
  if (idx >= visibleCount.value) {
    visibleCount.value = Math.min(filteredSkills.value.length, idx + 10)
  }
  await nextTick()
  const el = skillsListEl.value?.querySelector(`[data-skill="${CSS.escape(dirName)}"]`)
  if (el && typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ block: 'nearest' })
  }
}

watch([searchText, sourceFilter], () => {
  visibleCount.value = LIST_CHUNK
  if (skillsListEl.value) skillsListEl.value.scrollTop = 0
})

const totalResourceCount = computed(() => {
  const r = activeSkill.value?.resources
  if (!r) return 0
  return (r.scripts?.length || 0) + (r.references?.length || 0) + (r.assets?.length || 0)
})

const currentLineCount = computed(() => {
  const text = editorMode.value === 'raw' ? draft.value.raw : draft.value.body
  if (!text) return 0
  return text.split('\n').length
})

const isScriptFile = computed(() => selectedFile.value.startsWith('scripts/'))

const resourceBuckets = computed(() => {
  const r = activeSkill.value?.resources || {}
  return [
    { key: 'scripts', label: t('skills.bucketScripts'), files: r.scripts || [] },
    { key: 'references', label: t('skills.bucketReferences'), files: r.references || [] },
    { key: 'assets', label: t('skills.bucketAssets'), files: r.assets || [] },
  ]
})

function sourceLabel(src) {
  if (src === 'override') return t('skills.sourceOverride')
  if (src === 'custom') return t('skills.sourceCustom')
  return t('skills.sourceBuiltin')
}

function hydrateDraft(skill) {
  draft.value = {
    name: skill.name || skill.dir_name || '',
    description: skill.description || '',
    injectPriority: Number(skill.inject_priority || 0),
    triggerKeywordsText: (skill.trigger_keywords || []).join('\n'),
    triggerTools: [...(skill.trigger_tools || [])],
    disableModelInvocation: Boolean(skill.disable_model_invocation),
    userInvocable: skill.user_invocable !== false,
    body: skill.body || '',
    raw: skill.raw || '',
  }
  dirty.value = false
}

async function loadSkills(keepSelection = true) {
  loading.value = true
  try {
    const res = await api.listSkills(true)
    if (!res?.ok) throw new Error(res?.error || t('skills.loadFailed'))
    skills.value = res.skills || []
    skillsRoot.value = res.root || ''
    const wanted = route.params?.name || (keepSelection ? selectedName.value : '')
    if (wanted && skills.value.some((s) => s.dir_name === wanted || s.name === wanted)) {
      const hit = skills.value.find((s) => s.dir_name === wanted || s.name === wanted)
      await selectSkill(hit.dir_name, { skipConfirm: true, updateUrl: false })
    } else if (!selectedName.value && skills.value.length) {
      await selectSkill(skills.value[0].dir_name, { skipConfirm: true, updateUrl: false })
    } else if (!skills.value.length) {
      selectedName.value = ''
      activeSkill.value = null
    }
  } catch (err) {
    showToast(err.message || String(err), 'error')
  } finally {
    loading.value = false
  }
}

async function loadTools() {
  try {
    const res = await api.listSkillToolNames()
    if (res?.ok && Array.isArray(res.tools)) {
      toolOptions.value = res.tools.map((name) => ({ label: name, value: name }))
    }
  } catch {
    toolOptions.value = []
  }
}

async function selectSkill(name, { skipConfirm = false, updateUrl = true } = {}) {
  if (!name) return
  if (!skipConfirm && (dirty.value || fileDirty.value)) {
    const ok = await confirmDialog({
      title: t('skills.unsavedTitle'),
      content: t('skills.unsavedBody'),
      positiveText: t('skills.discard'),
      negativeText: t('common.cancel'),
      type: 'warning',
    })
    if (!ok) return
  }
  try {
    const res = await api.getSkill(name)
    if (!res?.ok || !res.skill) throw new Error(res?.error || t('skills.loadFailed'))
    selectedName.value = res.skill.dir_name || res.skill.name
    activeSkill.value = res.skill
    hydrateDraft(res.skill)
    selectedFile.value = ''
    fileContent.value = ''
    fileIsBinary.value = false
    fileSize.value = 0
    fileDirty.value = false
    showNewFile.value = false
    if (updateUrl) navigate(`/skills/${encodeURIComponent(selectedName.value)}`)
    void ensureSkillVisible(selectedName.value)
  } catch (err) {
    showToast(err.message || String(err), 'error')
  }
}

async function toggleEnabled(skill, enabled) {
  try {
    const res = await api.setSkillEnabled(skill.dir_name || skill.name, enabled)
    if (!res?.ok) throw new Error(res?.error || t('skills.saveFailed'))
    skill.enabled = Boolean(res.skill?.enabled)
    if (activeSkill.value && activeSkill.value.dir_name === skill.dir_name) {
      activeSkill.value.enabled = skill.enabled
    }
    showToast(skill.enabled ? t('skills.enabledToast') : t('skills.disabledToast'), 'ok')
  } catch (err) {
    showToast(err.message || String(err), 'error')
  }
}

async function saveCurrentSkill() {
  if (!activeSkill.value || saving.value) return
  saving.value = true
  try {
    const dirName = activeSkill.value.dir_name || activeSkill.value.name
    let payload
    if (editorMode.value === 'raw') {
      payload = { name: dirName, raw: draft.value.raw }
    } else {
      const keywords = draft.value.triggerKeywordsText
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean)
      payload = {
        name: dirName,
        description: draft.value.description.trim(),
        inject_priority: Number(draft.value.injectPriority || 0),
        trigger_keywords: keywords,
        trigger_tools: draft.value.triggerTools || [],
        disable_model_invocation: Boolean(draft.value.disableModelInvocation),
        user_invocable: draft.value.userInvocable !== false,
        body: draft.value.body,
      }
    }
    const res = await api.saveSkill(payload)
    if (!res?.ok || !res.skill) throw new Error(res?.error || t('skills.saveFailed'))
    activeSkill.value = res.skill
    hydrateDraft(res.skill)
    await refreshListSummary(res.skill)
    showToast(t('skills.savedToast'), 'ok')
  } catch (err) {
    showToast(err.message || String(err), 'error')
  } finally {
    saving.value = false
  }
}

async function refreshListSummary(updatedSkill) {
  const res = await api.listSkills(true)
  if (res?.ok && Array.isArray(res.skills)) {
    skills.value = res.skills
    skillsRoot.value = res.root || skillsRoot.value
  } else if (updatedSkill) {
    const idx = skills.value.findIndex((s) => s.dir_name === updatedSkill.dir_name)
    if (idx >= 0) skills.value[idx] = { ...skills.value[idx], ...updatedSkill }
  }
}

async function removeOrRevertSkill() {
  if (!activeSkill.value) return
  const isOverride = activeSkill.value.source === 'override'
  const ok = await confirmDialog({
    title: isOverride ? t('skills.revertTitle') : t('skills.deleteTitle'),
    content: isOverride
      ? t('skills.revertConfirm', { name: activeSkill.value.name })
      : t('skills.deleteConfirm', { name: activeSkill.value.name }),
    positiveText: isOverride ? t('skills.revertAction') : t('common.delete'),
    negativeText: t('common.cancel'),
    type: isOverride ? 'warning' : 'error',
  })
  if (!ok) return
  try {
    const name = activeSkill.value.dir_name || activeSkill.value.name
    const res = await api.deleteSkill(name)
    if (!res?.ok) throw new Error(res?.error || t('skills.deleteFailed'))
    showToast(res.reverted_to_builtin ? t('skills.revertedToast') : t('skills.deletedToast'), 'ok')
    dirty.value = false
    fileDirty.value = false
    await loadSkills(res.reverted_to_builtin)
    if (!res.reverted_to_builtin) navigate('/skills')
  } catch (err) {
    showToast(err.message || String(err), 'error')
  }
}

function openCreateModal() {
  createForm.value = {
    name: '',
    description: '',
    keywords: '',
    body: '## Workflow\n\n1. Inspect inputs and scope first.\n2. Run the minimal reproducible check.\n3. Record evidence and summarize clearly.\n',
  }
  showCreateModal.value = true
}

async function submitCreateSkill() {
  if (creating.value) return
  const name = createForm.value.name.trim()
  const desc = createForm.value.description.trim()
  if (!name || !desc) {
    showToast(t('skills.createValidation'), 'error')
    return
  }
  creating.value = true
  try {
    const keywords = createForm.value.keywords
      .split(/\r?\n/)
      .map((x) => x.trim())
      .filter(Boolean)
    const res = await api.saveSkill({
      name,
      description: desc,
      trigger_keywords: keywords,
      trigger_tools: [],
      body: createForm.value.body,
    })
    if (!res?.ok || !res.skill) throw new Error(res?.error || t('skills.saveFailed'))
    showCreateModal.value = false
    await refreshListSummary(res.skill)
    selectedName.value = res.skill.dir_name
    activeSkill.value = res.skill
    hydrateDraft(res.skill)
    activeTab.value = 'edit'
    navigate(`/skills/${encodeURIComponent(res.skill.dir_name)}`)
    showToast(t('skills.createdToast'), 'ok')
  } catch (err) {
    showToast(err.message || String(err), 'error')
  } finally {
    creating.value = false
  }
}

async function openResourceFile(relPath) {
  if (!activeSkill.value || !relPath) return
  if (fileDirty.value) {
    const ok = await confirmDialog({
      title: t('skills.unsavedTitle'),
      content: t('skills.unsavedBody'),
      positiveText: t('skills.discard'),
      negativeText: t('common.cancel'),
      type: 'warning',
    })
    if (!ok) return
  }
  fileLoading.value = true
  selectedFile.value = relPath
  try {
    const res = await api.readSkillFile(activeSkill.value.dir_name || activeSkill.value.name, relPath)
    if (!res?.ok) throw new Error(res?.error || t('skills.fileReadFailed'))
    fileIsBinary.value = Boolean(res.is_binary)
    fileSize.value = Number(res.size || 0)
    fileContent.value = res.content || ''
    fileDirty.value = false
  } catch (err) {
    showToast(err.message || String(err), 'error')
  } finally {
    fileLoading.value = false
  }
}

async function saveResourceFile() {
  if (!activeSkill.value || !selectedFile.value || fileSaving.value) return
  fileSaving.value = true
  try {
    const name = activeSkill.value.dir_name || activeSkill.value.name
    const res = await api.saveSkillFile(name, selectedFile.value, fileContent.value)
    if (!res?.ok) throw new Error(res?.error || t('skills.saveFailed'))
    if (res.skill) {
      activeSkill.value = res.skill
      await refreshListSummary(res.skill)
    }
    fileDirty.value = false
    showToast(t('skills.fileSavedToast'), 'ok')
  } catch (err) {
    showToast(err.message || String(err), 'error')
  } finally {
    fileSaving.value = false
  }
}

async function createResourceFile() {
  if (!activeSkill.value) return
  const fname = newFileName.value.trim().replace(/^\/+/, '')
  if (!fname) return
  const relPath = `${newFileBucket.value}/${fname}`
  const template = newFileBucket.value === 'scripts' && fname.endsWith('.py')
    ? 'import sys\n\ndef main() -> None:\n    print("ok")\n\nif __name__ == "__main__":\n    main()\n'
    : ''
  try {
    const name = activeSkill.value.dir_name || activeSkill.value.name
    const res = await api.saveSkillFile(name, relPath, template)
    if (!res?.ok) throw new Error(res?.error || t('skills.saveFailed'))
    if (res.skill) {
      activeSkill.value = res.skill
      await refreshListSummary(res.skill)
    }
    showNewFile.value = false
    newFileName.value = ''
    await openResourceFile(relPath)
    showToast(t('skills.fileCreatedToast'), 'ok')
  } catch (err) {
    showToast(err.message || String(err), 'error')
  }
}

async function removeResourceFile() {
  if (!activeSkill.value || !selectedFile.value) return
  const ok = await confirmDialog({
    title: t('skills.fileDeleteTitle'),
    content: t('skills.fileDeleteConfirm', { path: selectedFile.value }),
    positiveText: t('common.delete'),
    negativeText: t('common.cancel'),
    type: 'error',
  })
  if (!ok) return
  try {
    const name = activeSkill.value.dir_name || activeSkill.value.name
    const res = await api.deleteSkillFile(name, selectedFile.value)
    if (!res?.ok) throw new Error(res?.error || t('skills.deleteFailed'))
    if (res.skill) {
      activeSkill.value = res.skill
      await refreshListSummary(res.skill)
    }
    selectedFile.value = ''
    fileContent.value = ''
    fileDirty.value = false
    showToast(t('skills.fileDeletedToast'), 'ok')
  } catch (err) {
    showToast(err.message || String(err), 'error')
  }
}

async function exportCurrentSkill() {
  if (!activeSkill.value) return
  try {
    const res = await api.exportSkillZip(activeSkill.value.dir_name || activeSkill.value.name)
    if (!res?.ok || !res.data_base64) throw new Error(res?.error || t('skills.exportFailed'))
    const binary = atob(res.data_base64)
    const bytes = new Uint8Array(binary.length)
    for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i)
    const blob = new Blob([bytes], { type: 'application/zip' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = res.filename || `${activeSkill.value.dir_name}.zip`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
    showToast(t('skills.exportedToast'), 'ok')
  } catch (err) {
    showToast(err.message || String(err), 'error')
  }
}

function triggerImport() {
  importInput.value?.click()
}

async function onImportSelected(ev) {
  const file = ev.target?.files?.[0]
  if (ev.target) ev.target.value = ''
  if (!file) return
  try {
    const buf = await file.arrayBuffer()
    const bytes = new Uint8Array(buf)
    let binary = ''
    const chunk = 0x8000
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
    }
    const b64 = btoa(binary)
    const res = await api.importSkillZip(b64, true)
    if (!res?.ok || !res.skill) throw new Error(res?.error || t('skills.importFailed'))
    await refreshListSummary(res.skill)
    selectedName.value = res.skill.dir_name
    activeSkill.value = res.skill
    hydrateDraft(res.skill)
    if (res.skill.has_scripts) {
      activeTab.value = 'files'
      showToast(t('skills.importedWithScriptsToast'), 'warning')
    } else {
      activeTab.value = 'edit'
      showToast(t('skills.importedToast'), 'ok')
    }
    navigate(`/skills/${encodeURIComponent(res.skill.dir_name)}`)
  } catch (err) {
    showToast(err.message || String(err), 'error')
  }
}

async function onMarketInstalled(skill) {
  await refreshListSummary(skill)
  selectedName.value = skill.dir_name
  activeSkill.value = skill
  hydrateDraft(skill)
  showMarketModal.value = false
  if (skill.has_scripts) {
    activeTab.value = 'files'
    showToast(t('skills.importedWithScriptsToast'), 'warning')
  } else {
    activeTab.value = 'preview'
    showToast(t('skills.marketInstalledToast'), 'ok')
  }
  navigate(`/skills/${encodeURIComponent(skill.dir_name)}`)
  void ensureSkillVisible(skill.dir_name)
}

async function openSkillsFolder(targetName = '') {
  try {
    const res = await api.openSkillsDir(targetName)
    if (!res?.ok) throw new Error(res?.error || t('skills.openDirFailed'))
  } catch (err) {
    showToast(err.message || String(err), 'error')
  }
}

watch(
  () => route.params?.name,
  (val) => {
    if (route.name === 'skills' && val && val !== selectedName.value) {
      selectSkill(val, { skipConfirm: true, updateUrl: false })
    }
  },
)

useLiveChannel('skills', () => {
  if (!dirty.value && !fileDirty.value) void loadSkills(true)
}, { debounceMs: 300 })

onMounted(() => {
  void loadSkills(true)
  void loadTools()
})
</script>

<template>
  <div class="page skills-page">
    <div class="page-head">
      <div class="skills-head-left">
        <h1>{{ t('skills.title') }}</h1>
        <span class="skills-count-pill mono">{{ sourceCounts.all }}</span>
      </div>
      <div class="row-gap-sm">
        <input ref="importInput" type="file" accept=".zip" class="sr-only-input" @change="onImportSelected" />
        <button type="button" class="ghost" @click="showMarketModal = true">{{ t('skills.marketplace') }}</button>
        <button type="button" class="ghost" @click="triggerImport">{{ t('skills.importZip') }}</button>
        <button type="button" class="ghost" :title="skillsRoot" @click="openSkillsFolder('')">{{ t('skills.openDir') }}</button>
        <button type="button" class="primary" @click="openCreateModal">{{ t('skills.newSkill') }}</button>
      </div>
    </div>

    <div class="skills-shell">
      <aside class="skills-rail">
        <div class="skills-rail-head">
          <input
            v-model="searchText"
            type="search"
            class="skills-search"
            :placeholder="t('skills.searchPlaceholder')"
          />
          <div class="skills-filter-row" role="tablist">
            <button
              v-for="item in ['all', 'builtin', 'override', 'custom']"
              :key="item"
              type="button"
              role="tab"
              class="skills-filter-chip"
              :class="{ active: sourceFilter === item }"
              :aria-selected="sourceFilter === item"
              @click="sourceFilter = item"
            >
              <span>{{ t(`skills.filter_${item}`) }}</span>
              <span class="mono">{{ sourceCounts[item] }}</span>
            </button>
          </div>
        </div>

        <div ref="skillsListEl" class="skills-list" role="list" @scroll="onSkillsListScroll">
          <div v-if="!filteredSkills.length && !loading" class="skills-list-empty">
            {{ t('skills.emptyList') }}
          </div>
          <div
            v-for="item in visibleSkills"
            :key="item.dir_name"
            :data-skill="item.dir_name"
            class="skill-row"
            :class="{ active: selectedName === item.dir_name, disabled: !item.enabled }"
            role="listitem"
            tabindex="0"
            @click="selectSkill(item.dir_name)"
            @keydown.enter.prevent="selectSkill(item.dir_name)"
          >
            <div class="skill-row-main">
              <div class="skill-row-title">
                <span class="skill-name">{{ item.name }}</span>
                <span v-if="item.source !== 'builtin'" class="skill-badge" :class="`tone-${item.source}`">
                  {{ sourceLabel(item.source) }}
                </span>
                <span v-if="item.has_scripts" class="skill-badge tone-script">{{ t('skills.badgeScripts') }}</span>
                <span v-else-if="item.has_references || item.has_assets" class="skill-badge tone-ref">{{ t('skills.badgeResources') }}</span>
              </div>
              <div class="skill-row-desc">{{ item.description }}</div>
            </div>
            <div class="skill-row-toggle" @click.stop>
              <NSwitch
                size="small"
                :value="item.enabled"
                @update:value="(val) => toggleEnabled(item, val)"
              />
            </div>
          </div>
          <div v-if="hasMoreSkills" class="skills-load-more">
            <button type="button" class="ghost tiny" @click="loadMoreSkills">
              {{ t('skills.loadMoreCount', { shown: visibleSkills.length, total: filteredSkills.length }) }}
            </button>
          </div>
        </div>
      </aside>

      <section class="skills-detail">
        <div v-if="!activeSkill" class="skills-detail-empty">
          {{ t('skills.selectPrompt') }}
        </div>

        <template v-else>
          <div class="skills-detail-head">
            <div class="skills-detail-title">
              <h2>{{ activeSkill.name }}</h2>
              <span class="skill-badge" :class="`tone-${activeSkill.source}`">{{ sourceLabel(activeSkill.source) }}</span>
              <span class="skills-line-pill mono" :class="{ warn: currentLineCount >= 280, over: currentLineCount > 300 }">
                {{ currentLineCount }} / 300
              </span>
            </div>
            <div class="skills-detail-actions">
              <button type="button" class="ghost sm" @click="openSkillsFolder(activeSkill.dir_name)">{{ t('skills.revealFolder') }}</button>
              <button type="button" class="ghost sm" @click="exportCurrentSkill">{{ t('skills.exportZip') }}</button>
              <button
                v-if="activeSkill.source === 'override'"
                type="button"
                class="ghost sm"
                @click="removeOrRevertSkill"
              >
                {{ t('skills.revertAction') }}
              </button>
              <button
                v-else-if="activeSkill.source === 'custom'"
                type="button"
                class="danger sm"
                @click="removeOrRevertSkill"
              >
                {{ t('common.delete') }}
              </button>
              <button
                v-if="activeTab === 'edit'"
                type="button"
                class="primary sm"
                :disabled="saving || !dirty"
                @click="saveCurrentSkill"
              >
                {{ saving ? t('skills.saving') : t('common.save') }}
              </button>
            </div>
          </div>

          <div class="skills-subtabs">
            <div class="skills-tabs-left" role="tablist">
              <button type="button" role="tab" :class="{ active: activeTab === 'edit' }" @click="activeTab = 'edit'">
                SKILL.md
              </button>
              <button type="button" role="tab" :class="{ active: activeTab === 'files' }" @click="activeTab = 'files'">
                {{ t('skills.tabFiles') }}
                <span class="mono tab-count">{{ totalResourceCount }}</span>
              </button>
              <button type="button" role="tab" :class="{ active: activeTab === 'preview' }" @click="activeTab = 'preview'">
                {{ t('skills.tabPreview') }}
              </button>
            </div>
            <div v-if="activeTab === 'edit'" class="skills-mode-switch">
              <button type="button" :class="{ active: editorMode === 'form' }" @click="editorMode = 'form'">{{ t('skills.modeForm') }}</button>
              <button type="button" :class="{ active: editorMode === 'raw' }" @click="editorMode = 'raw'">{{ t('skills.modeRaw') }}</button>
            </div>
          </div>

          <div v-if="activeTab === 'edit'" class="skills-editor-pane">
            <div v-if="activeSkill.source === 'builtin'" class="skills-note-bar">
              {{ t('skills.builtinOverrideNote') }}
            </div>

            <template v-if="editorMode === 'form'">
              <div class="skills-meta-grid">
                <label class="field span-2">
                  <span>{{ t('skills.fieldDescription') }}</span>
                  <input v-model="draft.description" type="text" @input="dirty = true" />
                </label>
                <label class="field">
                  <span>{{ t('skills.fieldPriority') }}</span>
                  <input v-model.number="draft.injectPriority" type="number" min="0" max="100" @input="dirty = true" />
                </label>
                <div class="field skills-switches">
                  <label class="inline-switch">
                    <input v-model="draft.disableModelInvocation" type="checkbox" @change="dirty = true" />
                    <span>{{ t('skills.disableModel') }}</span>
                  </label>
                  <label class="inline-switch">
                    <input v-model="draft.userInvocable" type="checkbox" @change="dirty = true" />
                    <span>{{ t('skills.userInvocable') }}</span>
                  </label>
                </div>
                <label class="field">
                  <span>{{ t('skills.fieldKeywords') }}</span>
                  <textarea
                    v-model="draft.triggerKeywordsText"
                    rows="2"
                    class="mono"
                    :placeholder="t('skills.keywordsPlaceholder')"
                    @input="dirty = true"
                  ></textarea>
                </label>
                <div class="field">
                  <span>{{ t('skills.fieldTools') }}</span>
                  <NSelect
                    v-model:value="draft.triggerTools"
                    multiple
                    filterable
                    tag
                    clearable
                    size="small"
                    :options="toolOptions"
                    :placeholder="t('skills.toolsPlaceholder')"
                    @update:value="dirty = true"
                  />
                </div>
              </div>
              <label class="field skills-body-field">
                <span>{{ t('skills.fieldBody') }}</span>
                <textarea
                  v-model="draft.body"
                  class="mono skills-code-area"
                  spellcheck="false"
                  @input="dirty = true"
                ></textarea>
              </label>
            </template>

            <textarea
              v-else
              v-model="draft.raw"
              class="mono skills-code-area skills-raw-area"
              spellcheck="false"
              @input="dirty = true"
            ></textarea>
          </div>

          <div v-else-if="activeTab === 'files'" class="skills-files-pane">
            <div class="skills-file-tree">
              <div class="skills-file-tree-head">
                <span>{{ t('skills.resourcesTitle') }}</span>
                <button type="button" class="ghost tiny" @click="showNewFile = !showNewFile">+ {{ t('skills.newFile') }}</button>
              </div>
              <div v-if="showNewFile" class="skills-new-file-box">
                <div class="skills-new-file-row">
                  <select v-model="newFileBucket" class="bucket-select">
                    <option value="references">references/</option>
                    <option value="scripts">scripts/</option>
                    <option value="assets">assets/</option>
                  </select>
                  <input
                    v-model="newFileName"
                    type="text"
                    class="mono"
                    :placeholder="t('skills.newFilePlaceholder')"
                    @keydown.enter.prevent="createResourceFile"
                  />
                </div>
                <div class="skills-new-file-actions">
                  <button type="button" class="ghost tiny" @click="showNewFile = false">{{ t('common.cancel') }}</button>
                  <button type="button" class="primary tiny" :disabled="!newFileName.trim()" @click="createResourceFile">{{ t('skills.create') }}</button>
                </div>
              </div>

              <div v-for="bucket in resourceBuckets" :key="bucket.key" class="skills-bucket">
                <div class="skills-bucket-label">
                  <span>{{ bucket.label }}</span>
                  <span class="mono">{{ bucket.files.length }}</span>
                </div>
                <div v-if="!bucket.files.length" class="skills-bucket-empty">—</div>
                <button
                  v-for="rel in bucket.files"
                  :key="rel"
                  type="button"
                  class="skills-file-item mono"
                  :class="{ active: selectedFile === rel }"
                  @click="openResourceFile(rel)"
                >
                  {{ rel.replace(bucket.key + '/', '') }}
                </button>
              </div>
            </div>

            <div class="skills-file-editor">
              <div v-if="!selectedFile" class="skills-detail-empty">
                {{ t('skills.selectFilePrompt') }}
              </div>
              <template v-else>
                <div class="skills-file-head">
                  <span class="mono">{{ selectedFile }}</span>
                  <div class="row-gap-xs">
                    <button type="button" class="danger sm" @click="removeResourceFile">{{ t('common.delete') }}</button>
                    <button
                      v-if="!fileIsBinary"
                      type="button"
                      class="primary sm"
                      :disabled="fileSaving || !fileDirty"
                      @click="saveResourceFile"
                    >
                      {{ fileSaving ? t('skills.saving') : t('common.save') }}
                    </button>
                  </div>
                </div>
                <div v-if="isScriptFile" class="skills-script-warn">
                  {{ t('skills.scriptTrustWarning') }}
                </div>
                <div v-if="fileLoading" class="skills-detail-empty">{{ t('common.loading') }}</div>
                <div v-else-if="fileIsBinary" class="skills-detail-empty">
                  {{ t('skills.binaryFileHint', { size: fileSize }) }}
                </div>
                <textarea
                  v-else
                  v-model="fileContent"
                  class="mono skills-code-area skills-file-area"
                  spellcheck="false"
                  @input="fileDirty = true"
                ></textarea>
              </template>
            </div>
          </div>

          <div v-else class="skills-preview-pane">
            <div class="skills-preview-meta">
              <p class="skills-preview-desc">{{ draft.description }}</p>
              <div v-if="activeSkill.trigger_tools?.length" class="skills-tag-list">
                <span class="skills-tag-label">{{ t('skills.fieldTools') }}:</span>
                <span v-for="tool in activeSkill.trigger_tools" :key="tool" class="skills-meta-chip mono">{{ tool }}</span>
              </div>
              <div v-if="activeSkill.trigger_keywords?.length" class="skills-tag-list">
                <span class="skills-tag-label">{{ t('skills.fieldKeywords') }}:</span>
                <span v-for="kw in activeSkill.trigger_keywords" :key="kw" class="skills-meta-chip mono">{{ kw }}</span>
              </div>
            </div>
            <MarkdownText :text="draft.body" />
          </div>
        </template>
      </section>
    </div>

    <WorkbenchModal :open="showCreateModal" :title="t('skills.newSkill')" size="lg" :busy="creating" @close="showCreateModal = false">
      <div class="skills-create-form">
        <label class="field">
          <span>{{ t('skills.fieldName') }}</span>
          <input v-model="createForm.name" type="text" class="mono" placeholder="my-audit-skill" />
        </label>
        <label class="field">
          <span>{{ t('skills.fieldDescription') }}</span>
          <input v-model="createForm.description" type="text" :placeholder="t('skills.descriptionPlaceholder')" />
        </label>
        <label class="field">
          <span>{{ t('skills.fieldKeywords') }}</span>
          <textarea v-model="createForm.keywords" rows="2" class="mono" :placeholder="t('skills.keywordsPlaceholder')"></textarea>
        </label>
        <label class="field">
          <span>{{ t('skills.fieldBody') }}</span>
          <textarea v-model="createForm.body" rows="7" class="mono"></textarea>
        </label>
      </div>
      <template #footer>
        <div class="row-gap-sm">
          <button type="button" class="ghost" @click="showCreateModal = false">{{ t('common.cancel') }}</button>
          <button type="button" class="primary" :disabled="creating" @click="submitCreateSkill">{{ t('skills.create') }}</button>
        </div>
      </template>
    </WorkbenchModal>

    <SkillMarketplaceModal
      :open="showMarketModal"
      @close="showMarketModal = false"
      @installed="onMarketInstalled"
    />
  </div>
</template>

<style scoped>
.skills-page { display: flex; flex-direction: column; height: 100%; min-height: 0; overflow: hidden; }
.skills-head-left { display: flex; align-items: center; gap: 10px; min-width: 0; }
.skills-count-pill {
  font-size: 11px; padding: 2px 8px; border-radius: 999px;
  border: 1px solid var(--border); color: var(--muted); background: var(--panel-2);
}
.sr-only-input { display: none; }

.skills-shell {
  flex: 1 1 auto; min-height: 0;
  display: grid; grid-template-columns: minmax(250px, 310px) minmax(0, 1fr);
  border: 1px solid var(--border); border-radius: 12px;
  overflow: hidden; background: var(--card-bg);
}

.skills-rail {
  display: flex; flex-direction: column; min-height: 0;
  border-right: 1px solid var(--border); background: var(--panel);
}
.skills-rail-head { display: flex; flex-direction: column; gap: 8px; padding: 12px; border-bottom: 1px solid var(--border); }
.skills-search { height: 32px; font-size: 12px; padding: 0 10px; border-radius: 8px; }
.skills-filter-row { display: flex; flex-wrap: wrap; gap: 4px; }
.skills-filter-chip {
  display: inline-flex; align-items: center; gap: 4px; height: 24px; padding: 0 8px;
  border-radius: 6px; border: 1px solid var(--border); background: transparent;
  color: var(--muted); font-size: 11px; cursor: pointer;
}
.skills-filter-chip.active {
  background: color-mix(in srgb, var(--accent) 14%, transparent);
  border-color: color-mix(in srgb, var(--accent) 42%, var(--border));
  color: var(--accent); font-weight: 600;
}

.skills-list { flex: 1 1 auto; min-height: 0; overflow-y: auto; padding: 6px; display: flex; flex-direction: column; gap: 2px; }
.skills-list-empty { padding: 36px 16px; text-align: center; color: var(--muted); font-size: 12px; }
.skills-load-more { display: flex; justify-content: center; padding: 8px 0 4px; }
.skill-row {
  display: flex; align-items: center; gap: 8px; padding: 9px 10px;
  border-radius: 8px; cursor: pointer; border: 1px solid transparent;
}
.skill-row:hover { background: var(--panel-hover); }
.skill-row.active {
  background: color-mix(in srgb, var(--accent) 12%, transparent);
  border-color: color-mix(in srgb, var(--accent) 32%, transparent);
}
.skill-row.disabled { opacity: 0.56; }
.skill-row-main { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.skill-row-title { display: flex; align-items: center; gap: 5px; min-width: 0; flex-wrap: wrap; }
.skill-name { font-size: 12.5px; font-weight: 600; color: var(--fg-strong); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.skill-row-desc { font-size: 11px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.skill-row-toggle { flex: 0 0 auto; }

.skill-badge {
  font-size: 10px; font-weight: 600; padding: 1px 6px; border-radius: 999px;
  border: 1px solid var(--border); color: var(--muted); background: var(--panel-2); white-space: nowrap;
}
.skill-badge.tone-override { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 38%, var(--border)); background: color-mix(in srgb, var(--warn) 10%, transparent); }
.skill-badge.tone-custom { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 38%, var(--border)); background: color-mix(in srgb, var(--accent) 10%, transparent); }
.skill-badge.tone-script { color: #d97706; border-color: rgba(217, 119, 6, 0.35); background: rgba(217, 119, 6, 0.1); }
.skill-badge.tone-ref { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 35%, var(--border)); background: color-mix(in srgb, var(--ok) 10%, transparent); }

.skills-detail { display: flex; flex-direction: column; min-width: 0; min-height: 0; overflow: hidden; }
.skills-detail-empty { flex: 1 1 auto; display: flex; align-items: center; justify-content: center; color: var(--muted); font-size: 13px; padding: 32px; text-align: center; }

.skills-detail-head {
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  padding: 12px 16px; border-bottom: 1px solid var(--border); flex: 0 0 auto;
}
.skills-detail-title { display: flex; align-items: center; gap: 8px; min-width: 0; }
.skills-detail-title h2 { margin: 0; font-size: 15px; font-weight: 650; color: var(--fg-strong); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.skills-detail-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.skills-line-pill { font-size: 11px; padding: 2px 7px; border-radius: 6px; color: var(--muted); background: var(--panel-2); }
.skills-line-pill.warn { color: var(--warn); }
.skills-line-pill.over { color: var(--err); font-weight: 700; }

.skills-subtabs {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 0 16px; border-bottom: 1px solid var(--border); flex: 0 0 auto;
}
.skills-tabs-left { display: flex; gap: 4px; }
.skills-tabs-left button {
  display: inline-flex; align-items: center; gap: 5px; height: 36px; padding: 0 10px;
  border: 0; border-bottom: 2px solid transparent; border-radius: 0; background: transparent;
  color: var(--muted); font-size: 12px; font-weight: 600; cursor: pointer;
}
.skills-tabs-left button.active { color: var(--fg-strong); border-bottom-color: var(--accent); }
.tab-count { font-size: 10.5px; color: var(--muted); background: var(--panel-2); padding: 1px 5px; border-radius: 999px; }

.skills-mode-switch { display: inline-flex; border: 1px solid var(--border); border-radius: 7px; overflow: hidden; }
.skills-mode-switch button {
  height: 24px; padding: 0 9px; border: 0; border-radius: 0; background: transparent;
  color: var(--muted); font-size: 11px; cursor: pointer;
}
.skills-mode-switch button.active { background: var(--panel-2); color: var(--fg-strong); font-weight: 600; }

.skills-editor-pane {
  flex: 1 1 auto; min-height: 0; overflow-y: auto;
  padding: 14px 16px; display: flex; flex-direction: column; gap: 12px;
}
.skills-note-bar {
  font-size: 11.5px; color: var(--muted); padding: 7px 10px;
  border: 1px solid var(--border); border-radius: 8px; background: var(--panel);
}
.skills-meta-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 12px; flex: 0 0 auto; }
.skills-meta-grid .span-2 { grid-column: 1 / -1; }
.skills-switches { display: flex; flex-direction: column; justify-content: center; gap: 6px; padding-top: 14px; }
.inline-switch { display: inline-flex !important; align-items: center; gap: 7px; margin: 0 !important; font-size: 12px !important; color: var(--fg) !important; cursor: pointer; }
.inline-switch input[type="checkbox"] { width: auto !important; }
.skills-body-field { flex: 1 1 auto; min-height: 260px; display: flex; flex-direction: column; }
.skills-code-area {
  flex: 1 1 auto; width: 100%; min-height: 260px; resize: none;
  font-size: 12.5px; line-height: 1.55; padding: 12px;
  border: 1px solid var(--border); border-radius: 9px;
  background-color: var(--input-bg); color: var(--fg);
}
.skills-raw-area { min-height: 420px; }

.skills-files-pane { flex: 1 1 auto; min-height: 0; display: grid; grid-template-columns: 230px minmax(0, 1fr); overflow: hidden; }
.skills-file-tree { border-right: 1px solid var(--border); overflow-y: auto; padding: 10px; display: flex; flex-direction: column; gap: 10px; background: var(--panel); }
.skills-file-tree-head { display: flex; align-items: center; justify-content: space-between; font-size: 11.5px; font-weight: 600; color: var(--muted); }
.skills-new-file-box { display: flex; flex-direction: column; gap: 6px; padding: 8px; border: 1px solid var(--border); border-radius: 8px; background: var(--card-bg); }
.skills-new-file-row { display: flex; flex-direction: column; gap: 6px; }
.bucket-select { height: 28px; padding: 0 28px 0 8px; font-size: 11.5px; background-color: var(--input-bg); }
.skills-new-file-actions { display: flex; justify-content: flex-end; gap: 6px; }
.skills-bucket { display: flex; flex-direction: column; gap: 3px; }
.skills-bucket-label { display: flex; justify-content: space-between; font-size: 10.5px; font-weight: 700; color: var(--muted-2); text-transform: uppercase; letter-spacing: 0.04em; padding: 2px 4px; }
.skills-bucket-empty { font-size: 11px; color: var(--muted-2); padding: 2px 6px; }
.skills-file-item {
  display: block; width: 100%; text-align: left; padding: 5px 8px; border-radius: 6px;
  border: 0; background: transparent; color: var(--fg); font-size: 11.5px; cursor: pointer;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.skills-file-item:hover { background: var(--panel-hover); }
.skills-file-item.active { background: color-mix(in srgb, var(--accent) 14%, transparent); color: var(--accent); font-weight: 600; }

.skills-file-editor { display: flex; flex-direction: column; min-width: 0; min-height: 0; padding: 12px 14px; gap: 10px; overflow: hidden; }
.skills-file-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--fg-strong); flex: 0 0 auto; }
.skills-script-warn {
  font-size: 11.5px; color: var(--warn); padding: 7px 10px; border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--warn) 35%, var(--border));
  background: color-mix(in srgb, var(--warn) 10%, transparent);
}
.skills-file-area { min-height: 220px; }

.skills-preview-pane { flex: 1 1 auto; min-height: 0; overflow-y: auto; padding: 16px 20px; display: flex; flex-direction: column; gap: 14px; }
.skills-preview-meta { display: flex; flex-direction: column; gap: 8px; padding-bottom: 12px; border-bottom: 1px solid var(--border); }
.skills-preview-desc { margin: 0; font-size: 13px; color: var(--fg); }
.skills-tag-list { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; }
.skills-tag-label { font-size: 11px; color: var(--muted); }
.skills-meta-chip { font-size: 10.5px; padding: 2px 6px; border-radius: 5px; background: var(--panel-2); border: 1px solid var(--border); color: var(--fg); }

.skills-create-form { display: flex; flex-direction: column; gap: 12px; min-width: min(520px, 80vw); }
.row-gap-xs { display: inline-flex; align-items: center; gap: 6px; }

@media (max-width: 860px) {
  .skills-shell { grid-template-columns: 1fr; grid-template-rows: 220px minmax(0, 1fr); }
  .skills-rail { border-right: 0; border-bottom: 1px solid var(--border); }
  .skills-meta-grid { grid-template-columns: 1fr; }
  .skills-files-pane { grid-template-columns: 1fr; grid-template-rows: 180px minmax(0, 1fr); }
  .skills-file-tree { border-right: 0; border-bottom: 1px solid var(--border); }
}
</style>
