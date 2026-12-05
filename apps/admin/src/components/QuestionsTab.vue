<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, type StarterQuestion } from '../api'

const items = ref<StarterQuestion[]>([])
const draft = ref('')
const editing = ref<number | null>(null)
const editText = ref('')
const message = ref('')
const error = ref('')

onMounted(load)

async function load() {
  error.value = ''
  items.value = (await api.questions()).items
}

async function add() {
  error.value = ''
  message.value = ''
  try {
    const item = await api.addQuestion(draft.value)
    items.value = [...items.value, item]
    draft.value = ''
    message.value = 'Вопрос добавлен'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось добавить'
  }
}

function startEdit(item: StarterQuestion) {
  editing.value = item.id
  editText.value = item.text
  error.value = ''
  message.value = ''
}

async function saveEdit(id: number) {
  error.value = ''
  message.value = ''
  try {
    const item = await api.updateQuestion(id, editText.value)
    items.value = items.value.map((row) => (row.id === id ? item : row))
    editing.value = null
    message.value = 'Сохранено'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось сохранить'
  }
}

async function remove(id: number) {
  error.value = ''
  message.value = ''
  try {
    await api.deleteQuestion(id)
    items.value = items.value.filter((row) => row.id !== id)
    if (editing.value === id) editing.value = null
    message.value = 'Удалено'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось удалить'
  }
}
</script>

<template>
  <div class="questions">
    <p class="hint">
      Эти вопросы показываются случайно в начале сессии, пока диалог пуст. После ответов
      сначала показываются подсказки сработавшего навыка, а если их нет — вопросы по
      контексту диалога. В виджете видно не больше трёх стартовых вопросов; если список
      пуст, блок с примерами скрыт.
    </p>
    <form class="add" @submit.prevent="add">
      <input v-model="draft" maxlength="240" required placeholder="Новый вопрос" />
      <button class="btn btn--primary" type="submit">Добавить</button>
    </form>
    <p v-if="message" class="ok">{{ message }}</p>
    <p v-if="error" class="err">{{ error }}</p>
    <p v-if="!items.length" class="empty">Вопросов пока нет</p>
    <ul v-else>
      <li v-for="item in items" :key="item.id">
        <template v-if="editing === item.id">
          <input v-model="editText" maxlength="240" />
          <button class="btn btn--small btn--primary" type="button" @click="saveEdit(item.id)">Сохранить</button>
          <button class="btn btn--small" type="button" @click="editing = null">Отмена</button>
        </template>
        <template v-else>
          <span>{{ item.text }}</span>
          <button
            class="btn btn--small icon-btn"
            type="button"
            title="Изменить"
            aria-label="Изменить вопрос"
            @click="startEdit(item)"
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
            aria-label="Удалить вопрос"
            @click="remove(item.id)"
          >
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M3 6h18" />
              <path d="M8 6V4h8v2" />
              <path d="M19 6l-1 14H6L5 6" />
              <path d="M10 11v6M14 11v6" />
            </svg>
          </button>
        </template>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.questions { display: grid; gap: 12px; max-width: 720px; }
.hint, .empty { color: var(--muted); margin: 0; }
.add { display: flex; gap: 8px; }
.add input, li input { flex: 1; font: inherit; padding: 8px; }
ul { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
li {
  display: flex;
  gap: 8px;
  align-items: center;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
}
li span { flex: 1; }
.ok { color: var(--success); margin: 0; }
.err { color: var(--danger); margin: 0; }
</style>
