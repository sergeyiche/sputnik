<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, ApiError } from '../api'
import { formatDate, formatSize } from '../format'
import type { DocumentItem, IngestState } from '../types'

const POLL_INTERVAL_MS = 1500

interface EditorState {
  name: string
  sourceFile: string | null
  editing: boolean
  loaded: boolean
}

const documents = ref<DocumentItem[]>([])
const chunkCount = ref(0)
const ingest = ref<IngestState | null>(null)
const loading = ref(false)
const error = ref<string | null>(null)
const success = ref<string | null>(null)
const busy = ref<string | null>(null)
const editor = ref<EditorState | null>(null)
const draft = ref('')
const original = ref('')
const editorError = ref<string | null>(null)
const saving = ref(false)
const textarea = ref<HTMLTextAreaElement | null>(null)
let pollTimer: ReturnType<typeof setTimeout> | undefined
let contentRequest = 0

const PHASE_LABELS: Record<string, string> = {
  preparing: 'Чтение и разбиение документов…',
  embedding: 'Векторизация фрагментов…',
  swapping: 'Подключение новой базы…',
}

const running = computed(() => ingest.value?.status === 'running')
const notIndexed = computed(() => documents.value.filter((d) => !d.in_index).length)
const progress = computed(() => {
  const state = ingest.value
  if (!state?.chunks_total) return 0
  return Math.round((state.chunks_done / state.chunks_total) * 100)
})

function messageOf(e: unknown): string {
  return e instanceof ApiError ? e.message : 'Неизвестная ошибка'
}

function notify(kind: 'error' | 'success', message: string) {
  error.value = kind === 'error' ? message : null
  success.value = kind === 'success' ? message : null
}

async function loadDocuments() {
  loading.value = true
  try {
    const data = await api.documents()
    documents.value = data.items
    chunkCount.value = data.chunk_count
  } catch (e) {
    notify('error', messageOf(e))
  } finally {
    loading.value = false
  }
}

async function poll() {
  clearTimeout(pollTimer)
  try {
    const wasRunning = running.value
    ingest.value = await api.ingestState()
    if (running.value) {
      pollTimer = setTimeout(poll, POLL_INTERVAL_MS)
    } else if (wasRunning) {
      await loadDocuments()
    }
  } catch (e) {
    error.value = messageOf(e)
  }
}

async function startImport() {
  const warning =
    'Запустить полный импорт?\n\nИндекс будет пересобран из всех файлов вкладки «Импорт». ' +
    'Ассистент продолжит отвечать по текущей базе, пока новая не будет готова.'
  if (!confirm(warning)) return
  error.value = null
  success.value = null
  try {
    ingest.value = await api.startIngest()
    pollTimer = setTimeout(poll, POLL_INTERVAL_MS)
  } catch (e) {
    error.value = messageOf(e)
    await poll()
  }
}

async function openDocument(doc: DocumentItem, editing: boolean) {
  const request = ++contentRequest
  editor.value = { name: doc.name, sourceFile: doc.source_file, editing, loaded: false }
  draft.value = ''
  original.value = ''
  editorError.value = null
  try {
    const content = await api.document(doc.name)
    if (request !== contentRequest || !editor.value) return
    draft.value = content.content
    original.value = content.content
    editor.value.loaded = true
    if (editor.value.editing) {
      await nextTick()
      textarea.value?.focus()
    }
  } catch (e) {
    if (request !== contentRequest) return
    editorError.value = messageOf(e)
  }
}

async function beginEditing() {
  if (!editor.value?.loaded || saving.value) return
  editor.value.editing = true
  await nextTick()
  textarea.value?.focus()
}

function closeEditor() {
  if (saving.value) return
  contentRequest += 1
  editor.value = null
  editorError.value = null
  draft.value = ''
  original.value = ''
}

async function saveDocument() {
  const state = editor.value
  if (!state?.loaded || !state.editing || saving.value) return
  const changed = draft.value !== original.value
  const name = state.name
  saving.value = true
  editorError.value = null
  try {
    if (changed) await api.saveDocument(name, draft.value)
    saving.value = false
    closeEditor()
    notify(
      'success',
      changed
        ? `Документ «${name}» сохранён. Изменения появятся в ответах после импорта.`
        : `Документ «${name}» не изменён.`,
    )
    if (changed) await loadDocuments()
  } catch (e) {
    editorError.value = messageOf(e)
  } finally {
    saving.value = false
  }
}

async function removeDocument(doc: DocumentItem) {
  const sourceNote = doc.source_file
    ? `\nИсходный файл «${doc.source_file}» останется — его можно сконвертировать заново.`
    : ''
  const warning =
    `Удалить документ «${doc.name}»?${sourceNote}\n` +
    'Из ответов ассистента он исчезнет после следующего импорта.'
  if (!confirm(warning)) return
  busy.value = doc.name
  error.value = null
  success.value = null
  try {
    const result = await api.deleteDocument(doc.name)
    notify(
      'success',
      `Удалено: ${result.deleted.join(', ')}. Изменения появятся после импорта.`,
    )
    await loadDocuments()
  } catch (e) {
    notify('error', messageOf(e))
  } finally {
    busy.value = null
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && editor.value && !saving.value) closeEditor()
}

watch(editor, (value) => {
  document.body.style.overflow = value ? 'hidden' : ''
})

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  await Promise.all([loadDocuments(), poll()])
})

onBeforeUnmount(() => {
  clearTimeout(pollTimer)
  contentRequest += 1
  window.removeEventListener('keydown', onKeydown)
  document.body.style.overflow = ''
})
</script>

<template>
  <section class="card">
    <div class="toolbar">
      <button class="btn btn--primary" type="button" :disabled="running" @click="startImport">
        <span v-if="running" class="spinner" />
        {{ running ? 'Импорт выполняется…' : 'Импорт' }}
      </button>
      <span class="toolbar__hint">
        Документов: {{ documents.length }} · фрагментов в индексе: {{ chunkCount }}
        <template v-if="notIndexed"> · не в базе: {{ notIndexed }}</template>
      </span>
    </div>

    <div v-if="running && ingest" class="notice notice--info">
      {{ PHASE_LABELS[ingest.phase ?? ''] ?? 'Импорт…' }}
      <template v-if="ingest.chunks_total">{{ ingest.chunks_done }} из {{ ingest.chunks_total }} ({{ progress }}%)</template>
      <div class="progress"><div class="progress__bar" :style="{ width: `${progress}%` }" /></div>
    </div>
    <p v-else-if="ingest?.status === 'succeeded'" class="notice notice--success">
      Последний импорт завершён {{ formatDate(ingest.finished_at) }}: {{ ingest.documents }} документов,
      {{ ingest.chunks_total }} фрагментов за {{ ingest.duration_seconds }} с.
    </p>
    <p v-else-if="ingest?.status === 'failed'" class="notice notice--error">
      Импорт {{ formatDate(ingest.finished_at) }} завершился ошибкой: {{ ingest.error }}. Текущая база не изменена.
    </p>
    <p v-if="error" class="notice notice--error" role="alert">{{ error }}</p>
    <p v-if="success" class="notice notice--success">{{ success }}</p>

    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Название файла</th>
            <th class="num">Размер</th>
            <th>Дата конвертации</th>
            <th>Есть в Базе знаний</th>
            <th class="actions">Действия</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="doc in documents" :key="doc.name">
            <td>
              {{ doc.name }}
              <span v-if="doc.source_file" class="sub">из {{ doc.source_file }}</span>
              <span v-else class="sub">создан вручную</span>
            </td>
            <td class="num">{{ formatSize(doc.size_bytes) }}</td>
            <td class="nowrap">
              {{ formatDate(doc.converted_at) }}
              <span v-if="!doc.converted_at" class="sub">изменён {{ formatDate(doc.modified_at) }}</span>
            </td>
            <td>
              <span class="badge" :class="doc.in_index ? 'badge--ok' : 'badge--no'">
                {{ doc.in_index ? 'Да' : 'Нет' }}
              </span>
            </td>
            <td class="actions">
              <button
                class="btn btn--small icon-btn"
                type="button"
                title="Просмотр"
                aria-label="Просмотр документа"
                @click="openDocument(doc, false)"
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" />
                  <circle cx="12" cy="12" r="3" />
                </svg>
              </button>
              <button
                class="btn btn--small icon-btn"
                type="button"
                title="Редактировать"
                aria-label="Редактировать документ"
                @click="openDocument(doc, true)"
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M12 20h9" />
                  <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
                </svg>
              </button>
              <button
                class="btn btn--small icon-btn icon-btn--danger"
                type="button"
                title="Удалить"
                aria-label="Удалить документ"
                :disabled="busy === doc.name"
                @click="removeDocument(doc)"
              >
                <span v-if="busy === doc.name" class="spinner" />
                <svg v-else viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M3 6h18" />
                  <path d="M8 6V4h8v2" />
                  <path d="M19 6l-1 14H6L5 6" />
                  <path d="M10 11v6M14 11v6" />
                </svg>
              </button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-if="!documents.length && !loading" class="empty">Нет сконвертированных документов</p>
    </div>
  </section>

  <Teleport to="body">
    <div v-if="editor" class="modal-backdrop" @click.self="closeEditor()">
      <div class="modal" role="dialog" aria-modal="true" aria-labelledby="document-modal-title">
        <header class="modal__head">
          <div class="modal__title">
            <span id="document-modal-title" class="modal__name">{{ editor.name }}</span>
            <span class="sub">
              {{ editor.editing ? 'Редактирование' : 'Просмотр' }}
              <template v-if="editor.sourceFile"> · источник: {{ editor.sourceFile }}</template>
            </span>
          </div>
          <button class="btn btn--small" type="button" :disabled="saving" @click="closeEditor">Отмена</button>
        </header>

        <div class="modal__body">
          <p v-if="!editor.loaded && !editorError" class="empty"><span class="spinner" /> Загрузка…</p>
          <p v-else-if="editorError" class="notice notice--error modal__error" role="alert">{{ editorError }}</p>
          <textarea
            v-else-if="editor.editing"
            ref="textarea"
            v-model="draft"
            class="modal__textarea"
            spellcheck="false"
            aria-label="Текст документа"
          />
          <pre v-else class="modal__pre">{{ draft }}</pre>
        </div>

        <footer class="modal__foot">
          <span class="modal__hint">
            {{ editor.editing ? 'Изменения появятся в ответах после импорта.' : 'Режим просмотра без изменений.' }}
          </span>
          <button
            v-if="editor.loaded && !editor.editing"
            class="btn"
            type="button"
            @click="beginEditing"
          >
            Редактировать
          </button>
          <button
            class="btn btn--primary"
            type="button"
            :disabled="!editor.editing || !editor.loaded || saving"
            @click="saveDocument"
          >
            <span v-if="saving" class="spinner" />
            Сохранить
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.progress {
  margin-top: 8px;
  height: 6px;
  border-radius: 999px;
  background: #fff;
  overflow: hidden;
}

.progress__bar {
  height: 100%;
  background: var(--brand);
  transition: width 0.4s ease;
}

.icon-btn {
  padding: 5px;
  line-height: 0;
  color: var(--muted);
}

.icon-btn--danger:hover:not(:disabled) {
  border-color: var(--danger);
  color: var(--danger);
}

.modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgb(15 23 42 / 45%);
}

.modal {
  display: flex;
  flex-direction: column;
  width: min(900px, 100%);
  height: min(720px, calc(100vh - 48px));
  overflow: hidden;
  background: #fff;
  border-radius: 12px;
  box-shadow: 0 24px 64px rgb(15 23 42 / 28%);
}

.modal__head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
}

.modal__title {
  flex: 1;
  min-width: 0;
}

.modal__name {
  display: block;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.modal__body {
  display: flex;
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.modal__body .empty {
  margin: auto;
}

.modal__error {
  margin: 16px;
}

.modal__textarea {
  width: 100%;
  min-height: 100%;
  padding: 16px;
  border: none;
  outline: none;
  resize: none;
  font-family: ui-monospace, 'SFMono-Regular', Menlo, Consolas, monospace;
  font-size: 0.9rem;
  line-height: 1.55;
  color: var(--text);
  background: #fff;
}

.modal__pre {
  width: 100%;
  margin: 0;
  padding: 16px;
  overflow: visible;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: ui-monospace, 'SFMono-Regular', Menlo, Consolas, monospace;
  font-size: 0.9rem;
  line-height: 1.55;
}

.modal__foot {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 16px;
  border-top: 1px solid var(--border);
}

.modal__hint {
  flex: 1;
  color: var(--muted);
  font-size: 0.85rem;
}

@media (max-width: 640px) {
  .modal-backdrop {
    padding: 12px;
  }

  .modal {
    height: calc(100vh - 24px);
  }

  .modal__foot {
    flex-wrap: wrap;
  }

  .modal__hint {
    flex-basis: 100%;
  }
}
</style>
