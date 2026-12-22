export type ThemeMode = 'system' | 'light' | 'dark'
export type AccentKey = 'rose' | 'blue' | 'indigo' | 'green'
export type NavPage = 'home' | 'library' | 'recognize' | 'settings'
export type QueryMode = 'file' | 'live'
export type LiveSource = 'loopback' | 'mic'

export interface Preferences {
  theme: ThemeMode
  accent: AccentKey
  sidebar_collapsed: boolean
  auto_query_on_drop: boolean
}

export interface LibraryInfo {
  file_count: number
  song_count: number
  fingerprint_count: number
  index_exists: boolean
  needs_update: boolean
  empty_library: boolean
  stale_reason?: string
}

export interface LibraryState {
  dir: string | null
  name: string | null
  recent: string[]
  info: LibraryInfo | null
  is_ready: boolean
}

export interface BuildState {
  progress: number
  message: string
  level: 'neutral' | 'primary' | 'success' | 'warning' | 'danger'
  meta_text: string
  failures: { file: string; error: string }[]
}

export interface TrackMeta {
  path: string
  title: string
  artist_or_folder: string
  ext_badge: string
  size_str: string
}

export interface MatchCandidate {
  song_id: number
  path: string
  title: string
  artist_or_folder: string
  ext_badge: string
  size_str: string
  score: number
  matched_hashes: number
  raw_matched_hashes: number
  coverage_ratio: number
  offset_concentration: number
  best_offset_seconds: number
  best_offset_votes: number
  confidence: 'high' | 'medium' | 'low' | 'none' | string
  is_confident: boolean
}

export interface MatchResultData {
  best: MatchCandidate | null
  top_candidates: MatchCandidate[]
  query_unique_hashes: number
}

export interface LiveDevice {
  index: number
  name: string
  source: LiveSource
  sample_rate: number
  channels: number
  is_default: boolean
}

export interface LiveOutcomeData {
  status: 'high_match' | 'medium_match' | 'low_match' | 'no_match' | 'no_audio' | 'cancelled'
  match_source: string
  match_source_label: string
  reason: string
  summary_text: string
  recorded_duration_s: number
  probe_count: number
  corroborated: boolean
  source: LiveSource
  device_name: string
  has_audio: boolean
  extend_listen_s: number
  result: MatchResultData | null
}

export interface LiveState {
  source: LiveSource
  devices: LiveDevice[]
  selected_device: number | null
  device_error: string | null
  stage: 'idle' | 'preparing' | 'waiting_audio' | 'listening' | 'matching' | 'fallback' | 'completed' | string
  message: string
  elapsed_s: number
  target_s: number
  progress: number
  level_db: number
  spectrum_bands: number[]
  leading_path: string | null
  leading_title: string
  leading_score: number
  leading_confident: boolean
  outcome: LiveOutcomeData | null
}

export interface RecognizeState {
  mode: QueryMode
  query_file: TrackMeta | null
  query_progress: number
  query_status: string
  query_result: MatchResultData | null
  query_notice: { title: string; level: string } | null
  live: LiveState
}

export interface RecentMatch {
  path: string
  title: string
  artist_or_folder: string
  score: number
  confidence: string
  offset_seconds: number
  mode: 'file' | 'live' | string
  timestamp: number
}

export interface LogEntry {
  id: number
  timestamp: string
  level: 'INFO' | 'DEBUG' | 'WARN' | 'ERROR' | string
  message: string
}

export interface SettingItem {
  key: string
  label: string
  hint: string
  value: number
  min: number
  max: number
  step: number
  type: 'int' | 'float'
}

export interface SettingsSchema {
  groups: { title: string; items: SettingItem[] }[]
  presets: { key: string; title: string; desc: string }[]
}

export interface SongRow {
  path: string
  title: string
  artist_or_folder: string
  ext_badge: string
  duration: number
  fingerprint_count: number
  file_size: number | null
}

export interface AppSnapshot {
  preferences: Preferences
  active_task: null | 'inspect' | 'build' | 'query' | 'live_query'
  library: LibraryState
  build: BuildState
  recognize: RecognizeState
  recent_matches: RecentMatch[]
  logs: LogEntry[]
  settings: SettingsSchema
}

export interface ToastItem {
  id: number
  message: string
  level: 'info' | 'success' | 'warning' | 'danger' | string
}

export interface PyWebViewAPI {
  minimize: () => Promise<void>
  toggle_maximize: () => Promise<boolean>
  is_maximized: () => Promise<boolean>
  close: () => Promise<void>
  reveal_window: (isDark?: boolean) => Promise<void>
  set_dwm_dark: (isDark: boolean) => Promise<void>
  pick_folder: () => Promise<string | null>
  pick_query_file: () => Promise<string | null>
  save_recording_dialog: () => Promise<string | null>
  reveal_in_explorer: (path: string) => Promise<boolean>
  open_folder: (path: string) => Promise<boolean>
}

export interface MusicIdBootPayload {
  snapshot?: AppSnapshot
  system_dark?: boolean
  is_dark?: boolean
}

declare global {
  interface Window {
    __MUSIC_ID_BOOT__?: MusicIdBootPayload
    pywebview?: {
      api?: PyWebViewAPI
    }
  }
}
