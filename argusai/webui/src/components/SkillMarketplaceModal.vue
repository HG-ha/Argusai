<script setup>
import { computed, ref, watch } from 'vue'
import { api } from '../api.js'
import { t } from '../i18n.js'
import { showToast } from '../state.js'
import { useConfirm } from '../composables/useConfirm.js'
import MarkdownText from './assistant/MarkdownText.vue'
import WorkbenchModal from './workbench/WorkbenchModal.vue'

const props = defineProps({
  open: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'installed'])

const confirmDialog = useConfirm()

const LIST_CHUNK = 25
const SKILLS_SH_INITIAL_LIMIT = 40
const SKILLS_SH_MAX_LIMIT = 100

const source = ref('skills_sh') // 'skills_sh' | 'github'
const query = ref('')
const effectiveQuery = ref('security')
const currentLimit = ref(SKILLS_SH_INITIAL_LIMIT)
const items = ref([])
const topics = ref(['security', 'audit', 'pentest', 'reverse', 'cloud', 'code-review', 'web', 'testing', 'python'])
const curatedRepos = ref([])
const visibleCount = ref(LIST_CHUNK)
const loading = ref(false)
const loadingMore = ref(false)
const error = ref('')
const listEl = ref(null)
const listTruncated = ref(false)

const selectedKey = ref('')
const preview = ref(null)
const previewLoading = ref(false)
const previewError = ref('')
const previewMode = ref('rendered') // 'rendered' | 'raw'
const installing = ref(false)

const visibleItems = computed(() => items.value.slice(0, visibleCount.value))
const hasMoreClient = computed(() => items.value.length > visibleItems.value.length)
const canExpandRemote = computed(() => (
  source.value === 'skills_sh'
  && currentLimit.value < SKILLS_SH_MAX_LIMIT
  && items.value.length >= currentLimit.value
))
const hasMore = computed(() => hasMoreClient.value || canExpandRemote.value)

function entryKey(item) {
  return `${item.source}:${item.repo}:${item.skill_path || item.skill_id}`
}

function formatInstalls(value) {
  const n = Number(value || 0)
  if (n <= 0) return ''
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M`
  if (n >= 1000) return `${(n / 1000).toFixed(n >= 100000 ? 0 : 1)}k`
  return n.toLocaleString()
}

function installedLabel(src) {
  if (src === 'override') return t('skills.sourceOverride')
  if (src === 'custom') return t('skills.sourceCustom')
  if (src === 'builtin') return t('skills.sourceBuiltin')
  return ''
}

function selectSource(next) {
  if (source.value === next) return
  source.value = next
  error.value = ''
  preview.value = null
  previewError.value = ''
  selectedKey.value = ''
  items.value = []
  visibleCount.value = LIST_CHUNK
  if (next === 'github') {
    query.value = curatedRepos.value[0]?.repo || 'cloudflare/security-audit-skill'
  } else {
    query.value = ''
  }
  void runSearch({ resetLimit: true, autoPreviewFirst: true })
}

function applyTopic(topic) {
  source.value = 'skills_sh'
  query.value = topic
  void runSearch({ resetLimit: true, autoPreviewFirst: true })
}

function applyRepo(repo) {
  source.value = 'github'
  query.value = repo
  void runSearch({ resetLimit: true, autoPreviewFirst: true })
}

async function runSearch({ resetLimit = true, autoPreviewFirst = false, append = false } = {}) {
  if (append) {
    loadingMore.value = true
  } else {
    loading.value = true
    error.value = ''
    if (resetLimit) currentLimit.value = SKILLS_SH_INITIAL_LIMIT
  }
  try {
    const reqLimit = source.value === 'skills_sh' ? currentLimit.value : 100
    const res = await api.searchSkillMarketplace(source.value, query.value.trim(), reqLimit)
    if (!res?.ok) throw new Error(res?.error || t('skills.marketSearchFailed'))
    items.value = Array.isArray(res.skills) ? res.skills : []
    effectiveQuery.value = res.effective_query || query.value.trim() || 'security'
    listTruncated.value = Boolean(res.truncated)
    if (Array.isArray(res.topics) && res.topics.length) topics.value = res.topics
    if (Array.isArray(res.curated_repos) && res.curated_repos.length) curatedRepos.value = res.curated_repos
    if (!append) {
      visibleCount.value = LIST_CHUNK
      if (listEl.value) listEl.value.scrollTop = 0
      if (autoPreviewFirst && items.value.length) {
        await openPreview(items.value[0])
      } else if (!items.value.length) {
        preview.value = null
        selectedKey.value = ''
      }
    }
  } catch (err) {
    error.value = err?.message || String(err)
    if (!append) items.value = []
  } finally {
    loading.value = false
    loadingMore.value = false
  }
}

async function loadMore() {
  if (loading.value || loadingMore.value) return
  if (hasMoreClient.value) {
    visibleCount.value = Math.min(items.value.length, visibleCount.value + LIST_CHUNK)
    return
  }
  if (canExpandRemote.value) {
    currentLimit.value = SKILLS_SH_MAX_LIMIT
    visibleCount.value += LIST_CHUNK
    await runSearch({ resetLimit: false, append: true })
  }
}

function onListScroll(ev) {
  const el = ev.target
  if (!el || !hasMore.value || loadingMore.value || loading.value) return
  if (el.scrollTop + el.clientHeight >= el.scrollHeight - 96) {
    void loadMore()
  }
}

async function openPreview(item) {
  if (!item) return
  selectedKey.value = entryKey(item)
  previewLoading.value = true
  previewError.value = ''
  preview.value = null
  previewMode.value = 'rendered'
  try {
    const res = await api.previewMarketplaceSkill(
      item.source,
      item.repo,
      item.skill_id,
      item.skill_path || '',
    )
    if (!res?.ok) throw new Error(res?.error || t('skills.marketPreviewFailed'))
    preview.value = res
  } catch (err) {
    previewError.value = err?.message || String(err)
  } finally {
    previewLoading.value = false
  }
}

async function installSelected() {
  const p = preview.value
  if (!p || installing.value) return
  if (p.validation_error) {
    showToast(p.validation_error, 'error')
    return
  }
  if (p.installed_source) {
    const ok = await confirmDialog({
      title: t('skills.marketOverwriteTitle'),
      content: t('skills.marketOverwriteConfirm', { name: p.name }),
      positiveText: t('skills.marketReinstall'),
      negativeText: t('common.cancel'),
      type: 'warning',
    })
    if (!ok) return
  }
  installing.value = true
  try {
    const res = await api.installMarketplaceSkill(
      p.source,
      p.repo,
      p.skill_id,
      p.skill_path || '',
      true,
    )
    if (!res?.ok || !res.skill) throw new Error(res?.error || t('skills.marketInstallFailed'))
    const skill = res.skill
    p.installed_source = skill.source || 'custom'
    for (const row of items.value) {
      if (row.repo === p.repo && row.skill_id === p.skill_id) {
        row.installed_source = p.installed_source
      }
    }
    emit('installed', skill)
  } catch (err) {
    showToast(err?.message || String(err), 'error')
  } finally {
    installing.value = false
  }
}

function openExternal(url) {
  if (url) api.openExternalUrl(url)
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen && !items.value.length && !loading.value) {
      void runSearch({ resetLimit: true, autoPreviewFirst: true })
    }
  },
)
</script>

<template>
  <WorkbenchModal
    :open="open"
    :title="t('skills.marketTitle')"
    :description="t('skills.marketSubtitle')"
    size="xl"
    :busy="installing"
    @close="emit('close')"
  >
    <div class="market-body">
      <div class="market-top">
        <div class="market-source-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            class="market-source-tab"
            :class="{ active: source === 'skills_sh' }"
            :aria-selected="source === 'skills_sh'"
            @click="selectSource('skills_sh')"
          >
            <strong>skills.sh</strong>
            <span>{{ t('skills.marketSourceIndex') }}</span>
          </button>
          <button
            type="button"
            role="tab"
            class="market-source-tab"
            :class="{ active: source === 'github' }"
            :aria-selected="source === 'github'"
            @click="selectSource('github')"
          >
            <strong>GitHub</strong>
            <span>{{ t('skills.marketSourceGithub') }}</span>
          </button>
        </div>

        <form class="market-search-row" @submit.prevent="runSearch({ resetLimit: true, autoPreviewFirst: true })">
          <input
            v-model="query"
            type="search"
            class="market-search-input"
            :placeholder="source === 'skills_sh' ? t('skills.marketSearchIndexPlaceholder') : t('skills.marketSearchGithubPlaceholder')"
          />
          <button type="submit" class="primary sm" :disabled="loading">
            {{ loading ? t('skills.marketSearching') : t('skills.marketSearch') }}
          </button>
        </form>

        <div v-if="source === 'skills_sh'" class="market-chips">
          <button
            v-for="topic in topics"
            :key="topic"
            type="button"
            class="market-chip mono"
            :class="{ active: effectiveQuery.toLowerCase() === topic.toLowerCase() }"
            @click="applyTopic(topic)"
          >
            {{ topic }}
          </button>
        </div>
        <div v-else class="market-chips">
          <button
            v-for="entry in curatedRepos"
            :key="entry.repo"
            type="button"
            class="market-chip mono"
            :class="{ active: query.trim().toLowerCase() === entry.repo.toLowerCase() }"
            :title="entry.hint"
            @click="applyRepo(entry.repo)"
          >
            {{ entry.repo }}
          </button>
        </div>
      </div>

      <div class="market-split">
        <div ref="listEl" class="market-list" @scroll="onListScroll">
          <div v-if="error" class="market-state err">
            <span>{{ error }}</span>
            <button type="button" class="ghost sm" @click="runSearch({ resetLimit: false })">{{ t('common.retry') }}</button>
          </div>
          <div v-else-if="loading && !items.length" class="market-state">
            {{ t('common.loading') }}
          </div>
          <div v-else-if="!items.length" class="market-state">
            {{ t('skills.marketEmpty') }}
          </div>
          <template v-else>
            <button
              v-for="item in visibleItems"
              :key="entryKey(item)"
              type="button"
              class="market-row"
              :class="{ active: selectedKey === entryKey(item) }"
              @click="openPreview(item)"
            >
              <div class="market-row-head">
                <span class="market-row-name">{{ item.name }}</span>
                <span v-if="item.installed_source" class="skill-badge tone-ok">{{ installedLabel(item.installed_source) }}</span>
                <span v-if="item.has_scripts" class="skill-badge tone-script">{{ t('skills.badgeScripts') }}</span>
                <span v-else-if="item.has_resources" class="skill-badge tone-ref">{{ t('skills.badgeResources') }}</span>
              </div>
              <div class="market-row-meta mono">
                <span class="market-row-repo">{{ item.repo }}</span>
                <span v-if="item.installs" class="market-row-installs">{{ formatInstalls(item.installs) }}</span>
              </div>
              <div v-if="item.skill_path" class="market-row-path mono">{{ item.skill_path }}</div>
            </button>

            <div v-if="hasMore || loadingMore" class="market-load-more">
              <button type="button" class="ghost sm" :disabled="loadingMore" @click="loadMore">
                {{ loadingMore ? t('common.loading') : t('skills.loadMoreCount', { shown: visibleItems.length, total: canExpandRemote ? `${items.length}+` : items.length }) }}
              </button>
            </div>
            <div v-else class="market-list-foot mono">
              {{ items.length }}{{ listTruncated ? '+' : '' }}
            </div>
          </template>
        </div>

        <div class="market-preview">
          <div v-if="previewLoading" class="market-state">{{ t('common.loading') }}</div>
          <div v-else-if="previewError" class="market-state err">{{ previewError }}</div>
          <div v-else-if="!preview" class="market-state">{{ t('skills.marketSelectPrompt') }}</div>
          <template v-else>
            <div class="market-preview-head">
              <div class="market-preview-title">
                <h3>{{ preview.name }}</h3>
                <span v-if="preview.installed_source" class="skill-badge tone-ok">{{ installedLabel(preview.installed_source) }}</span>
                <span class="market-line-pill mono">{{ preview.line_count }} lines</span>
              </div>
              <div class="market-preview-actions">
                <button
                  v-if="preview.github_url"
                  type="button"
                  class="ghost sm"
                  @click="openExternal(preview.github_url)"
                >
                  GitHub
                </button>
                <button
                  type="button"
                  class="primary sm"
                  :disabled="installing || Boolean(preview.validation_error)"
                  @click="installSelected"
                >
                  {{ installing
                    ? t('skills.marketInstalling')
                    : (preview.installed_source ? t('skills.marketReinstall') : t('skills.marketInstall')) }}
                </button>
              </div>
            </div>

            <div class="market-preview-sub mono">
              <span>{{ preview.repo }}</span>
              <span>·</span>
              <span>{{ preview.skill_path }}</span>
            </div>

            <div v-if="preview.validation_error" class="market-warn err">
              {{ preview.validation_error }}
            </div>
            <div v-if="preview.has_scripts" class="market-warn">
              {{ t('skills.scriptTrustWarning') }}
            </div>

            <div class="market-resource-summary">
              <span class="market-res-pill mono">scripts/: {{ preview.scripts?.length || 0 }}</span>
              <span class="market-res-pill mono">references/: {{ preview.references?.length || 0 }}</span>
              <span class="market-res-pill mono">assets/: {{ preview.assets?.length || 0 }}</span>
              <div class="market-preview-mode">
                <button type="button" :class="{ active: previewMode === 'rendered' }" @click="previewMode = 'rendered'">
                  {{ t('skills.tabPreview') }}
                </button>
                <button type="button" :class="{ active: previewMode === 'raw' }" @click="previewMode = 'raw'">
                  {{ t('skills.modeRaw') }}
                </button>
              </div>
            </div>

            <div class="market-preview-content">
              <template v-if="previewMode === 'rendered'">
                <p v-if="preview.description" class="market-preview-desc">{{ preview.description }}</p>
                <MarkdownText :text="preview.body" />
              </template>
              <pre v-else class="market-raw-pre mono">{{ preview.raw }}</pre>
            </div>
          </template>
        </div>
      </div>
    </div>
  </WorkbenchModal>
</template>

<style scoped>
.market-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: min(68vh, 640px);
  min-height: 400px;
}

.market-top {
  display: flex;
  flex-direction: column;
  gap: 9px;
  flex: 0 0 auto;
}

.market-source-tabs {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.market-source-tab {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 8px 12px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--panel);
  color: var(--muted);
  cursor: pointer;
  text-align: left;
}
.market-source-tab strong { font-size: 12.5px; color: var(--fg-strong); }
.market-source-tab span { font-size: 11px; color: var(--muted); }
.market-source-tab.active {
  border-color: color-mix(in srgb, var(--accent) 48%, var(--border));
  background: color-mix(in srgb, var(--accent) 10%, var(--panel));
}

.market-search-row { display: flex; gap: 8px; }
.market-search-input { flex: 1 1 auto; height: 32px; font-size: 12px; padding: 0 10px; border-radius: 8px; }

.market-chips { display: flex; flex-wrap: wrap; gap: 5px; }
.market-chip {
  height: 22px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: transparent;
  color: var(--muted);
  font-size: 11px;
  cursor: pointer;
}
.market-chip:hover { background: var(--panel-hover); color: var(--fg-strong); }
.market-chip.active {
  color: var(--accent);
  border-color: color-mix(in srgb, var(--accent) 42%, var(--border));
  background: color-mix(in srgb, var(--accent) 12%, transparent);
}

.market-split {
  flex: 1 1 auto;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(240px, 310px) minmax(0, 1fr);
  border: 1px solid var(--border);
  border-radius: 10px;
  overflow: hidden;
  background: var(--card-bg);
}

.market-list {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 6px;
  overflow-y: auto;
  min-height: 0;
  border-right: 1px solid var(--border);
  background: var(--panel);
}

.market-row {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.market-row:hover { background: var(--panel-hover); }
.market-row.active {
  background: color-mix(in srgb, var(--accent) 12%, transparent);
  border-color: color-mix(in srgb, var(--accent) 34%, transparent);
}
.market-row-head { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; min-width: 0; }
.market-row-name { font-size: 12.5px; font-weight: 600; color: var(--fg-strong); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.market-row-meta { display: flex; align-items: center; justify-content: space-between; gap: 6px; font-size: 10.5px; color: var(--muted); }
.market-row-repo { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.market-row-installs { flex: 0 0 auto; color: var(--muted-2); }
.market-row-path { font-size: 10px; color: var(--muted-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.market-load-more { display: flex; justify-content: center; padding: 8px 0 4px; }
.market-list-foot { text-align: center; font-size: 10.5px; color: var(--muted-2); padding: 6px 0; }

.market-preview {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.market-preview-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.market-preview-title { display: flex; align-items: center; gap: 7px; min-width: 0; }
.market-preview-title h3 { margin: 0; font-size: 14px; font-weight: 650; color: var(--fg-strong); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.market-preview-actions { display: inline-flex; align-items: center; gap: 6px; }
.market-line-pill { font-size: 10.5px; color: var(--muted); background: var(--panel-2); padding: 2px 6px; border-radius: 6px; }
.market-preview-sub { display: flex; flex-wrap: wrap; gap: 5px; font-size: 11px; color: var(--muted); }

.market-warn {
  font-size: 11.5px;
  color: var(--warn);
  padding: 7px 10px;
  border-radius: 8px;
  border: 1px solid color-mix(in srgb, var(--warn) 36%, var(--border));
  background: color-mix(in srgb, var(--warn) 10%, transparent);
}
.market-warn.err {
  color: var(--err);
  border-color: color-mix(in srgb, var(--err) 36%, var(--border));
  background: color-mix(in srgb, var(--err) 10%, transparent);
}

.market-resource-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
}
.market-res-pill { font-size: 10.5px; color: var(--muted); padding: 2px 7px; border-radius: 6px; border: 1px solid var(--border); background: var(--panel-2); }
.market-preview-mode { margin-left: auto; display: inline-flex; border: 1px solid var(--border); border-radius: 6px; overflow: hidden; }
.market-preview-mode button { height: 22px; padding: 0 8px; border: 0; background: transparent; color: var(--muted); font-size: 11px; cursor: pointer; }
.market-preview-mode button.active { background: var(--panel-2); color: var(--fg-strong); font-weight: 600; }

.market-preview-content { flex: 1 1 auto; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
.market-preview-desc { margin: 0; font-size: 12.5px; color: var(--fg); }
.market-raw-pre {
  margin: 0;
  padding: 10px;
  font-size: 11.5px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--input-bg);
  color: var(--fg);
}

.market-state {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 24px 16px;
  text-align: center;
  font-size: 12px;
  color: var(--muted);
}
.market-state.err { color: var(--err); }

.skill-badge {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid var(--border);
  color: var(--muted);
  background: var(--panel-2);
  white-space: nowrap;
}
.skill-badge.tone-ok { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 35%, var(--border)); background: color-mix(in srgb, var(--ok) 10%, transparent); }
.skill-badge.tone-script { color: #d97706; border-color: rgba(217, 119, 6, 0.35); background: rgba(217, 119, 6, 0.1); }
.skill-badge.tone-ref { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 35%, var(--border)); background: color-mix(in srgb, var(--ok) 10%, transparent); }

@media (max-width: 820px) {
  .market-split { grid-template-columns: 1fr; grid-template-rows: 220px minmax(0, 1fr); }
  .market-list { border-right: 0; border-bottom: 1px solid var(--border); }
}
</style>
