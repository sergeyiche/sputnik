import { computed, onUnmounted, ref } from 'vue'
import { resolveApiUrl, sessionHeaders } from './useChat'

const MAX_CHARS = 3500

function cleanForSpeech(text: string): string {
  let value = text
  value = value.replace(/```[\s\S]*?```/g, ' ')
  value = value.replace(/`([^`]*)`/g, '$1')
  value = value.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
  value = value.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
  value = value.replace(/https?:\/\/\S+/g, ' ')
  value = value.replace(/\[(\d+)\](?!\()/g, ' ')
  value = value.replace(/^\s{0,3}#{1,6}\s+/gm, '')
  value = value.replace(/^\s{0,3}>\s?/gm, '')
  value = value.replace(/^\s{0,3}([-*+]|\d+[.)])\s+/gm, '')
  value = value.replace(/(\*\*|__|\*|_|~~)/g, '')
  value = value.replace(/\s+/g, ' ').trim()
  return value
}

function splitForSpeech(text: string): string[] {
  if (text.length <= MAX_CHARS) return [text]
  const sentences = text.match(/[^.!?…]+[.!?…]+(?:\s+|$)|[^.!?…]+$/g) || [text]
  const chunks: string[] = []
  let current = ''

  function pushWord(word: string) {
    if (!word) return
    if (word.length > MAX_CHARS) {
      if (current) {
        chunks.push(current.trim())
        current = ''
      }
      for (let index = 0; index < word.length; index += MAX_CHARS) {
        const part = word.slice(index, index + MAX_CHARS)
        if (part) chunks.push(part)
      }
      return
    }
    if (!current) {
      current = word
    } else if (`${current} ${word}`.length <= MAX_CHARS) {
      current = `${current} ${word}`
    } else {
      chunks.push(current.trim())
      current = word
    }
  }

  for (const sentence of sentences) {
    const part = sentence.trim()
    if (!part) continue
    if (part.length <= MAX_CHARS && `${current} ${part}`.length <= MAX_CHARS) {
      current = current ? `${current} ${part}` : part
      continue
    }
    if (part.length <= MAX_CHARS) {
      if (current) chunks.push(current.trim())
      current = part
      continue
    }
    for (const word of part.split(/\s+/)) pushWord(word)
  }
  if (current.trim()) chunks.push(current.trim())
  return chunks.length ? chunks : [text.slice(0, MAX_CHARS)]
}

export type VoicePlaybackState = 'idle' | 'loading' | 'playing'

export function useVoiceOutput(options: { apiUrl: string }) {
  const state = ref<VoicePlaybackState>('idle')
  const error = ref<string | null>(null)
  const currentMessageId = ref<string | null>(null)
  const isBusy = computed(() => state.value !== 'idle')

  let playToken = 0
  let controller: AbortController | null = null
  let stopCurrentPlayback: (() => void) | null = null
  let cacheId: string | null = null
  let cacheUrls: string[] = []

  function revokeCache() {
    for (const url of cacheUrls) URL.revokeObjectURL(url)
    cacheUrls = []
    cacheId = null
  }

  function stop() {
    playToken += 1
    controller?.abort()
    controller = null
    if (stopCurrentPlayback) {
      stopCurrentPlayback()
      stopCurrentPlayback = null
    }
    state.value = 'idle'
  }

  function reset() {
    stop()
    revokeCache()
    currentMessageId.value = null
    error.value = null
  }

  function playAudio(url: string, token: number): Promise<void> {
    return new Promise((resolve, reject) => {
      if (token !== playToken) {
        resolve()
        return
      }
      const audio = new Audio(url)
      const cleanup = () => {
            stopCurrentPlayback = null
        audio.onended = null
        audio.onerror = null
      }
      const done = () => {
        cleanup()
        resolve()
      }
      stopCurrentPlayback = () => {
        try {
          audio.pause()
          audio.currentTime = 0
        } catch {
          /* already reset */
        }
        cleanup()
        resolve()
      }
      audio.onended = done
      audio.onerror = () => {
        cleanup()
        reject(new Error('audio playback failed'))
      }
      void audio.play().catch((err: unknown) => {
        cleanup()
        if (err instanceof DOMException && err.name === 'AbortError') resolve()
        else reject(err)
      })
    })
  }

  async function fetchChunkUrl(text: string, signal: AbortSignal): Promise<string> {
    const response = await fetch(`${resolveApiUrl(options.apiUrl)}/v1/voice/synthesize`, {
      method: 'POST',
      credentials: 'omit',
      headers: sessionHeaders(true),
      body: JSON.stringify({ text }),
      signal,
    })
    if (!response.ok) {
      let detail = `Ошибка озвучки: ${response.status}`
      try {
        const body = await response.json()
        if (typeof body?.detail === 'string' && body.detail) detail = body.detail
      } catch {
        /* not json */
      }
      throw new Error(detail)
    }
    const blob = await response.blob()
    return URL.createObjectURL(blob)
  }

  async function playMessage(messageId: string, content: string) {
    stop()
    error.value = null
    currentMessageId.value = messageId
    const text = cleanForSpeech(content)
    if (!text) {
      error.value = 'В ответе нет текста для озвучки.'
      return
    }
    const token = ++playToken
    state.value = 'loading'
    controller = new AbortController()
    const signal = controller.signal

    let urls: string[]
    if (cacheId === messageId && cacheUrls.length) {
      urls = cacheUrls
    } else {
      urls = []
      try {
        const chunks = splitForSpeech(text)
        for (const chunk of chunks) {
          if (token !== playToken) throw new DOMException('Aborted', 'AbortError')
          const url = await fetchChunkUrl(chunk, signal)
          urls.push(url)
          if (token !== playToken) {
            URL.revokeObjectURL(url)
            throw new DOMException('Aborted', 'AbortError')
          }
        }
      } catch (exc) {
        for (const url of urls) URL.revokeObjectURL(url)
        if (!(exc instanceof DOMException && exc.name === 'AbortError')) {
          error.value =
            exc instanceof Error && exc.message
              ? exc.message
              : 'Не удалось озвучить ответ. Попробуйте ещё раз.'
          if (token === playToken) state.value = 'idle'
        }
        return
      }
      revokeCache()
      cacheId = messageId
      cacheUrls = urls
    }

    if (token !== playToken) return
    state.value = 'playing'
    try {
      for (const url of urls) {
        if (token !== playToken) return
        await playAudio(url, token)
      }
    } catch {
      if (token === playToken) {
        error.value = 'Не удалось воспроизвести аудио. Попробуйте ещё раз.'
      }
    } finally {
      if (token === playToken) {
        state.value = 'idle'
        controller = null
      }
    }
  }

  onUnmounted(reset)

  return {
    state,
    isBusy,
    error,
    currentMessageId,
    playMessage,
    stop,
    reset,
  }
}
