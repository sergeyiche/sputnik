<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { api, type SkillItem, type SkillMatch, type SkillWriteBody } from '../api'
import { adminRoute, navigate } from '../router'
import type { DocumentItem } from '../types'

type Mode = 'list' | 'create' | 'edit'

const items = ref<SkillItem[]>([])
const previewQ = ref('Какие побочные эффекты у леводопы?')
const matches = ref<SkillMatch[]>([])
const message = ref('')
const error = ref('')
const busy = ref(false)
const mode = ref<Mode>('list')
const editingId = ref<number | null>(null)
const documents = ref<DocumentItem[]>([])
const documentsLoading = ref(false)
const documentsLoaded = ref(false)
const documentsError = ref('')

const form = reactive({
  name: '',
  title: '',
  type: 'domain',
  activation: 'match',
  description: '',
  body: '',
  priority: 50,
  sticky_turns: 2,
  enabled: true,
  retrieval_boost: [] as string[],
  query_hints: '',
  examples: '',
  suggestions: '',
})

const formTitle = computed(() => (mode.value === 'create' ? 'Новый навык' : 'Редактирование навыка'))

const boostOptions = computed(() => {
  const byName = (left: { name: string }, right: { name: string }) => left.name.localeCompare(right.name, 'ru')
  const available = documents.value
    .map((document) => ({ name: document.name, inIndex: document.in_index, missing: false }))
    .sort(byName)
  const known = new Set(available.map((option) => option.name))
  const missing = form.retrieval_boost
    .filter((name) => !known.has(name))
    .map((name) => ({ name, inIndex: false, missing: true }))
    .sort(byName)
  return [...missing, ...available]
})

onMounted(async () => {
  if (await load()) applyRoute()
})

watch(
  () => adminRoute.skillName,
  () => {
    if (adminRoute.tab === 'skills') applyRoute()
  },
)

function linesOf(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
}

function joinLines(items: string[] | undefined): string {
  return (items ?? []).join('\n')
}

function suggestionsOf(item: SkillItem): string[] {
  const raw = item.config?.suggestions
  return Array.isArray(raw) ? raw.map((x) => String(x)).filter((x) => x.trim()) : []
}

function resetForm() {
  form.name = ''
  form.title = ''
  form.type = 'domain'
  form.activation = 'match'
  form.description = ''
  form.body = ''
  form.priority = 50
  form.sticky_turns = 2
  form.enabled = true
  form.retrieval_boost = []
  form.query_hints = ''
  form.examples = ''
  form.suggestions = ''
}

function fillForm(item: SkillItem) {
  form.name = item.name
  form.title = item.title
  form.type = item.type || 'domain'
  form.activation = item.activation || 'match'
  form.description = item.description
  form.body = item.body
  form.priority = item.priority
  form.sticky_turns = item.sticky_turns
  form.enabled = item.enabled
  form.retrieval_boost = [...item.retrieval_boost]
  form.query_hints = joinLines(item.query_hints)
  form.examples = joinLines(item.examples)
  form.suggestions = joinLines(suggestionsOf(item))
}

function toPayload(includeName: boolean): SkillWriteBody {
  const existing = editingId.value != null ? items.value.find((row) => row.id === editingId.value) : null
  const config: Record<string, unknown> = { ...(existing?.config ?? {}) }
  const suggestions = linesOf(form.suggestions)
  if (suggestions.length) config.suggestions = suggestions
  else delete config.suggestions
  const body: SkillWriteBody = {
    title: form.title.trim(),
    type: form.type,
    activation: form.activation,
    description: form.description.trim(),
    body: form.body.trim(),
    priority: Number(form.priority),
    sticky_turns: Number(form.sticky_turns),
    enabled: form.enabled,
    retrieval_boost: [...form.retrieval_boost],
    query_hints: linesOf(form.query_hints),
    examples: linesOf(form.examples),
    config,
  }
  if (includeName) body.name = form.name.trim().toLowerCase()
  return body
}

async function load(): Promise<boolean> {
  error.value = ''
  try {
    items.value = (await api.skills()).items
    return true
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось загрузить навыки'
    return false
  }
}

async function ensureDocuments() {
  if (documentsLoaded.value || documentsLoading.value) return
  documentsLoading.value = true
  documentsError.value = ''
  try {
    documents.value = (await api.documents()).items
    documentsLoaded.value = true
  } catch (exc) {
    documentsError.value = exc instanceof Error ? exc.message : 'Не удалось загрузить список файлов'
  } finally {
    documentsLoading.value = false
  }
}

function closeEditor() {
  mode.value = 'list'
  editingId.value = null
  resetForm()
}

function applyRoute() {
  const name = adminRoute.skillName
  if (!name) {
    if (mode.value !== 'list') closeEditor()
    return
  }
  if (mode.value === 'edit' && form.name === name) return

  const item = items.value.find((row) => row.name === name)
  if (!item) {
    if (mode.value !== 'list') closeEditor()
    message.value = ''
    error.value = `Навык «${name}» не найден`
    navigate({ tab: 'skills', skillName: null }, { replace: true })
    return
  }
  openEditor(item)
}

function openEditor(item: SkillItem) {
  mode.value = 'edit'
  editingId.value = item.id
  fillForm(item)
  message.value = ''
  error.value = ''
  void ensureDocuments()
}

function startCreate() {
  closeEditor()
  mode.value = 'create'
  message.value = ''
  error.value = ''
  void ensureDocuments()
}

function startEdit(item: SkillItem) {
  openEditor(item)
  navigate({ tab: 'skills', skillName: item.name })
}

function cancelEdit() {
  closeEditor()
  if (adminRoute.skillName) {
    navigate({ tab: 'skills', skillName: null }, { replace: true })
  }
}

async function save() {
  busy.value = true
  error.value = ''
  message.value = ''
  try {
    if (mode.value === 'create') {
      const created = await api.createSkill(toPayload(true))
      items.value = [...items.value, created].sort((a, b) => b.priority - a.priority || a.name.localeCompare(b.name))
      message.value = 'Навык создан'
    } else if (editingId.value != null) {
      const updated = await api.updateSkill(editingId.value, toPayload(false))
      items.value = items.value.map((row) => (row.id === updated.id ? updated : row))
      message.value = 'Сохранено'
    }
    cancelEdit()
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось сохранить'
  } finally {
    busy.value = false
  }
}

async function remove(item: SkillItem) {
  if (!confirm(`Удалить навык «${item.title}» (${item.name})?`)) return
  error.value = ''
  message.value = ''
  try {
    await api.deleteSkill(item.id)
    items.value = items.value.filter((row) => row.id !== item.id)
    if (editingId.value === item.id) cancelEdit()
    message.value = 'Удалено'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось удалить'
  }
}

async function seed() {
  busy.value = true
  error.value = ''
  message.value = ''
  try {
    const result = await api.seedSkills()
    if (!(await load())) return
    message.value = result.count
      ? `Добавлено шаблонов: ${result.count}`
      : 'Шаблоны фонда уже на месте (пустые suggestions при необходимости обновлены)'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось загрузить шаблоны'
  } finally {
    busy.value = false
  }
}

async function toggle(item: SkillItem) {
  error.value = ''
  try {
    const updated = await api.setSkillEnabled(item.id, !item.enabled)
    items.value = items.value.map((row) => (row.id === item.id ? updated : row))
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось изменить'
  }
}

async function preview() {
  error.value = ''
  matches.value = []
  try {
    matches.value = (await api.previewSkills(previewQ.value)).skills
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Превью недоступно'
  }
}
</script>

<template>
  <div class="skills">
    <p class="hint">
      Навыки уточняют ответ и поиск. После сохранения роутер заново учитывает примеры вопросов.
      В текстовых полях — по одному значению на строку.
    </p>

    <div v-if="mode === 'list'" class="toolbar">
      <button class="btn btn--primary" type="button" :disabled="busy" @click="startCreate">Новый навык</button>
      <button class="btn" type="button" :disabled="busy" @click="seed">Загрузить шаблоны фонда</button>
    </div>

    <p v-if="message" class="ok">{{ message }}</p>
    <p v-if="error" class="err">{{ error }}</p>

    <section v-if="mode !== 'list'" class="editor">
      <h3>{{ formTitle }}</h3>
      <form class="fields" @submit.prevent="save">
        <label>
          Имя (латиница)
          <input v-model="form.name" required pattern="[a-z0-9-]{1,64}" maxlength="64" :disabled="mode === 'edit'" />
        </label>
        <label>
          Заголовок
          <input v-model="form.title" required maxlength="120" />
        </label>
        <div class="row">
          <label>
            Тип
            <select v-model="form.type">
              <option value="domain">Тема</option>
              <option value="context">Контекст</option>
              <option value="workflow">Сценарий</option>
            </select>
          </label>
          <label>
            Активация
            <select v-model="form.activation">
              <option value="match">По совпадению</option>
              <option value="always">Всегда</option>
              <option value="intent">По намерению</option>
              <option value="manual">Вручную</option>
            </select>
          </label>
        </div>
        <div class="row">
          <label>
            Приоритет (0–100)
            <input v-model.number="form.priority" type="number" min="0" max="100" required />
          </label>
          <label>
            Удержание, ходов
            <input v-model.number="form.sticky_turns" type="number" min="0" max="20" required />
          </label>
          <label class="check">
            <input v-model="form.enabled" type="checkbox" />
            Включён
          </label>
        </div>
        <label>
          Описание (что делает и когда включать)
          <textarea v-model="form.description" required maxlength="1024" rows="3" />
        </label>
        <label>
          Инструкции
          <textarea v-model="form.body" required maxlength="20000" rows="8" />
        </label>
        <label>
          Примеры вопросов для роутера
          <textarea v-model="form.examples" rows="5" placeholder="По одному вопросу на строку" />
        </label>
        <label>
          Подсказки продолжения (после ответа)
          <textarea v-model="form.suggestions" rows="3" placeholder="По одной подсказке на строку" />
          <small class="hint">
            Показываются после ответа, если навык сработал. Если подсказок нет, вопросы
            генерируются по контексту диалога.
          </small>
        </label>
        <label>
          Подсказки для поиска
          <textarea v-model="form.query_hints" rows="3" placeholder="По одной фразе на строку" />
        </label>
        <fieldset class="files">
          <legend>Усиление поиска — имена файлов базы знаний</legend>
          <p class="files__hint">
            Отметьте документы, фрагменты которых нужно добавить в ответ. Показаны файлы базы знаний,
            поэтому указать несуществующий файл не получится.
          </p>
          <p v-if="documentsLoading" class="files__hint">
            <span class="spinner" /> Загрузка списка файлов…
          </p>
          <p v-else-if="documentsError" class="err">
            {{ documentsError }}. Текущий выбор будет сохранён как есть.
            <button class="btn btn--small files__retry" type="button" @click="ensureDocuments">Повторить</button>
          </p>
          <template v-else>
            <div v-if="boostOptions.length" class="files__list">
              <label
                v-for="option in boostOptions"
                :key="option.name"
                class="files__item"
                :class="{ 'files__item--missing': option.missing }"
              >
                <input v-model="form.retrieval_boost" type="checkbox" :value="option.name" />
                <span class="files__name">{{ option.name }}</span>
                <span v-if="option.missing" class="badge badge--no">нет в базе</span>
                <span v-else-if="!option.inIndex" class="badge badge--warn">не в индексе</span>
              </label>
            </div>
            <p v-else class="files__hint">В базе знаний пока нет текстовых документов.</p>
            <p class="files__count">Выбрано файлов: {{ form.retrieval_boost.length }}</p>
            <div v-if="form.retrieval_boost.length" class="files__summary">
              <span class="files__summary-label">Выбрано:</span>
              <span v-for="name in form.retrieval_boost" :key="name" class="files__chip">{{ name }}</span>
            </div>
          </template>
        </fieldset>
        <div class="actions">
          <button class="btn btn--primary" type="submit" :disabled="busy">Сохранить</button>
          <button class="btn" type="button" :disabled="busy" @click="cancelEdit">Отмена</button>
        </div>
      </form>
    </section>

    <template v-else>
      <p v-if="!items.length" class="empty">Навыков пока нет — создайте или загрузите шаблоны фонда</p>
      <table v-else>
        <thead>
          <tr>
            <th>Название</th>
            <th>Тип</th>
            <th>Приоритет</th>
            <th>Примеры</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in items" :key="item.id" :class="{ off: !item.enabled }">
            <td>
              <strong>{{ item.title }}</strong>
              <span class="sub">{{ item.name }}</span>
            </td>
            <td>{{ item.type }}</td>
            <td>{{ item.priority }}</td>
            <td>{{ item.examples.length }}</td>
            <td class="ops">
              <button
                class="btn btn--small icon-btn"
                type="button"
                title="Изменить"
                :aria-label="`Изменить навык «${item.title}»`"
                @click="startEdit(item)"
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M12 20h9" />
                  <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
                </svg>
              </button>
              <button
                class="btn btn--small icon-btn"
                :class="{ 'icon-btn--enable': !item.enabled }"
                type="button"
                :title="item.enabled ? 'Отключить' : 'Включить'"
                :aria-label="`${item.enabled ? 'Отключить' : 'Включить'} навык «${item.title}»`"
                @click="toggle(item)"
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M18.36 6.64a9 9 0 1 1-12.73 0" />
                  <path d="M12 2v10" />
                </svg>
              </button>
              <button
                class="btn btn--small icon-btn icon-btn--danger"
                type="button"
                title="Удалить"
                :aria-label="`Удалить навык «${item.title}»`"
                @click="remove(item)"
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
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

      <section class="preview">
        <h3>Превью роутера</h3>
        <form class="add" @submit.prevent="preview">
          <input v-model="previewQ" required placeholder="Вопрос пользователя" />
          <button class="btn btn--primary" type="submit">Проверить</button>
        </form>
        <ul v-if="matches.length">
          <li v-for="m in matches" :key="m.name">
            {{ m.title }} <code>{{ m.name }}</code> — совпадение {{ m.score }}
            <span v-if="m.sticky">(удержание)</span>
          </li>
        </ul>
        <p v-else class="empty">Нет совпадений выше порога</p>
      </section>
    </template>
  </div>
</template>

<style scoped>
.skills {
  display: grid;
  gap: 12px;
  max-width: 860px;
}
.hint,
.empty {
  color: var(--muted);
  margin: 0;
}
.toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.ok {
  color: var(--success);
  margin: 0;
}
.err {
  color: var(--danger);
  margin: 0;
}
table {
  width: 100%;
  border-collapse: collapse;
}
th,
td {
  text-align: left;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
}
.sub {
  display: block;
  color: var(--muted);
  font-size: 0.85rem;
}
tr.off {
  opacity: 0.55;
}
.ops {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  justify-content: flex-end;
}
.preview {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--border);
}
.add {
  display: flex;
  gap: 8px;
  margin: 10px 0;
}
.add input {
  flex: 1;
}
.editor {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
}
.editor h3 {
  margin: 0 0 12px;
}
.fields {
  display: grid;
  gap: 12px;
}
.fields label {
  display: grid;
  gap: 6px;
  font-size: 0.9rem;
  color: var(--muted);
}
.files {
  display: grid;
  gap: 6px;
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}
.files legend {
  margin-bottom: 6px;
  padding: 0;
  font-size: 0.9rem;
  color: var(--muted);
}
.files__hint {
  margin: 0;
  color: var(--muted);
  font-size: 0.85rem;
}
.files__list {
  display: grid;
  gap: 2px;
  max-height: 230px;
  overflow-y: auto;
  padding: 6px;
  border: 1px solid var(--border);
  border-radius: 8px;
}
.fields .files__item {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 8px;
  padding: 5px 6px;
  border-radius: 6px;
  color: var(--text);
  font-size: 0.9rem;
  cursor: pointer;
}
.fields .files__item:hover {
  background: var(--bg);
}
.fields .files__item--missing {
  background: var(--danger-soft);
}
.fields .files__item input {
  width: auto;
  margin: 0;
  padding: 0;
  accent-color: var(--brand);
}
.files__name {
  flex: 1;
  overflow-wrap: anywhere;
}
.files__count {
  margin: 0;
  color: var(--muted);
  font-size: 0.85rem;
}
.files__summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  color: var(--muted);
  font-size: 0.85rem;
}
.files__summary-label {
  margin-right: 2px;
}
.files__chip {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--brand-soft);
  color: var(--brand-dark);
}
.files__retry {
  margin-left: 6px;
}
.fields input,
.fields textarea,
.fields select,
.add input {
  font: inherit;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  color: inherit;
}
.row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 12px;
  align-items: end;
}
.check {
  display: flex !important;
  flex-direction: row;
  align-items: center;
  gap: 8px;
  padding-bottom: 10px;
}
.actions {
  display: flex;
  gap: 8px;
}
</style>
