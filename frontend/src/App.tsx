import { useEffect, useRef, useState } from 'react'
import * as Tooltip from '@radix-ui/react-tooltip'
import { AnimatePresence, motion } from 'framer-motion'
import { AppProvider, useApp } from './hooks/useAppStore'
import { Sidebar } from './components/shell/Sidebar'
import { Toolbar } from './components/shell/Toolbar'
import { PlayerDock } from './components/shell/PlayerDock'
import { DebugDrawer } from './components/shell/DebugDrawer'
import { DropOverlay, ToastHost } from './components/shell/Overlays'
import { SplashScreen } from './components/shell/SplashScreen'
import { HomePage } from './pages/HomePage'
import { desktopBridge } from './lib/api'
import { LibraryPage } from './pages/LibraryPage'
import { RecognizePage } from './pages/RecognizePage'
import { SettingsPage } from './pages/SettingsPage'

function DesktopShell() {
  const { page, state, resolvedDark } = useApp()
  const [draggingFiles, setDraggingFiles] = useState(false)
  const [fontsReady, setFontsReady] = useState(false)
  const [minDwellPassed, setMinDwellPassed] = useState(false)
  const dragDepthRef = useRef(0)
  const revealedRef = useRef(false)
  const resolvedDarkRef = useRef(resolvedDark)
  resolvedDarkRef.current = resolvedDark

  // Wait for bundled web fonts, reveal the hidden WebView2 window immediately (without blocking on hidden rAF),
  // then hold the launch splash briefly so the transition into the hydrated Home studio feels buttery-smooth.
  useEffect(() => {
    let cancelled = false
    let dwellTimer: number | null = null

    const blurAutoFocused = () => {
      const active = document.activeElement
      if (
        active instanceof HTMLElement &&
        active !== document.body &&
        active.tagName !== 'INPUT' &&
        active.tagName !== 'TEXTAREA'
      ) {
        active.blur()
      }
    }

    const triggerReveal = () => {
      if (cancelled) return
      setFontsReady(true)
      if (!revealedRef.current) {
        revealedRef.current = true
        desktopBridge.revealWindow(resolvedDarkRef.current)
        if (!document.documentElement.classList.contains('kbd-nav')) {
          blurAutoFocused()
        }
      }
      if (dwellTimer === null) {
        dwellTimer = window.setTimeout(() => {
          if (!cancelled) setMinDwellPassed(true)
        }, 420)
      }
    }

    const waitFonts =
      document.fonts && document.fonts.ready
        ? Promise.race([document.fonts.ready, new Promise((r) => window.setTimeout(r, 400))])
        : Promise.resolve()

    waitFonts.then(() => {
      window.setTimeout(triggerReveal, 30)
    })

    const onPyWebViewReady = () => {
      if (revealedRef.current) {
        desktopBridge.revealWindow(resolvedDarkRef.current)
      }
    }
    window.addEventListener('pywebviewready', onPyWebViewReady)
    return () => {
      cancelled = true
      if (dwellTimer !== null) window.clearTimeout(dwellTimer)
      window.removeEventListener('pywebviewready', onPyWebViewReady)
    }
  }, [])

  const splashVisible = !(fontsReady && minDwellPassed && state !== null)

  // Track genuine Tab keyboard navigation and clear auto-focused controls outside it.
  useEffect(() => {
    const root = document.documentElement
    const blurAutoFocused = () => {
      const active = document.activeElement
      if (
        active instanceof HTMLElement &&
        active !== document.body &&
        active.tagName !== 'INPUT' &&
        active.tagName !== 'TEXTAREA'
      ) {
        active.blur()
      }
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Tab') {
        root.classList.add('kbd-nav')
      }
    }
    const onPointerDown = () => {
      root.classList.remove('kbd-nav')
    }
    const onWindowFocus = () => {
      if (!root.classList.contains('kbd-nav')) {
        blurAutoFocused()
      }
    }

    window.addEventListener('keydown', onKeyDown, true)
    window.addEventListener('pointerdown', onPointerDown, true)
    window.addEventListener('focus', onWindowFocus)
    return () => {
      window.removeEventListener('keydown', onKeyDown, true)
      window.removeEventListener('pointerdown', onPointerDown, true)
      window.removeEventListener('focus', onWindowFocus)
    }
  }, [])

  useEffect(() => {
    if (!splashVisible && !document.documentElement.classList.contains('kbd-nav')) {
      const active = document.activeElement
      if (
        active instanceof HTMLElement &&
        active !== document.body &&
        active.tagName !== 'INPUT' &&
        active.tagName !== 'TEXTAREA'
      ) {
        active.blur()
      }
    }
  }, [splashVisible])

  // Global file drag visual overlay (actual paths arrive via pywebview DOMEventHandler -> native_drop WS event)
  useEffect(() => {
    const onDragEnter = (e: DragEvent) => {
      if (state?.active_task) return
      if (e.dataTransfer?.types?.includes('Files')) {
        e.preventDefault()
        dragDepthRef.current += 1
        setDraggingFiles(true)
      }
    }
    const onDragOver = (e: DragEvent) => {
      if (e.dataTransfer?.types?.includes('Files')) {
        e.preventDefault()
      }
    }
    const onDragLeave = () => {
      dragDepthRef.current = Math.max(0, dragDepthRef.current - 1)
      if (dragDepthRef.current === 0) {
        setDraggingFiles(false)
      }
    }
    const onDrop = (e: DragEvent) => {
      e.preventDefault()
      dragDepthRef.current = 0
      setDraggingFiles(false)
    }

    window.addEventListener('dragenter', onDragEnter)
    window.addEventListener('dragover', onDragOver)
    window.addEventListener('dragleave', onDragLeave)
    window.addEventListener('drop', onDrop)
    return () => {
      window.removeEventListener('dragenter', onDragEnter)
      window.removeEventListener('dragover', onDragOver)
      window.removeEventListener('dragleave', onDragLeave)
      window.removeEventListener('drop', onDrop)
    }
  }, [state?.active_task])

  return (
    <div className="flex h-screen w-screen flex-col overflow-hidden bg-[var(--canvas)] text-[var(--text)]">
      {/* Upper split: full-height macOS sidebar | unified toolbar + page viewport */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        <Sidebar />
        <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
          <Toolbar />
          <main className="relative min-h-0 flex-1 overflow-hidden">
            <AnimatePresence mode="wait" initial={false}>
              <motion.div
                key={page}
                initial={{ opacity: 0, y: 5 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: -3 }}
                transition={{ duration: 0.14, ease: 'easeOut' }}
                className="h-full w-full overflow-hidden"
              >
                {page === 'home' && <HomePage />}
                {page === 'library' && <LibraryPage />}
                {page === 'recognize' && <RecognizePage />}
                {page === 'settings' && <SettingsPage />}
              </motion.div>
            </AnimatePresence>
          </main>
        </div>
      </div>

      {/* Bottom 80px integrated Apple Music dock */}
      <PlayerDock />

      {/* Overlays */}
      <DebugDrawer />
      <ToastHost />
      <DropOverlay visible={draggingFiles} />
      <SplashScreen visible={splashVisible} />
    </div>
  )
}

export default function App() {
  return (
    <Tooltip.Provider delayDuration={240}>
      <AppProvider>
        <DesktopShell />
      </AppProvider>
    </Tooltip.Provider>
  )
}
