import { useEffect, useMemo, useRef, useState } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { Copy, Search, Trash2, X } from 'lucide-react'
import { useApp } from '../../hooks/useAppStore'
import { api } from '../../lib/api'

const LEVELS = ['ALL', 'INFO', 'DEBUG', 'WARN', 'ERROR'] as const

export function DebugDrawer() {
  const { state, debugOpen, setDebugOpen, pushToast } = useApp()
  const [filterLevel, setFilterLevel] = useState<(typeof LEVELS)[number]>('ALL')
  const [query, setQuery] = useState('')
  const bottomRef = useRef<HTMLDivElement | null>(null)

  const logs = state?.logs ?? []
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return logs.filter((entry) => {
      if (filterLevel !== 'ALL' && entry.level !== filterLevel) return false
      if (q && !entry.message.toLowerCase().includes(q) && !entry.level.toLowerCase().includes(q)) return false
      return true
    })
  }, [logs, filterLevel, query])

  useEffect(() => {
    if (debugOpen) {
      bottomRef.current?.scrollIntoView({ behavior: 'auto' })
    }
  }, [filtered.length, debugOpen])

  const copyAll = () => {
    const text = filtered.map((l) => `[${l.timestamp}] [${l.level}] ${l.message}`).join('\n')
    navigator.clipboard?.writeText(text).then(() => pushToast('已复制日志到剪贴板', 'success'))
  }

  const levelColor = (lvl: string) => {
    if (lvl === 'ERROR') return 'var(--danger)'
    if (lvl === 'WARN') return 'var(--warning)'
    if (lvl === 'DEBUG') return 'var(--text-muted)'
    return 'var(--text)'
  }

  return (
    <AnimatePresence>
      {debugOpen && (
        <motion.aside
          initial={{ x: 420, opacity: 0.6 }}
          animate={{ x: 0, opacity: 1 }}
          exit={{ x: 420, opacity: 0.6 }}
          transition={{ type: 'spring', stiffness: 440, damping: 38 }}
          className="fixed bottom-[80px] right-0 top-[50px] z-40 flex w-[410px] flex-col border-l border-[var(--separator)] bg-[var(--sidebar)] shadow-2xl backdrop-blur-xl"
        >
          <div className="flex items-center justify-between px-4 pb-2 pt-3">
            <span className="text-[14px] font-semibold text-[var(--text)]">调试控制台</span>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={copyAll}
                className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-[7px] px-2 text-[12px] font-medium text-[var(--text-sec)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
              >
                <Copy className="h-3.5 w-3.5" />
                复制
              </button>
              <button
                type="button"
                onClick={() => api.clearLogs()}
                className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-[7px] px-2 text-[12px] font-medium text-[var(--text-sec)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
              >
                <Trash2 className="h-3.5 w-3.5" />
                清除
              </button>
              <button
                type="button"
                onClick={() => setDebugOpen(false)}
                className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-[7px] text-[var(--text-sec)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5 px-4 pb-2.5">
            {LEVELS.map((lv) => {
              const active = filterLevel === lv
              return (
                <button
                  key={lv}
                  type="button"
                  onClick={() => setFilterLevel(lv)}
                  className={`cursor-pointer rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold transition-colors ${
                    active
                      ? 'border border-[var(--primary)] bg-[var(--primary-soft)] text-[var(--primary)]'
                      : 'border border-[var(--border)] bg-[var(--control)] text-[var(--text-sec)] hover:text-[var(--text)]'
                  }`}
                >
                  {lv}
                </button>
              )
            })}
          </div>

          <div className="px-4 pb-2.5">
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="筛选日志关键字…"
                className="h-8 w-full rounded-[8px] border border-[var(--border-strong)] bg-[var(--surface)] pl-8 pr-3 text-[12.5px] text-[var(--text)] outline-none placeholder:text-[var(--text-muted)] focus:border-[var(--primary)]"
              />
            </div>
          </div>

          <div className="mx-4 mb-4 flex-1 overflow-y-auto rounded-[10px] border border-[var(--border)] bg-[var(--surface-alt)] p-3 select-text">
            {filtered.length === 0 ? (
              <div className="flex h-full items-center justify-center text-[12.5px] text-[var(--text-muted)]">
                暂无日志记录
              </div>
            ) : (
              <div className="font-mono-code flex flex-col gap-1 text-[11.5px] leading-relaxed">
                {filtered.map((entry) => (
                  <div key={entry.id} className="break-all" style={{ color: levelColor(entry.level) }}>
                    <span className="opacity-60">[{entry.timestamp}]</span> [{entry.level}] {entry.message}
                  </div>
                ))}
                <div ref={bottomRef} />
              </div>
            )}
          </div>
        </motion.aside>
      )}
    </AnimatePresence>
  )
}
