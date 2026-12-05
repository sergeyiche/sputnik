import { reactive, readonly } from 'vue'

export const ADMIN_TABS = [
  { id: 'sources', label: 'База знаний' },
  { id: 'import', label: 'Импорт' },
  { id: 'prompt', label: 'Промпт' },
  { id: 'questions', label: 'Вопросы' },
  { id: 'skills', label: 'Навыки' },
  { id: 'widget', label: 'Виджет' },
  { id: 'sessions', label: 'Сессии' },
] as const

export type AdminTab = (typeof ADMIN_TABS)[number]['id']

export interface AdminRoute {
  tab: AdminTab
  sessionId: string | null
}

const TAB_IDS = new Set<string>(ADMIN_TABS.map((tab) => tab.id))
const DEFAULT_TAB: AdminTab = 'sources'

function isTab(value: string): value is AdminTab {
  return TAB_IDS.has(value)
}

/**
 * The admin bundle is served both as /admin/ (tenant cabinet) and /console/
 * (operator console), so the base path is taken from the current URL.
 */
function routeBase(): string {
  const match = /^\/(admin|console)(?=\/|$)/.exec(window.location.pathname)
  return match ? `/${match[1]}` : '/admin'
}

function readRoute(): AdminRoute {
  const base = routeBase()
  const pathname = window.location.pathname

  let rest = pathname
  if (pathname === base || pathname === `${base}/`) {
    rest = ''
  } else if (pathname.startsWith(`${base}/`)) {
    rest = pathname.slice(base.length)
  } else if (pathname === '/') {
    rest = ''
  }

  const segment = rest.replace(/^\/+|\/+$/g, '').split('/')[0] ?? ''
  const tab = isTab(segment) ? segment : DEFAULT_TAB
  let sessionId: string | null = null

  if (tab === 'sessions') {
    const value = new URLSearchParams(window.location.search).get('session')
    if (value) sessionId = value
  }

  return { tab, sessionId }
}

function buildUrl(route: AdminRoute): string {
  const params = new URLSearchParams(window.location.search)
  params.delete('session')
  if (route.tab === 'sessions' && route.sessionId) {
    params.set('session', route.sessionId)
  }
  const search = params.toString()
  return `${routeBase()}/${route.tab}${search ? `?${search}` : ''}`
}

function sameRoute(left: AdminRoute, right: AdminRoute): boolean {
  return left.tab === right.tab && left.sessionId === right.sessionId
}

const state = reactive<AdminRoute>(readRoute())
let started = false

/** Current admin route. Changes on tab switches and browser back/forward. */
export const adminRoute = readonly(state)

function syncFromLocation() {
  const next = readRoute()
  state.tab = next.tab
  state.sessionId = next.sessionId
}

/** Call once, before mounting the app. */
export function startRouter() {
  if (started) return
  started = true
  window.addEventListener('popstate', syncFromLocation)
}

export function navigate(next: AdminRoute, options: { replace?: boolean } = {}) {
  const target: AdminRoute = {
    tab: next.tab,
    sessionId: next.tab === 'sessions' ? next.sessionId : null,
  }
  if (sameRoute(state, target)) return

  const url = buildUrl(target)
  if (options.replace) {
    window.history.replaceState(null, '', url)
  } else {
    window.history.pushState(null, '', url)
  }

  state.tab = target.tab
  state.sessionId = target.sessionId
}
