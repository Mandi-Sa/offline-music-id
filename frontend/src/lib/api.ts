import type { AppSnapshot, Preferences, SettingsSchema, SongRow } from '../types'

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const data = await res.json()
      if (data?.detail) detail = String(data.detail)
    } catch {
      // ignore non-JSON body
    }
    throw new Error(detail)
  }
  return (await res.json()) as T
}

export const api = {
  getState: () => request<AppSnapshot>('/api/state'),
  patchPreferences: (patch: Partial<Preferences>) =>
    request<Preferences>('/api/preferences', { method: 'PATCH', body: JSON.stringify(patch) }),
  selectLibrary: (path: string) =>
    request('/api/library/select', { method: 'POST', body: JSON.stringify({ path }) }),
  refreshLibrary: () => request('/api/library/refresh', { method: 'POST' }),
  startBuild: (force_rebuild: boolean) =>
    request('/api/library/build', { method: 'POST', body: JSON.stringify({ force_rebuild }) }),
  listSongs: (search: string, sort_by: string, limit = 120, offset = 0) => {
    const q = new URLSearchParams({
      search,
      sort_by,
      limit: String(limit),
      offset: String(offset),
    })
    return request<{ rows: SongRow[]; total: number }>(`/api/library/songs?${q.toString()}`)
  },
  stopTask: () => request('/api/tasks/stop', { method: 'POST' }),
  setQueryMode: (mode: 'file' | 'live') =>
    request('/api/recognize/mode', { method: 'POST', body: JSON.stringify({ mode }) }),
  selectQueryFile: (path: string, auto_start = false) =>
    request('/api/recognize/file/select', { method: 'POST', body: JSON.stringify({ path, auto_start }) }),
  startFileQuery: (path?: string) =>
    request('/api/recognize/file/start', {
      method: 'POST',
      body: path ? JSON.stringify({ path }) : undefined,
    }),
  refreshLiveDevices: () => request('/api/recognize/live/devices/refresh', { method: 'POST' }),
  setLiveSource: (source: 'loopback' | 'mic') =>
    request('/api/recognize/live/source', { method: 'POST', body: JSON.stringify({ source }) }),
  setLiveDevice: (device_index: number | null) =>
    request('/api/recognize/live/device', { method: 'POST', body: JSON.stringify({ device_index }) }),
  startLiveQuery: (extend = false) =>
    request('/api/recognize/live/start', { method: 'POST', body: JSON.stringify({ extend }) }),
  exportLiveRecording: (path: string) =>
    request<{ path: string }>('/api/recognize/live/export', { method: 'POST', body: JSON.stringify({ path }) }),
  updateSetting: (key: string, value: number | string) =>
    request<SettingsSchema>('/api/settings/update', { method: 'POST', body: JSON.stringify({ key, value }) }),
  applyPreset: (key: string) =>
    request<SettingsSchema>('/api/settings/preset', { method: 'POST', body: JSON.stringify({ key }) }),
  clearLogs: () => request('/api/logs/clear', { method: 'POST' }),
  audioStreamUrl: (path: string) => `/api/media/audio?path=${encodeURIComponent(path)}`,
  livePreviewUrl: () => `/api/media/live-preview?t=${Date.now()}`,
  coverUrl: (path: string) => `/api/media/cover?path=${encodeURIComponent(path)}`,
}

export const desktopBridge = {
  available: () => Boolean(window.pywebview?.api),
  minimize: () => window.pywebview?.api?.minimize(),
  toggleMaximize: () => window.pywebview?.api?.toggle_maximize(),
  close: () => window.pywebview?.api?.close(),
  revealWindow: (dark?: boolean) => window.pywebview?.api?.reveal_window(dark),
  setDwmDark: (dark: boolean) => window.pywebview?.api?.set_dwm_dark(dark),
  pickFolder: () => window.pywebview?.api?.pick_folder() ?? Promise.resolve(null),
  pickQueryFile: () => window.pywebview?.api?.pick_query_file() ?? Promise.resolve(null),
  saveRecordingDialog: () => window.pywebview?.api?.save_recording_dialog() ?? Promise.resolve(null),
  revealInExplorer: (path: string) => window.pywebview?.api?.reveal_in_explorer(path) ?? Promise.resolve(false),
  openFolder: (path: string) => window.pywebview?.api?.open_folder(path) ?? Promise.resolve(false),
}

export function formatMmss(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '00:00'
  const total = Math.floor(seconds)
  const mins = Math.floor(total / 60)
  const secs = total % 60
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

export function formatCompactNumber(value: number): string {
  if (!Number.isFinite(value)) return '0'
  if (value >= 100_000_000) return `${(value / 100_000_000).toFixed(2)} 亿`
  if (value >= 10_000) return `${(value / 10_000).toFixed(1)} 万`
  return Math.round(value).toLocaleString('en-US')
}

export function formatFileSize(bytes: number | null | undefined): string {
  if (bytes == null || bytes < 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function formatRelativeTime(timestamp: number): string {
  if (!timestamp) return ''
  const delta = Math.max(0, Date.now() / 1000 - timestamp)
  if (delta < 60) return '刚刚'
  if (delta < 3600) return `${Math.floor(delta / 60)} 分钟前`
  if (delta < 86400) return `${Math.floor(delta / 3600)} 小时前`
  return `${Math.floor(delta / 86400)} 天前`
}

export function middleElide(text: string, maxChars: number): string {
  if (!text || text.length <= maxChars) return text
  const keep = Math.max(6, maxChars - 1)
  const head = Math.ceil(keep * 0.56)
  const tail = Math.floor(keep * 0.44)
  return `${text.slice(0, head)}…${text.slice(text.length - tail)}`
}

const ART_GRADIENTS: [string, string][] = [
  ['#FA2D48', '#FF6B81'],
  ['#FF375F', '#FF9F0A'],
  ['#007AFF', '#5AC8FA'],
  ['#5856D6', '#AF52DE'],
  ['#1E9E53', '#00C7BE'],
  ['#F97316', '#EC4899'],
  ['#0EA5E9', '#10B981'],
  ['#8B5CF6', '#F43F5E'],
]

export function trackGradient(seed: string): [string, string] {
  let hash = 0
  for (let i = 0; i < seed.length; i += 1) {
    hash = (hash * 31 + seed.charCodeAt(i)) >>> 0
  }
  return ART_GRADIENTS[hash % ART_GRADIENTS.length]
}

export function splitTrackMeta(path: string): { title: string; subtitle: string } {
  const parts = path.split(/[\\/]/)
  const file = parts[parts.length - 1] || path
  const dot = file.lastIndexOf('.')
  const stem = dot > 0 ? file.slice(0, dot) : file
  const folder = parts.length >= 2 ? parts[parts.length - 2] : '本地曲库'
  const m = stem.match(/^\s*(.+?)\s*[-–—]\s*(.+?)\s*$/)
  if (m) {
    return { title: m[2].trim(), subtitle: `${m[1].trim()} · ${folder}` }
  }
  return { title: stem, subtitle: folder }
}
