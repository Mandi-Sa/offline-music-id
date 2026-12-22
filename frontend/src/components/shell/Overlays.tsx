import { AnimatePresence, motion } from 'framer-motion'
import { Upload, X } from 'lucide-react'
import { useApp } from '../../hooks/useAppStore'

export function ToastHost() {
  const { toasts, dismissToast, debugOpen } = useApp()

  const accentFor = (level: string) => {
    if (level === 'success') return 'var(--success)'
    if (level === 'warning') return 'var(--warning)'
    if (level === 'danger' || level === 'error') return 'var(--danger)'
    return 'var(--primary)'
  }

  return (
    <div
      className="pointer-events-none fixed top-[62px] z-50 flex flex-col gap-2 transition-all duration-200"
      style={{ right: debugOpen ? 426 : 18 }}
    >
      <AnimatePresence>
        {toasts.map((t) => (
          <motion.div
            key={t.id}
            initial={{ opacity: 0, y: -10, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -8, scale: 0.96 }}
            transition={{ duration: 0.18, ease: 'easeOut' }}
            className="mac-popover pointer-events-auto flex max-w-[360px] items-center gap-2.5 rounded-[11px] px-3.5 py-2.5 backdrop-blur-xl"
          >
            <span className="h-4 w-1 shrink-0 rounded-full" style={{ background: accentFor(t.level) }} />
            <span className="min-w-0 flex-1 text-[13px] font-medium text-[var(--text)]">{t.message}</span>
            <button
              type="button"
              onClick={() => dismissToast(t.id)}
              className="shrink-0 cursor-pointer rounded p-0.5 text-[var(--text-muted)] hover:text-[var(--text)]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </motion.div>
        ))}
      </AnimatePresence>
    </div>
  )
}

export function DropOverlay({ visible }: { visible: boolean }) {
  return (
    <AnimatePresence>
      {visible && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.15 }}
          className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center bg-[var(--canvas)]/80 p-8 backdrop-blur-md"
        >
          <div className="flex h-full w-full flex-col items-center justify-center gap-3 rounded-[20px] border-2 border-dashed border-[var(--primary)] bg-[var(--primary-soft)]">
            <div
              className="flex h-14 w-14 items-center justify-center rounded-2xl text-white shadow-md"
              style={{ background: 'var(--primary)' }}
            >
              <Upload className="h-7 w-7" strokeWidth={2.2} />
            </div>
            <div className="text-[19px] font-bold text-[var(--text)]">松开即可载入音视频或曲库目录</div>
            <div className="text-[13px] text-[var(--text-sec)]">
              支持 MP3 / WAV / FLAC / M4A / OGG / OPUS / MP4 / MKV / WEBM 等格式
            </div>
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
