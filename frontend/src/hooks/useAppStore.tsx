import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { api, desktopBridge, splitTrackMeta } from '../lib/api'
import type { AppSnapshot, NavPage, ToastItem } from '../types'

export interface PlayerState {
  path: string | null
  title: string
  subtitle: string
  isPlaying: boolean
  isLivePreview: boolean
  currentTime: number
  duration: number
  volume: number
  muted: boolean
  matchStart: number | null
  matchEnd: number | null
}

interface AppContextValue {
  state: AppSnapshot | null
  page: NavPage
  setPage: (p: NavPage) => void
  resolvedDark: boolean
  debugOpen: boolean
  setDebugOpen: (open: boolean) => void
  unreadDebug: boolean
  toasts: ToastItem[]
  pushToast: (message: string, level?: string) => void
  dismissToast: (id: number) => void
  player: PlayerState
  playTrack: (path: string, opts?: { startSeconds?: number; clipDuration?: number; title?: string; subtitle?: string }) => void
  playLivePreview: () => void
  togglePlayPause: () => void
  stopPlayback: () => void
  seekTo: (seconds: number) => void
  replayMatch: () => void
  setVolume: (vol: number) => void
  toggleMute: () => void
  refreshState: () => Promise<void>
}

const AppContext = createContext<AppContextValue | null>(null)

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<AppSnapshot | null>(() => window.__MUSIC_ID_BOOT__?.snapshot ?? null)
  const [page, setPageState] = useState<NavPage>('home')
  const [systemDark, setSystemDark] = useState<boolean>(() => {
    if (typeof window === 'undefined') return false
    if (typeof window.__MUSIC_ID_BOOT__?.system_dark === 'boolean') {
      return window.__MUSIC_ID_BOOT__.system_dark
    }
    return window.matchMedia('(prefers-color-scheme: dark)').matches
  })
  const [debugOpen, setDebugOpenState] = useState(false)
  const [unreadDebug, setUnreadDebug] = useState(false)
  const [toasts, setToasts] = useState<ToastItem[]>([])
  const toastSeq = useRef(1)
  const debugOpenRef = useRef(false)
  const pageRef = useRef<NavPage>('home')

  const [player, setPlayer] = useState<PlayerState>({
    path: null,
    title: '未在播放',
    subtitle: '拖入音视频或实时识曲后可在此试听',
    isPlaying: false,
    isLivePreview: false,
    currentTime: 0,
    duration: 0,
    volume: 1,
    muted: false,
    matchStart: null,
    matchEnd: null,
  })

  const audioRef = useRef<HTMLAudioElement | null>(null)
  const pendingSeekRef = useRef<number | null>(null)

  const setPage = useCallback((next: NavPage) => {
    pageRef.current = next
    setPageState(next)
  }, [])

  const setDebugOpen = useCallback((open: boolean) => {
    debugOpenRef.current = open
    setDebugOpenState(open)
    if (open) setUnreadDebug(false)
  }, [])

  const pushToast = useCallback((message: string, level = 'info') => {
    const id = toastSeq.current++
    setToasts((prev) => [...prev.slice(-3), { id, message, level }])
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id))
    }, 3800)
  }, [])

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

  const refreshState = useCallback(async () => {
    try {
      const snap = await api.getState()
      setState(snap)
    } catch {
      // wait for WebSocket retry
    }
  }, [])

  // OS dark/light mode live observer
  useEffect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = (ev: MediaQueryListEvent) => setSystemDark(ev.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])

  const themePref = state?.preferences.theme ?? 'system'
  const accentPref = state?.preferences.accent ?? 'rose'
  const resolvedDark = themePref === 'dark' || (themePref === 'system' && systemDark)

  // Apply root class, accent attribute, and Win11 DWM border sync
  useEffect(() => {
    const root = document.documentElement
    root.classList.toggle('dark', resolvedDark)
    root.setAttribute('data-accent', accentPref)
    desktopBridge.setDwmDark(resolvedDark)
  }, [resolvedDark, accentPref])

  // Audio element lifecycle
  useEffect(() => {
    const el = new Audio()
    el.preload = 'metadata'
    audioRef.current = el

    const onLoadedMeta = () => {
      const dur = Number.isFinite(el.duration) ? el.duration : 0
      if (pendingSeekRef.current != null) {
        const target = Math.max(0, Math.min(dur || pendingSeekRef.current, pendingSeekRef.current))
        el.currentTime = target
        pendingSeekRef.current = null
      }
      setPlayer((p) => ({ ...p, duration: dur, currentTime: el.currentTime }))
    }
    const onTimeUpdate = () => {
      setPlayer((p) => ({
        ...p,
        currentTime: el.currentTime,
        duration: Number.isFinite(el.duration) ? el.duration : p.duration,
      }))
    }
    const onPlay = () => setPlayer((p) => ({ ...p, isPlaying: true }))
    const onPause = () => setPlayer((p) => ({ ...p, isPlaying: false }))
    const onEnded = () => setPlayer((p) => ({ ...p, isPlaying: false, currentTime: 0 }))
    const onError = () => {
      setPlayer((p) => ({ ...p, isPlaying: false }))
      pushToast('音频播放失败，请检查文件是否完整或格式是否受支持', 'danger')
    }

    el.addEventListener('loadedmetadata', onLoadedMeta)
    el.addEventListener('timeupdate', onTimeUpdate)
    el.addEventListener('play', onPlay)
    el.addEventListener('pause', onPause)
    el.addEventListener('ended', onEnded)
    el.addEventListener('error', onError)

    return () => {
      el.pause()
      el.src = ''
      el.removeEventListener('loadedmetadata', onLoadedMeta)
      el.removeEventListener('timeupdate', onTimeUpdate)
      el.removeEventListener('play', onPlay)
      el.removeEventListener('pause', onPause)
      el.removeEventListener('ended', onEnded)
      el.removeEventListener('error', onError)
    }
  }, [pushToast])

  const playTrack = useCallback(
    (
      path: string,
      opts?: { startSeconds?: number; clipDuration?: number; title?: string; subtitle?: string },
    ) => {
      const el = audioRef.current
      if (!el) return
      const meta = splitTrackMeta(path)
      const start = opts?.startSeconds && opts.startSeconds > 0 ? opts.startSeconds : 0
      const clip = opts?.clipDuration && opts.clipDuration > 0 ? opts.clipDuration : 10
      const src = api.audioStreamUrl(path)
      const sameSource = player.path === path && !player.isLivePreview

      setPlayer((p) => ({
        ...p,
        path,
        title: opts?.title || meta.title,
        subtitle: start > 0.5 ? `匹配起播位置 · ${meta.subtitle}` : opts?.subtitle || meta.subtitle,
        isLivePreview: false,
        matchStart: start > 0.5 ? start : p.path === path ? p.matchStart : null,
        matchEnd: start > 0.5 ? start + Math.max(4, clip) : p.path === path ? p.matchEnd : null,
      }))

      if (sameSource && el.readyState >= 1) {
        if (opts?.startSeconds !== undefined) {
          el.currentTime = start
        }
        el.play().catch(() => {})
        return
      }
      pendingSeekRef.current = start
      el.src = src
      el.load()
      el.play().catch(() => {})
    },
    [player.path, player.isLivePreview],
  )

  const playLivePreview = useCallback(() => {
    const el = audioRef.current
    if (!el) return
    pendingSeekRef.current = 0
    setPlayer((p) => ({
      ...p,
      path: '__live_preview__',
      title: '实时识曲录音片段',
      subtitle: '临时捕获音频回放',
      isLivePreview: true,
      matchStart: null,
      matchEnd: null,
    }))
    el.src = api.livePreviewUrl()
    el.load()
    el.play().catch(() => {})
  }, [])

  const togglePlayPause = useCallback(() => {
    const el = audioRef.current
    if (!el || !player.path) return
    if (el.paused) {
      el.play().catch(() => {})
    } else {
      el.pause()
    }
  }, [player.path])

  const stopPlayback = useCallback(() => {
    const el = audioRef.current
    if (el) {
      el.pause()
      el.currentTime = 0
      el.removeAttribute('src')
      el.load()
    }
    setPlayer((p) => ({
      ...p,
      path: null,
      title: '未在播放',
      subtitle: '拖入音视频或实时识曲后可在此试听',
      isPlaying: false,
      isLivePreview: false,
      currentTime: 0,
      duration: 0,
      matchStart: null,
      matchEnd: null,
    }))
  }, [])

  const seekTo = useCallback((seconds: number) => {
    const el = audioRef.current
    if (!el || !Number.isFinite(seconds)) return
    el.currentTime = Math.max(0, Math.min(el.duration || seconds, seconds))
    setPlayer((p) => ({ ...p, currentTime: el.currentTime }))
  }, [])

  const replayMatch = useCallback(() => {
    if (player.matchStart == null) return
    seekTo(player.matchStart)
    audioRef.current?.play().catch(() => {})
  }, [player.matchStart, seekTo])

  const setVolume = useCallback((vol: number) => {
    const clamped = Math.max(0, Math.min(1, vol))
    if (audioRef.current) {
      audioRef.current.volume = clamped
      audioRef.current.muted = clamped === 0
    }
    setPlayer((p) => ({ ...p, volume: clamped, muted: clamped === 0 }))
  }, [])

  const toggleMute = useCallback(() => {
    setPlayer((p) => {
      const nextMuted = !p.muted
      if (audioRef.current) {
        audioRef.current.muted = nextMuted
      }
      return { ...p, muted: nextMuted }
    })
  }, [])

  // WebSocket live connection with automatic reconnect
  useEffect(() => {
    let ws: WebSocket | null = null
    let closed = false
    let retryTimer: number | null = null

    refreshState()

    const connect = () => {
      if (closed) return
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      ws = new WebSocket(`${proto}//${window.location.host}/api/ws`)

      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data)
          const { type, payload } = msg
          if (type === 'state') {
            setState(payload as AppSnapshot)
          } else if (type === 'live_progress') {
            setState((prev) =>
              prev
                ? {
                    ...prev,
                    recognize: {
                      ...prev.recognize,
                      live: { ...prev.recognize.live, ...payload },
                    },
                  }
                : prev,
            )
          } else if (type === 'build_progress') {
            setState((prev) =>
              prev
                ? {
                    ...prev,
                    build: { ...prev.build, ...payload },
                  }
                : prev,
            )
          } else if (type === 'query_progress') {
            setState((prev) =>
              prev
                ? {
                    ...prev,
                    recognize: {
                      ...prev.recognize,
                      query_progress: payload.progress ?? prev.recognize.query_progress,
                      query_status: payload.status ?? prev.recognize.query_status,
                    },
                  }
                : prev,
            )
          } else if (type === 'log') {
            setState((prev) =>
              prev ? { ...prev, logs: [...prev.logs.slice(-499), payload] } : prev,
            )
            if ((payload.level === 'WARN' || payload.level === 'ERROR') && !debugOpenRef.current) {
              setUnreadDebug(true)
            }
          } else if (type === 'logs_cleared') {
            setState((prev) => (prev ? { ...prev, logs: [] } : prev))
          } else if (type === 'toast') {
            pushToast(payload.message, payload.level || 'info')
          } else if (type === 'native_drop') {
            if (payload.kind === 'file' && payload.path) {
              setPage('recognize')
              setState((prev) => {
                const autoStart = prev?.preferences.auto_query_on_drop ?? true
                api
                  .selectQueryFile(payload.path, autoStart)
                  .catch((err) => pushToast(String(err.message || err), 'danger'))
                return prev
              })
            } else if (payload.kind === 'folder' && payload.path) {
              setPage('library')
              api.selectLibrary(payload.path).catch((err) => pushToast(String(err.message || err), 'danger'))
            }
          }
        } catch {
          // ignore malformed event
        }
      }

      ws.onclose = () => {
        if (!closed) {
          retryTimer = window.setTimeout(connect, 900)
        }
      }
    }

    connect()
    return () => {
      closed = true
      if (retryTimer != null) window.clearTimeout(retryTimer)
      ws?.close()
    }
  }, [pushToast, refreshState, setPage])

  // Global keyboard shortcuts (Ctrl+1..4, Ctrl+`, Space play/pause)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      const inInput = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)
      if ((e.ctrlKey || e.metaKey) && e.key === '`') {
        e.preventDefault()
        setDebugOpen(!debugOpenRef.current)
        return
      }
      if ((e.ctrlKey || e.metaKey) && !inInput) {
        const map: Record<string, NavPage> = { '1': 'home', '2': 'library', '3': 'recognize', '4': 'settings' }
        if (map[e.key] && !state?.active_task) {
          e.preventDefault()
          setPage(map[e.key])
        }
      }
      if (e.code === 'Space' && !inInput && player.path) {
        e.preventDefault()
        togglePlayPause()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [player.path, setDebugOpen, setPage, state?.active_task, togglePlayPause])

  const value = useMemo<AppContextValue>(
    () => ({
      state,
      page,
      setPage,
      resolvedDark,
      debugOpen,
      setDebugOpen,
      unreadDebug,
      toasts,
      pushToast,
      dismissToast,
      player,
      playTrack,
      playLivePreview,
      togglePlayPause,
      stopPlayback,
      seekTo,
      replayMatch,
      setVolume,
      toggleMute,
      refreshState,
    }),
    [
      state,
      page,
      setPage,
      resolvedDark,
      debugOpen,
      setDebugOpen,
      unreadDebug,
      toasts,
      pushToast,
      dismissToast,
      player,
      playTrack,
      playLivePreview,
      togglePlayPause,
      stopPlayback,
      seekTo,
      replayMatch,
      setVolume,
      toggleMute,
      refreshState,
    ],
  )

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>
}

export function useApp() {
  const ctx = useContext(AppContext)
  if (!ctx) throw new Error('useApp must be used inside AppProvider')
  return ctx
}
