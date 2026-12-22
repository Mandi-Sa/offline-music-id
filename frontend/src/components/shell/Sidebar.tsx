import { motion } from 'framer-motion'
import { AudioWaveform, Home, Library, Loader2, Settings } from 'lucide-react'
import { useApp } from '../../hooks/useAppStore'
import { formatCompactNumber } from '../../lib/api'
import type { NavPage } from '../../types'

const MAIN_NAV: { id: NavPage; label: string; icon: typeof Home }[] = [
  { id: 'home', label: '首页', icon: Home },
  { id: 'library', label: '曲库管理', icon: Library },
  { id: 'recognize', label: '识曲查询', icon: AudioWaveform },
]

const PREF_NAV: { id: NavPage; label: string; icon: typeof Settings }[] = [
  { id: 'settings', label: '系统配置', icon: Settings },
]

export function Sidebar() {
  const { state, page, setPage } = useApp()
  const collapsed = state?.preferences.sidebar_collapsed ?? false
  const activeTask = state?.active_task ?? null
  const locked = activeTask === 'build' || activeTask === 'query' || activeTask === 'live_query'
  const busyPage: NavPage | null =
    activeTask === 'build' || activeTask === 'inspect'
      ? 'library'
      : activeTask === 'query' || activeTask === 'live_query'
        ? 'recognize'
        : null

  const lib = state?.library
  let dotColor = 'var(--text-muted)'
  let libTitle = '未选择曲库'
  let libSub = '点击设置本地曲库'
  if (lib?.dir) {
    libTitle = lib.name || lib.dir
    if (activeTask === 'build') {
      dotColor = 'var(--primary)'
      libSub = '正在构建指纹索引…'
    } else if (activeTask === 'inspect' || !lib.info) {
      dotColor = 'var(--primary)'
      libSub = '正在检查曲库…'
    } else if (lib.info.empty_library) {
      dotColor = 'var(--text-sec)'
      libSub = '目录下暂无音频文件'
    } else if (!lib.info.index_exists) {
      dotColor = 'var(--danger)'
      libSub = `${formatCompactNumber(lib.info.file_count)} 个文件 · 待建索引`
    } else if (lib.info.needs_update) {
      dotColor = 'var(--warning)'
      libSub = `${formatCompactNumber(lib.info.song_count)} 首 · 建议增量更新`
    } else {
      dotColor = 'var(--success)'
      libSub = `${formatCompactNumber(lib.info.song_count)} 首 · 索引正常`
    }
  }

  const renderGroup = (items: typeof MAIN_NAV) =>
    items.map((item) => {
      const Icon = item.icon
      const active = page === item.id
      const isBusy = busyPage === item.id
      return (
        <button
          key={item.id}
          type="button"
          disabled={locked && !active}
          title={item.label}
          onClick={() => !locked && setPage(item.id)}
          className={`no-drag relative flex h-[36px] w-full items-center rounded-[9px] transition-colors duration-150 ${
            collapsed ? 'justify-center px-0' : 'gap-2.5 px-2.5'
          } ${
            active
              ? 'font-semibold text-[var(--primary)]'
              : locked
                ? 'cursor-not-allowed text-[var(--text-muted)] opacity-55'
                : 'cursor-pointer font-medium text-[var(--text-sec)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]'
          }`}
        >
          {active && (
            <motion.span
              layoutId="sidebar-active-pill"
              transition={{ type: 'spring', stiffness: 520, damping: 38 }}
              className="absolute inset-0 rounded-[9px] bg-[var(--sidebar-selected)]"
            />
          )}
          <Icon className="relative z-10 h-[17px] w-[17px] shrink-0" strokeWidth={active ? 2.2 : 1.9} />
          {!collapsed && <span className="relative z-10 truncate text-[13.5px]">{item.label}</span>}
          {!collapsed && isBusy && (
            <Loader2 className="relative z-10 ml-auto h-3.5 w-3.5 shrink-0 animate-spin text-[var(--primary)]" />
          )}
        </button>
      )
    })

  return (
    <motion.aside
      animate={{ width: collapsed ? 68 : 220 }}
      transition={{ type: 'spring', stiffness: 460, damping: 38 }}
      className="flex h-full shrink-0 flex-col border-r border-[var(--separator)] bg-[var(--sidebar)]"
    >
      {/* Top 50px brand drag zone flush with toolbar */}
      <div
        className={`pywebview-drag-region flex h-[50px] shrink-0 items-center ${
          collapsed ? 'justify-center px-2' : 'gap-2.5 px-4'
        }`}
      >
        <div
          className="flex h-[26px] w-[26px] shrink-0 items-center justify-center rounded-[7px] text-white shadow-sm"
          style={{ background: 'var(--primary)' }}
        >
          <AudioWaveform className="h-[15px] w-[15px]" strokeWidth={2.4} />
        </div>
        {!collapsed && (
          <span className="truncate text-[15px] font-bold tracking-[-0.02em] text-[var(--text)]">
            Music-ID
          </span>
        )}
      </div>

      {/* Navigation groups */}
      <nav className="flex flex-1 flex-col gap-0.5 overflow-hidden px-2.5 pt-2">
        {!collapsed && (
          <div className="px-2.5 pb-1 pt-1 text-[11.5px] font-semibold tracking-[0.02em] text-[var(--text-muted)]">
            发现与曲库
          </div>
        )}
        {renderGroup(MAIN_NAV)}

        <div className="h-3" />
        {!collapsed && (
          <div className="px-2.5 pb-1 pt-1 text-[11.5px] font-semibold tracking-[0.02em] text-[var(--text-muted)]">
            偏好
          </div>
        )}
        {renderGroup(PREF_NAV)}
      </nav>

      {/* Bottom elevated library status card */}
      <div className="p-2.5">
        <button
          type="button"
          disabled={locked}
          title={`${libTitle} · ${libSub}`}
          onClick={() => !locked && setPage('library')}
          className={`no-drag mac-card flex w-full cursor-pointer items-center rounded-[11px] text-left transition-colors duration-150 hover:bg-[var(--surface-hover)] disabled:cursor-not-allowed disabled:opacity-60 ${
            collapsed ? 'h-[40px] justify-center p-0' : 'gap-2.5 px-3 py-2.5'
          }`}
        >
          <span
            className="h-2 w-2 shrink-0 rounded-full"
            style={{ background: dotColor, boxShadow: `0 0 0 3px color-mix(in srgb, ${dotColor} 18%, transparent)` }}
          />
          {!collapsed && (
            <div className="min-w-0 flex-1">
              <div className="truncate text-[12.5px] font-semibold text-[var(--text)]">{libTitle}</div>
              <div className="truncate text-[11.5px] text-[var(--text-sec)]">{libSub}</div>
            </div>
          )}
        </button>
      </div>
    </motion.aside>
  )
}
