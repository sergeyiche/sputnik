import { onUnmounted, ref } from 'vue'
import { resolveApiUrl, sessionHeaders } from './useChat'

const MIME_CANDIDATES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/mp4',
  'audio/ogg;codecs=opus',
  'audio/ogg',
] as const

function pickMimeType(): string {
  if (typeof MediaRecorder === 'undefined') return ''
  return MIME_CANDIDATES.find((mime) => MediaRecorder.isTypeSupported(mime)) || ''
}

function extensionForMime(mime: string): string {
  const type = mime.toLowerCase()
  if (type.includes('mp4')) return 'mp4'
  if (type.includes('ogg')) return 'ogg'
  if (type.includes('mpeg') || type.includes('mp3')) return 'mp3'
  if (type.includes('wav')) return 'wav'
  return 'webm'
}

function permissionMessage(error: unknown): string {
  const name = error instanceof DOMException ? error.name : ''
  if (name === 'NotAllowedError' || name === 'SecurityError') {
    return 'Микрофон недоступен. Разрешите доступ в настройках браузера.'
  }
  if (name === 'NotFoundError') return 'Микрофон не найден.'
  if (name === 'NotReadableError') return 'Микрофон занят другим приложением.'
  return 'Не удалось получить доступ к микрофону.'
}

export function useVoiceInput(options: { apiUrl: string }) {
  const supported = ref(
    typeof navigator !== 'undefined' &&
      !!navigator.mediaDevices?.getUserMedia &&
      typeof MediaRecorder !== 'undefined',
  )
  const recording = ref(false)
  const transcribing = ref(false)
  const level = ref(0)
  const error = ref<string | null>(null)

  let recorder: MediaRecorder | null = null
  let stream: MediaStream | null = null
  let chunks: Blob[] = []
  let audioContext: AudioContext | null = null
  let analyser: AnalyserNode | null = null
  let animationFrame = 0
  let levelData: Uint8Array<ArrayBuffer> | null = null

  function stopStream() {
    stream?.getTracks().forEach((track) => track.stop())
    stream = null
  }

  function stopLevelMonitor() {
    if (animationFrame) cancelAnimationFrame(animationFrame)
    animationFrame = 0
    level.value = 0
    analyser = null
    levelData = null
    if (audioContext) {
      void audioContext.close().catch(() => {
        /* an already closed context is harmless */
      })
      audioContext = null
    }
  }

  function startLevelMonitor(media: MediaStream) {
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return
    const Context = window.AudioContext
    if (!Context) return
    try {
      audioContext = new Context()
      const source = audioContext.createMediaStreamSource(media)
      analyser = audioContext.createAnalyser()
      analyser.fftSize = 512
      analyser.smoothingTimeConstant = 0.6
      source.connect(analyser)
      levelData = new Uint8Array(new ArrayBuffer(analyser.fftSize))
      void audioContext.resume()
    } catch {
      stopLevelMonitor()
      return
    }

    const tick = () => {
      if (!analyser || !levelData || !recording.value) return
      analyser.getByteTimeDomainData(levelData)
      let sum = 0
      for (let i = 0; i < levelData.length; i += 1) {
        const value = (levelData[i] - 128) / 128
        sum += value * value
      }
      const rms = Math.sqrt(sum / levelData.length)
      level.value = level.value * 0.75 + Math.min(1, rms * 5) * 0.25
      animationFrame = requestAnimationFrame(tick)
    }
    animationFrame = requestAnimationFrame(tick)
  }

  function resetRecorder() {
    recorder = null
    chunks = []
  }

  function cancel() {
    if (recorder && recorder.state !== 'inactive') {
      recorder.onstop = null
      recorder.ondataavailable = null
      recorder.onerror = null
      try {
        recorder.stop()
      } catch {
        /* already stopped */
      }
    }
    recording.value = false
    stopLevelMonitor()
    stopStream()
    resetRecorder()
  }

  async function start() {
    if (!supported.value || recording.value || transcribing.value) return
    error.value = null
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true },
      })
      const mimeType = pickMimeType()
      recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream)
      chunks = []
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) chunks.push(event.data)
      }
      recorder.onerror = () => {
        error.value = 'Ошибка записи звука. Попробуйте ещё раз.'
        cancel()
      }
      recorder.start()
      recording.value = true
      startLevelMonitor(stream)
    } catch (exc) {
      stopStream()
      resetRecorder()
      recording.value = false
      error.value = permissionMessage(exc)
    }
  }

  async function stop(): Promise<string> {
    const active = recorder
    if (!active || active.state === 'inactive') {
      recording.value = false
      return ''
    }
    const blobPromise = new Promise<Blob>((resolve, reject) => {
      active.onstop = () => {
        const type = active.mimeType || 'audio/webm'
        resolve(new Blob(chunks, { type }))
      }
      active.onerror = () => reject(new Error('recording failed'))
    })
    recording.value = false
    stopLevelMonitor()
    try {
      active.stop()
    } catch (exc) {
      resetRecorder()
      stopStream()
      error.value = 'Не удалось завершить запись.'
      return ''
    }
    let blob: Blob
    try {
      blob = await blobPromise
    } catch {
      stopStream()
      resetRecorder()
      error.value = 'Не удалось завершить запись.'
      return ''
    }
    stopStream()
    resetRecorder()

    if (!blob.size) {
      error.value = 'Запись пустая. Попробуйте ещё раз.'
      return ''
    }

    transcribing.value = true
    error.value = null
    try {
      const form = new FormData()
      form.append('file', blob, `question.${extensionForMime(blob.type)}`)
      const response = await fetch(`${resolveApiUrl(options.apiUrl)}/v1/voice/transcribe`, {
        method: 'POST',
        credentials: 'omit',
        headers: sessionHeaders(false),
        body: form,
      })
      if (!response.ok) {
        let detail = `Ошибка распознавания: ${response.status}`
        try {
          const body = await response.json()
          if (typeof body?.detail === 'string' && body.detail) detail = body.detail
        } catch {
          /* not json */
        }
        throw new Error(detail)
      }
      const data = await response.json()
      const text = typeof data?.text === 'string' ? data.text.trim() : ''
      if (!text) {
        error.value = 'Речь не распознана. Попробуйте ещё раз.'
        return ''
      }
      return text
    } catch (exc) {
      error.value =
        exc instanceof Error && exc.message
          ? exc.message
          : 'Не удалось распознать речь. Попробуйте ещё раз.'
      return ''
    } finally {
      transcribing.value = false
    }
  }

  onUnmounted(cancel)

  return {
    supported,
    recording,
    transcribing,
    level,
    error,
    start,
    stop,
    cancel,
  }
}
