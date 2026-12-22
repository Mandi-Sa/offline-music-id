import { useCallback, useEffect, useState } from 'react'
import { Copy, Folder, FolderOpen, Play, Search, Square, Wrench } from 'lucide-react'
import { useApp } from '../hooks/useAppStore'
import {
  api,
  desktopBridge,
  formatCompactNumber,
  formatFileSize,
  formatMmss,
} from '../lib/api'
import type { SongRow } from '../types'
import { MacSelect } from '../components/ui/MacSelect'
import { MacSwitch } from '../components/ui/MacSwitch'
import { MiddleTruncate } from '../components/ui/MiddleTruncate'

export function LibraryPage() {
  const { state, playTrack, pushToast } = useApp()
  const [forceRebuild, setForceRebuild] = useState(false)
  const [search, setSearch] = useState('')
  const [sortBy, setSortBy] = useState('path')
  const [songs, setSongs] = useState<SongRow[]>([])
  const [totalSongs, setTotalSongs] = useState(0)

  const lib = state?.library
  const info = lib?.info
  const build = state?.build
  const active = state?.active_task
  const busy = active !== null && active !== undefined
  const inspecting = Boolean(lib?.dir && active !== 'build' && (!info || active === 'inspect'))

  const loadSongs = useCallback(async () => {
    if (!lib?.dir || !info?.index_exists) {
      setSongs([])
      setTotalSongs(0)
      return
    }
    try {
      const res = await api.listSongs(search.trim(), sortBy, 120, 0)
      setSongs(res.rows)
      setTotalSongs(res.total)
    } catch {
      // ignore transient error
    }
  }, [lib?.dir, info?.index_exists, info?.song_count, search, sortBy])

  useEffect(() => {
    const timer = window.setTimeout(loadSongs, 160)
    return () => window.clearTimeout(timer)
  }, [loadSongs])

  const pickFolder = async () => {
    const picked = await desktopBridge.pickFolder()
    if (!picked) return
    try {
      await api.selectLibrary(picked)
    } catch (err) {
      pushToast(String((err as Error).message || err), 'danger')
    }
  }

  const startBuild = async () => {
    try {
      await api.startBuild(forceRebuild)
    } catch (err) {
      pushToast(String((err as Error).message || err), 'warning')
    }
  }

  let healthText = '未设置'
  let healthColor = 'var(--text-muted)'
  let staleHint = ''
  if (lib?.dir && info && !inspecting) {
    if (info.empty_library) {
      healthText = '曲库为空'
      healthColor = 'var(--text-sec)'
    } else if (!info.index_exists) {
      healthText = '缺失索引'
      healthColor = 'var(--danger)'
      staleHint = '尚未建立索引，点击下方「开始构建索引」即可开始。'
    } else if (info.needs_update) {
      healthText = '建议更新'
      healthColor = 'var(--warning)'
      staleHint = `索引需要更新：${info.stale_reason || '曲库内容已变更'}`
    } else {
      healthText = '状态正常'
      healthColor = 'var(--success)'
    }
  }

  const statusColor =
    build?.level === 'success'
      ? 'var(--success)'
      : build?.level === 'warning'
        ? 'var(--warning)'
        : build?.level === 'danger'
          ? 'var(--danger)'
          : 'var(--text-sec)'

  const recentOptions = (lib?.recent ?? []).map((p) => {
    const segs = p.split(/[\\/]/)
    return { value: p, label: segs[segs.length - 1] || p }
  })

  return (
    <div className="flex h-full flex-col gap-3.5 overflow-hidden px-7 py-5">
      {/* Top Path Bar */}
      <div className="mac-card flex shrink-0 items-center gap-3 rounded-[13px] px-4 py-3">
        <button
          type="button"
          disabled={busy}
          onClick={pickFolder}
          className="inline-flex h-[34px] shrink-0 cursor-pointer items-center gap-2 rounded-[8px] border border-[var(--border-strong)] bg-[var(--surface)] px-3.5 text-[13px] font-medium text-[var(--text)] hover:bg-[var(--surface-hover)] disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Folder className="h-4 w-4" strokeWidth={2} />
          选择文件夹
        </button>

        <div className="min-w-0 flex-1">
          <MiddleTruncate
            text={`当前路径: ${lib?.dir || '未选择'}`}
            approxCharPx={7.2}
            className="text-[13px] text-[var(--text-sec)]"
          />
        </div>

        {recentOptions.length > 0 && (
          <div className="w-[176px] shrink-0">
            <MacSelect
              value={lib?.dir || ''}
              options={recentOptions}
              disabled={busy}
              placeholder="历史曲库…"
              onValueChange={(v) => api.selectLibrary(v).catch((err) => pushToast(String(err.message), 'danger'))}
            />
          </div>
        )}

        <button
          type="button"
          disabled={!lib?.dir}
          onClick={() => lib?.dir && desktopBridge.openFolder(lib.dir)}
          className="inline-flex h-[34px] shrink-0 cursor-pointer items-center gap-1.5 rounded-[8px] px-2.5 text-[12.5px] font-medium text-[var(--text-sec)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)] disabled:cursor-not-allowed disabled:opacity-40"
        >
          <FolderOpen className="h-4 w-4" strokeWidth={1.9} />
          打开目录
        </button>
      </div>

      {/* 4-cell KPI strip */}
      <div className="grid shrink-0 grid-cols-4 gap-3">
        {inspecting ? (
          Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="mac-card h-[80px] animate-pulse rounded-[13px] p-4">
              <div className="h-3 w-20 rounded bg-[var(--control)]" />
              <div className="mt-3 h-6 w-14 rounded bg-[var(--control-hover)]" />
            </div>
          ))
        ) : (
          <>
            <div className="mac-card rounded-[13px] px-4 py-3.5">
              <div className="text-[12px] font-medium text-[var(--text-sec)]">音频文件总数</div>
              <div className="tabular-nums mt-1 text-[22px] font-bold tracking-[-0.02em] text-[var(--text)]">
                {formatCompactNumber(info?.file_count ?? 0)}
              </div>
            </div>
            <div className="mac-card rounded-[13px] px-4 py-3.5">
              <div className="text-[12px] font-medium text-[var(--text-sec)]">已索引曲目</div>
              <div className="tabular-nums mt-1 text-[22px] font-bold tracking-[-0.02em] text-[var(--text)]">
                {formatCompactNumber(info?.song_count ?? 0)}
              </div>
            </div>
            <div className="mac-card rounded-[13px] px-4 py-3.5">
              <div className="text-[12px] font-medium text-[var(--text-sec)]">声纹指纹规模</div>
              <div className="tabular-nums mt-1 text-[22px] font-bold tracking-[-0.02em] text-[var(--text)]">
                {formatCompactNumber(info?.fingerprint_count ?? 0)}
              </div>
            </div>
            <div className="mac-card rounded-[13px] px-4 py-3.5">
              <div className="text-[12px] font-medium text-[var(--text-sec)]">索引健康度</div>
              <div className="mt-1 text-[21px] font-bold tracking-[-0.02em]" style={{ color: healthColor }}>
                {healthText}
              </div>
            </div>
          </>
        )}
      </div>

      {staleHint && (
        <div className="shrink-0 px-1 text-[12.5px] font-medium text-[var(--warning)]">{staleHint}</div>
      )}

      {/* Index build console */}
      <div className="mac-card flex shrink-0 flex-col gap-3 rounded-[13px] px-4 py-3.5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-[14px] font-bold text-[var(--text)]">索引构建控制台</span>
          {build?.meta_text && (
            <span className="tabular-nums text-[12px] font-medium text-[var(--text-sec)]">{build.meta_text}</span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <MacSwitch
            checked={forceRebuild}
            onCheckedChange={setForceRebuild}
            disabled={busy}
            label="强制重建索引"
          />

          <button
            type="button"
            disabled={busy || !lib?.dir}
            onClick={startBuild}
            className="inline-flex h-[34px] cursor-pointer items-center gap-1.5 rounded-[8px] px-4 text-[13px] font-semibold text-white transition-opacity hover:opacity-92 disabled:cursor-not-allowed disabled:bg-[var(--control)] disabled:text-[var(--text-muted)] disabled:border disabled:border-[var(--border)]"
            style={!busy && lib?.dir ? { background: 'var(--primary)' } : undefined}
          >
            <Wrench className="h-3.5 w-3.5" strokeWidth={2.2} />
            开始构建索引
          </button>

          <button
            type="button"
            disabled={active !== 'build'}
            onClick={() => api.stopTask()}
            className="inline-flex h-[34px] cursor-pointer items-center gap-1.5 rounded-[8px] px-3.5 text-[13px] font-semibold transition-colors disabled:cursor-not-allowed disabled:border disabled:border-[var(--border)] disabled:bg-[var(--control)] disabled:text-[var(--text-muted)]"
            style={
              active === 'build'
                ? { background: 'var(--danger-soft)', color: 'var(--danger)' }
                : undefined
            }
          >
            <Square className="h-3 w-3 fill-current" />
            停止
          </button>
        </div>

        <div className="h-[6px] w-full overflow-hidden rounded-full bg-[var(--control-hover)]">
          <div
            className="h-full rounded-full transition-all duration-200"
            style={{
              width: `${Math.round((build?.progress ?? 0) * 100)}%`,
              background: 'var(--primary)',
            }}
          />
        </div>

        <div className="flex items-center justify-between gap-3">
          <span className="truncate text-[12.5px] font-medium" style={{ color: statusColor }}>
            {build?.message || '准备就绪'}
          </span>
          {(build?.failures.length ?? 0) > 0 && (
            <button
              type="button"
              onClick={() => {
                const txt = (build?.failures ?? []).map((f) => `${f.file}: ${f.error}`).join('\n')
                navigator.clipboard?.writeText(txt).then(() => pushToast('已复制失败报告', 'success'))
              }}
              className="inline-flex shrink-0 cursor-pointer items-center gap-1 text-[12px] font-medium text-[var(--warning)] hover:underline"
            >
              <Copy className="h-3.5 w-3.5" />
              复制 {build?.failures.length} 条失败记录
            </button>
          )}
        </div>
      </div>

      {/* Flex-1 Indexed Songs Browser (internally scrollable, pinned header) */}
      <div className="mac-card flex min-h-0 flex-1 flex-col overflow-hidden rounded-[13px] px-4 py-3.5">
        <div className="mb-2.5 flex shrink-0 flex-wrap items-center gap-2.5">
          <span className="text-[14px] font-bold text-[var(--text)]">已索引曲目浏览器</span>
          <span className="tabular-nums text-[12px] text-[var(--text-muted)]">
            {totalSongs <= songs.length
              ? `共 ${totalSongs.toLocaleString()} 首`
              : `显示 ${songs.length} / ${totalSongs.toLocaleString()} 首`}
          </span>

          <div className="ml-auto flex items-center gap-2">
            <div className="relative w-[220px]">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索歌名或路径…"
                className="h-[34px] w-full rounded-[9px] border border-[var(--border-strong)] bg-[var(--surface)] pl-8 pr-3 text-[12.5px] text-[var(--text)] outline-none placeholder:text-[var(--text-muted)] focus:border-[var(--primary)]"
              />
            </div>

            <div className="w-[144px]">
              <MacSelect
                value={sortBy}
                onValueChange={setSortBy}
                options={[
                  { value: 'path', label: '按路径排序' },
                  { value: 'duration', label: '按时长排序' },
                  { value: 'fingerprint_count', label: '按指纹数排序' },
                ]}
              />
            </div>
          </div>
        </div>

        {songs.length > 0 && (
          <div className="grid shrink-0 grid-cols-[48px_minmax(0,2fr)_minmax(0,1fr)_54px_76px_72px_34px] items-center gap-2.5 border-b border-[var(--separator)] px-2.5 pb-1.5 text-[11.5px] font-medium text-[var(--text-muted)]">
            <span className="text-center">格式</span>
            <span>曲目名称</span>
            <span>艺术家 / 目录</span>
            <span className="text-right">时长</span>
            <span className="text-right">指纹数</span>
            <span className="text-right">大小</span>
            <span />
          </div>
        )}

        <div className="mt-1 min-h-0 flex-1 overflow-y-auto overflow-x-hidden pr-0.5">
          {songs.length === 0 ? (
            <div className="flex h-full items-center justify-center text-[13px] text-[var(--text-muted)]">
              {totalSongs === 0 ? '暂无已索引曲目' : '未找到匹配曲目'}
            </div>
          ) : (
            <div className="flex flex-col gap-0.5">
              {songs.map((row, idx) => (
                <div
                  key={row.path}
                  className={`grid grid-cols-[48px_minmax(0,2fr)_minmax(0,1fr)_54px_76px_72px_34px] items-center gap-2.5 rounded-[8px] px-2.5 py-1.5 transition-colors hover:bg-[var(--surface-hover)] ${
                    idx % 2 === 0 ? 'bg-[var(--surface-alt)]/70' : ''
                  }`}
                >
                  <span className="rounded-[5px] bg-[var(--control)] py-0.5 text-center text-[10.5px] font-semibold text-[var(--text-sec)]">
                    {row.ext_badge}
                  </span>
                  <MiddleTruncate
                    text={row.title}
                    approxCharPx={7.8}
                    className="text-[13px] font-medium text-[var(--text)]"
                  />
                  <span className="truncate text-[12px] text-[var(--text-muted)]">{row.artist_or_folder}</span>
                  <span className="tabular-nums text-right text-[12px] text-[var(--text-sec)]">
                    {formatMmss(row.duration)}
                  </span>
                  <span className="tabular-nums text-right text-[12px] text-[var(--text-muted)]">
                    {formatCompactNumber(row.fingerprint_count)}
                  </span>
                  <span className="tabular-nums text-right text-[12px] text-[var(--text-muted)]">
                    {formatFileSize(row.file_size)}
                  </span>
                  <button
                    type="button"
                    title="试听"
                    onClick={() => playTrack(row.path, { title: row.title, subtitle: row.artist_or_folder })}
                    className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-full text-[var(--text-sec)] transition-colors hover:bg-[var(--control-hover)] hover:text-[var(--text)]"
                  >
                    <Play className="ml-0.5 h-3.5 w-3.5 fill-current" />
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
