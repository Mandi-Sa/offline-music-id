import { AnimatePresence, motion } from 'framer-motion'
import { AudioWaveform } from 'lucide-react'

interface SplashScreenProps {
  visible: boolean
}

export function SplashScreen({ visible }: SplashScreenProps) {
  return (
    <AnimatePresence>
      {visible && (
        <motion.div
          key="launch-splash"
          initial={{ opacity: 1, scale: 1 }}
          exit={{ opacity: 0, scale: 1.02 }}
          transition={{ duration: 0.3, ease: [0.22, 1, 0.36, 1] }}
          className="pywebview-drag-region fixed inset-0 z-[100] flex flex-col items-center justify-center bg-[var(--canvas)]"
        >
          {/* Subtle ambient radial glow matching active accent */}
          <div
            className="pointer-events-none absolute h-[320px] w-[320px] rounded-full opacity-25 blur-3xl"
            style={{
              background: 'radial-gradient(circle, var(--primary) 0%, transparent 70%)',
            }}
          />

          <motion.div
            initial={{ opacity: 0, scale: 0.92, y: 6 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            transition={{ duration: 0.28, ease: [0.22, 1, 0.36, 1] }}
            className="relative flex flex-col items-center"
          >
            {/* Apple Music-inspired rounded-square brand emblem */}
            <div
              className="flex h-[68px] w-[68px] items-center justify-center rounded-[18px] text-white"
              style={{
                background: 'linear-gradient(155deg, color-mix(in srgb, var(--primary) 86%, white), var(--primary))',
                boxShadow:
                  '0 18px 40px -8px color-mix(in srgb, var(--primary) 52%, transparent), inset 0 1px 1px rgba(255,255,255,0.38)',
              }}
            >
              <AudioWaveform className="h-9 w-9" strokeWidth={2.2} />
            </div>

            <div className="mt-5 text-[22px] font-bold tracking-[-0.03em] text-[var(--text)]">
              Music-ID
            </div>
            <div className="mt-1 text-[12.5px] font-medium text-[var(--text-muted)]">
              本地离线声纹识别工作台
            </div>

            {/* Delicate animated launch progress bar */}
            <div className="mt-6 h-[3px] w-[148px] overflow-hidden rounded-full bg-[var(--control-hover)]">
              <motion.div
                initial={{ x: '-100%' }}
                animate={{ x: '220%' }}
                transition={{ duration: 1.05, repeat: Infinity, ease: 'easeInOut' }}
                className="h-full w-[48%] rounded-full"
                style={{ background: 'var(--primary)' }}
              />
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
