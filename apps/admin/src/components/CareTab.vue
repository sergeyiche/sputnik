<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, type CareMockSession, type CareSettings } from '../api'

const DEFAULT_INTRO =
  'ИИ-помощник «Спутник» Благотворительного Фонда «Движение — Жизнь»'
const DEFAULT_WELCOME =
  '{intro}. Готово, теперь я на связи. Могу продолжить тему или ответить на вопрос. ' +
  'Я не врач и не заменяю консультацию. Если не хотите получать сообщения — напишите «стоп».'

const settings = ref<CareSettings | null>(null)
const introText = ref('')
const welcomeText = ref('')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const notice = ref('')

const mock = ref<CareMockSession | null>(null)
const mockInput = ref('')
const mockMessages = ref<{ role: 'user' | 'assistant'; text: string }[]>([])
const mockBusy = ref(false)
const mockError = ref('')

onMounted(() => {
  void load()
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    const result = await api.careSettings()
    settings.value = result
    introText.value = result.intro_text || DEFAULT_INTRO
    welcomeText.value = result.welcome_text || DEFAULT_WELCOME
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось загрузить настройки'
  } finally {
    loading.value = false
  }
}

async function save() {
  if (!settings.value) return
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await api.saveCareSettings({
      enabled: settings.value.enabled,
      nudge_enabled: settings.value.nudge_enabled,
      contact_ask_enabled: settings.value.contact_ask_enabled,
      outreach_enabled: settings.value.outreach_enabled,
      shadow_mode: settings.value.shadow_mode,
      intro_text: introText.value.trim() || DEFAULT_INTRO,
      welcome_text: welcomeText.value.trim() || DEFAULT_WELCOME,
    })
    settings.value = result
    introText.value = result.intro_text
    welcomeText.value = result.welcome_text
    notice.value = 'Настройки сохранены'
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : 'Не удалось сохранить'
  } finally {
    saving.value = false
  }
}

function resetTexts() {
  introText.value = DEFAULT_INTRO
  welcomeText.value = DEFAULT_WELCOME
}

async function startMock() {
  mockBusy.value = true
  mockError.value = ''
  try {
    mock.value = await api.careMockStart()
    mockMessages.value = []
  } catch (exc) {
    mockError.value = exc instanceof Error ? exc.message : 'Не удалось создать mock-сессию'
  } finally {
    mockBusy.value = false
  }
}

async function sendMock() {
  const text = mockInput.value.trim()
  if (!text || !mock.value) return
  mockBusy.value = true
  mockError.value = ''
  mockMessages.value.push({ role: 'user', text })
  mockInput.value = ''
  try {
    await api.careMockMessage(mock.value.chat_id, text)
    mockMessages.value.push({
      role: 'assistant',
      text: 'Сообщение доставлено в mock-тред. Ответ смотрите в «Сессиях».',
    })
  } catch (exc) {
    mockError.value = exc instanceof Error ? exc.message : 'Не удалось отправить'
  } finally {
    mockBusy.value = false
  }
}
</script>

<template>
  <div class="care">
    <p class="hint">
      «Забота» — проактивные сообщения и карточка пользователя. Пока MAX-бот не создан,
      включите mock-режим и тестовый чат: реальные сообщения не отправляются.
    </p>

    <p v-if="error" class="err">{{ error }}</p>
    <p v-if="notice" class="ok">{{ notice }}</p>
    <p v-if="loading" class="hint">Загрузка…</p>

    <section v-if="settings" class="card panel">
      <h2>Настройки</h2>
      <label class="row">
        <input v-model="settings.enabled" type="checkbox" />
        <span>Включить «Заботу» для организации</span>
      </label>
      <label class="row">
        <input v-model="settings.nudge_enabled" type="checkbox" />
        <span>Мягкий возврат к теме через 3 минуты</span>
      </label>
      <label class="row">
        <input v-model="settings.contact_ask_enabled" type="checkbox" />
        <span>Просьба контакта через 10 минут</span>
      </label>
      <label class="row">
        <input v-model="settings.shadow_mode" type="checkbox" />
        <span>Shadow mode: генерировать, но не отправлять</span>
      </label>

      <label class="field">
        <span>Как бот представляется</span>
        <textarea v-model="introText" maxlength="300" rows="3" />
        <small>{{ introText.length }} / 300. Используется в приветствии MAX/VK, L2 и SMS.</small>
      </label>
      <label class="field">
        <span>Полное приветствие в MAX/VK</span>
        <textarea v-model="welcomeText" maxlength="2000" rows="6" />
        <small>
          {{ welcomeText.length }} / 2000. <code>{intro}</code> подставит текст «Как бот представляется».
          Если поле пустое — используется стандартное приветствие канала.
        </small>
      </label>
      <div class="actions">
        <button class="btn btn--small" type="button" @click="resetTexts">Сбросить тексты</button>
        <button class="btn btn--primary btn--small" type="button" :disabled="saving" @click="save">
          {{ saving ? 'Сохраняем…' : 'Сохранить' }}
        </button>
      </div>
    </section>

    <section class="card panel">
      <h2>Тестовый чат MAX</h2>
      <p class="hint">
        Создаёт тестовую сессию, привязывает mock-чат и позволяет пройти путь L1 → MAX без реального бота.
        Доступно только при <code>CARE_DEV_MODE=true</code>.
      </p>
      <div class="actions">
        <button class="btn btn--small" type="button" :disabled="mockBusy" @click="startMock">
          {{ mockBusy ? 'Создаём…' : 'Создать mock-сессию' }}
        </button>
      </div>
      <p v-if="mockError" class="err">{{ mockError }}</p>
      <div v-if="mock" class="mock">
        <p class="hint">
          chat_id: <code>{{ mock.chat_id }}</code><br />
          deep link: <code>{{ mock.deep_link }}</code>
        </p>
        <div class="mock-log">
          <p v-for="(message, index) in mockMessages" :key="index">
            <strong>{{ message.role === 'user' ? 'Вы' : 'Mock' }}:</strong> {{ message.text }}
          </p>
          <p v-if="!mockMessages.length" class="hint">Сообщений пока нет.</p>
        </div>
        <form class="mock-form" @submit.prevent="sendMock">
          <input v-model="mockInput" placeholder="Сообщение в MAX…" />
          <button class="btn btn--primary btn--small" type="submit" :disabled="mockBusy">Отправить</button>
        </form>
      </div>
    </section>
  </div>
</template>

<style scoped>
.care {
  display: grid;
  gap: 14px;
}

.panel {
  display: grid;
  gap: 12px;
  padding: 16px;
}

h2 {
  margin: 0;
  font-size: 1.05rem;
}

.hint,
.ok {
  margin: 0;
  color: var(--muted);
}

.err {
  margin: 0;
  color: var(--danger);
}

.row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.field {
  display: grid;
  gap: 6px;
}

.field textarea {
  width: 100%;
  resize: vertical;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  font: inherit;
}

.field small {
  color: var(--muted);
}

.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: flex-end;
}

.mock {
  display: grid;
  gap: 10px;
}

.mock-log {
  max-height: 220px;
  overflow: auto;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--bg);
}

.mock-log p {
  margin: 0 0 6px;
}

.mock-form {
  display: flex;
  gap: 8px;
}

.mock-form input {
  flex: 1;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  font: inherit;
}
</style>
