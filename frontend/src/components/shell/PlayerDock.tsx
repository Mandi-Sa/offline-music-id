import { useRef, useState } from 'react'
import { Pause, Play, RotateCcw, Square, Terminal, Volume2, VolumeX } from 'lucide-react'
import { useApp } from '../../hooks/useAppStore'
import { formatMmss } from '../../lib/api'
import { Artwork } from '../ui/Artwork'
import { MacSlider } from '../ui/MacSlider'
import { MiddleTruncate } from '../ui/MiddleTruncate'

export function PlayerDock() {
  const {
    player,
    togglePlayPause,
    stopPlayback,
    seekTo,
    replayMatch,
    setVolume,
    toggleMute,
    debugOpen,
    setDebugOpen,
  } = useApp()

  const trackRef = useRef<HTMLDivElement | null>(null)
  const [hoverRatio, setHoverRatio] = useState<number | null>(null)
  const [dragging, setDragging] = useState(false)

  const progressRatio = player.duration > 0 ? Math.max(0, Math.min(1, player.currentTime / player.duration)) : 0
  const hasMatchRegion =
    player.matchStart != null && player.matchEnd != null && player.duration > 0.1 && player.matchEnd > player.matchStart
  const matchLeftPct = hasMatchRegion ? Math.min(100, (player.matchStart! / player.duration) * 100) : 0
  const matchWidthPct = hasMatchRegion
    ? Math.max(2, Math.min(100 - matchLeftPct, ((player.matchEnd! - player.matchStart!) / player.duration) * 100))
    : 0

  const ratioFromClientX = (clientX: number) => {
    const rect = trackRef.current?.getBoundingClientRect()
    if (!rect || rect.width <= 0) return 0
    return Math.max(0, Math.min(1, (clientX - rect.left) / rect.width))
  }

  return (
    <footer className="grid h-[80px] shrink-0 grid-cols-[264px_minmax(0,1fr)_264px] items-center gap-4 border-t border-[var(--separator)] bg-[var(--dock)] px-4 backdrop-blur-xl">
      {/* Left: Track artwork & info */}
      <div className="flex min-w-0 items-center gap-3">
        <Artwork
          seed={player.title}
          path={player.path}
          size={44}
          playing={player.isPlaying}
          rounded="rounded-[9px]"
        />
        <div className="min-w-0 flex-1">
          <MiddleTruncate
            text={player.title}
            approxCharPx={7.8}
            className="text-[13.5px] font-semibold text-[var(--text)]"
          />
          <div className="truncate text-[12px] text-[var(--text-muted)]">{player.subtitle}</div>
        </div>
      </div>

      {/* Center: Dead-center transport controls + interactive seek bar */}
      <div className="flex min-w-0 flex-col items-center justify-center gap-1.5">
        <div className="flex items-center justify-center gap-3">
          {/* Left mirror slot: jump back to match start */}
          <button
            type="button"
            title="跳回匹配起点"
            onClick={replayMatch}
            className={`flex h-7 w-7 items-center justify-center rounded-full text-[var(--text-sec)] transition-colors hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)] ${
              player.matchStart != null ? 'cursor-pointer opacity-100' : 'pointer-events-none opacity-0'
            }`}
          >
            <RotateCcw className="h-[14px] w-[14px]" strokeWidth={2} />
          </button>

          {/* Primary Play / Pause circular button */}
          <button
            type="button"
            title="播放 / 暂停 (Space)"
            disabled={!player.path}
            onClick={togglePlayPause}
            className="flex h-[36px] w-[36px] cursor-pointer items-center justify-center rounded-full text-white shadow-sm transition-transform duration-150 hover:scale-[1.04] active:scale-[0.96] disabled:cursor-default disabled:opacity-45"
            style={{ background: 'var(--primary)' }}
          >
            {player.isPlaying ? (
              <Pause className="h-4 w-4 fill-current" />
            ) : (
              <Play className="ml-0.5 h-4 w-4 fill-current" />
            )}
          </button>

          {/* Stop button */}
          <button
            type="button"
            title="停止"
            disabled={!player.path}
            onClick={stopPlayback}
            className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-full text-[var(--text-sec)] transition-colors hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)] disabled:cursor-default disabled:opacity-40"
          >
            <Square className="h-3 w-3 fill-current" />
          </button>
        </div>

        {/* Flanked seek bar */}
        <div className="flex w-full max-w-[540px] items-center gap-2.5">
          <span className="tabular-nums w-[38px] shrink-0 text-right text-[11.5px] font-medium text-[var(--text-sec)]">
            {formatMmss(player.currentTime)}
          </span>

          <div
            ref={trackRef}
            onPointerEnter={(e) => setHoverRatio(ratioFromClientX(e.clientX))}
            onPointerMove={(e) => {
              const r = ratioFromClientX(e.clientX)
              setHoverRatio(r)
              if (dragging && player.duration > 0) {
                seekTo(r * player.duration)
              }
            }}
            onPointerLeave={() => {
              setHoverRatio(null)
              setDragging(false)
            }}
            onPointerDown={(e) => {
              if (!player.duration) return
              e.currentTarget.setPointerCapture(e.pointerId)
              setDragging(true)
              seekTo(ratioFromClientX(e.clientX) * player.duration)
            }}
            onPointerUp={(e) => {
              if (dragging) {
                e.currentTarget.releasePointerCapture(e.pointerId)
                setDragging(false)
              }
            }}
            className="group relative flex h-5 flex-1 cursor-pointer items-center"
          >
            {/* Hover timestamp tooltip */}
            {hoverRatio != null && player.duration > 0 && (
              <div
                className="mac-popover pointer-events-none absolute -top-5 -translate-x-1/2 rounded-[6px] px-1.5 py-0.5 text-[10.5px] font-semibold text-[var(--text)] tabular-nums"
                style={{ left: `${hoverRatio * 100}%` }}
              >
                {formatMmss(hoverRatio * player.duration)}
              </div>
            )}

            {/* Base groove */}
            <div className="relative h-[4px] w-full overflow-hidden rounded-full bg-[var(--control-hover)] transition-all duration-150 group-hover:h-[5.5px]">
              {/* Matched excerpt region */}
              {hasMatchRegion && (
                <div
                  className="absolute inset-y-0 rounded-full opacity-55"
                  style={{
                    left: `${matchLeftPct}%`,
                    width: `${matchWidthPct}%`,
                    background: 'var(--success)',
                  }}
                />
              )}
              {/* Played progress fill */}
              <div
                className="absolute inset-y-0 left-0 rounded-full"
                style={{ width: `${progressRatio * 100}%`, background: 'var(--primary)' }}
              />
            </div>

            {/* Circular thumb */}
            <span
              className="pointer-events-none absolute h-[11px] w-[11px] -translate-x-1/2 rounded-full border border-[var(--border-strong)] bg-white transition-transform duration-150 group-hover:scale-125"
              style={{
                left: `${progressRatio * 100}%`,
                boxShadow: '0 1px 3px rgba(0, 0, 0, 0.25)',
              }}
            />
          </div>

          <span className="tabular-nums w-[38px] shrink-0 text-left text-[11.5px] font-medium text-[var(--text-sec)]">
            {formatMmss(player.duration)}
          </span>
        </div>
      </div>

      {/* Right: Volume & quick debug */}
      <div className="flex items-center justify-end gap-2">
        <button
          type="button"
          title="静音 / 取消静音"
          onClick={toggleMute}
          className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-[7px] text-[var(--text-sec)] transition-colors hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
        >
          {player.muted || player.volume === 0 ? (
            <VolumeX className="h-4 w-4" strokeWidth={1.9} />
          ) : (
            <Volume2 className="h-4 w-4" strokeWidth={1.9} />
          )}
        </button>

        <div className="w-[96px]">
          <MacSlider
            value={player.muted ? 0 : Math.round(player.volume * 100)}
            min={0}
            max={100}
            step={1}
            thumbSize="sm"
            accentTrack={false}
            onChange={(v) => setVolume(v / 100)}
          />
        </div>

        <button
          type="button"
          title="调试控制台 (Ctrl+`)"
          onClick={() => setDebugOpen(!debugOpen)}
          className={`ml-1 flex h-7 w-7 cursor-pointer items-center justify-center rounded-[7px] transition-colors ${
            debugOpen
              ? 'bg-[var(--primary-soft)] text-[var(--primary)]'
              : 'text-[var(--text-sec)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]'
          }`}
        >
          <Terminal className="h-[15px] w-[15px]" strokeWidth={1.9} />
        </button>
      </div>
    </footer>
  )
}
