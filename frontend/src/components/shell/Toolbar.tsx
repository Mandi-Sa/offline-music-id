import { useState } from 'react'
import { Copy, Minus, PanelLeft, Square, Terminal, X } from 'lucide-react'
import { useApp } from '../../hooks/useAppStore'
import { api, desktopBridge } from '../../lib/api'
import type { NavPage } from '../../types'

const PAGE_TITLES: Record<NavPage, string> = {
  home: '首页',
  library: '曲库管理',
  recognize: '识曲查询',
  settings: '系统配置',
}

export function Toolbar() {
  const { state, page, debugOpen, setDebugOpen, unreadDebug } = useApp()
  const [maximized, setMaximized] = useState(false)
  const collapsed = state?.preferences.sidebar_collapsed ?? false

  const toggleSidebar = () => {
    api.patchPreferences({ sidebar_collapsed: !collapsed }).catch(() => {})
  }

  const handleToggleMax = async () => {
    const next = await desktopBridge.toggleMaximize()
    if (typeof next === 'boolean') setMaximized(next)
  }

  return (
    <header
      onDoubleClick={(e) => {
        if ((e.target as HTMLElement).closest('.no-drag')) return
        handleToggleMax()
      }}
      className="pywebview-drag-region flex h-[50px] shrink-0 items-center justify-between border-b border-[var(--separator)] bg-[var(--toolbar)] px-3.5 backdrop-blur-md"
    >
      <div className="flex items-center gap-2">
        <button
          type="button"
          title="显示或隐藏侧边栏"
          onClick={toggleSidebar}
          className="no-drag flex h-7 w-8 cursor-pointer items-center justify-center rounded-[7px] text-[var(--text-sec)] transition-colors hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
        >
          <PanelLeft className="h-[16px] w-[16px]" strokeWidth={1.85} />
        </button>
        <h1 className="text-[16px] font-bold tracking-[-0.02em] text-[var(--text)]">{PAGE_TITLES[page]}</h1>
      </div>

      <div className="no-drag flex items-center gap-1">
        <button
          type="button"
          title="调试控制台 (Ctrl+`)"
          onClick={() => setDebugOpen(!debugOpen)}
          className={`relative flex h-7 w-8 cursor-pointer items-center justify-center rounded-[7px] transition-colors ${
            debugOpen
              ? 'bg-[var(--primary-soft)] text-[var(--primary)]'
              : 'text-[var(--text-sec)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]'
          }`}
        >
          <Terminal className="h-[15px] w-[15px]" strokeWidth={1.9} />
          {unreadDebug && !debugOpen && (
            <span className="absolute right-1.5 top-1.5 h-[7px] w-[7px] rounded-full bg-[var(--danger)] ring-2 ring-[var(--canvas)]" />
          )}
        </button>

        {/* Minimal Windows window controls */}
        <div className="ml-1.5 flex items-center gap-0.5">
          <button
            type="button"
            title="最小化"
            onClick={() => desktopBridge.minimize()}
            className="flex h-7 w-9 cursor-pointer items-center justify-center rounded-[6px] text-[var(--text-sec)] transition-colors hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
          >
            <Minus className="h-3.5 w-3.5" strokeWidth={1.9} />
          </button>
          <button
            type="button"
            title={maximized ? '还原' : '最大化'}
            onClick={handleToggleMax}
            className="flex h-7 w-9 cursor-pointer items-center justify-center rounded-[6px] text-[var(--text-sec)] transition-colors hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
          >
            {maximized ? (
              <Copy className="h-3 w-3 rotate-90" strokeWidth={1.9} />
            ) : (
              <Square className="h-3 w-3" strokeWidth={1.9} />
            )}
          </button>
          <button
            type="button"
            title="关闭"
            onClick={() => desktopBridge.close()}
            className="flex h-7 w-9 cursor-pointer items-center justify-center rounded-[6px] text-[var(--text-sec)] transition-colors hover:bg-[#E81123] hover:text-white"
          >
            <X className="h-4 w-4" strokeWidth={1.9} />
          </button>
        </div>
      </div>
    </header>
  )
}
