import { useEffect, useRef, useState } from 'react'
import { AudioWaveform, Check, Mic } from 'lucide-react'
import type { LiveState } from '../../types'

const STAGES: { key: string; label: string }[] = [
  { key: 'waiting_audio', label: '等待发声' },
  { key: 'listening', label: '声纹采集' },
  { key: 'matching', label: '渐进匹配' },
  { key: 'fallback', label: '复检锁定' },
]

interface AcousticRadarProps {
  live: LiveState
  running: boolean
  canStart: boolean
  onOrbClick: () => void
}

export function AcousticRadar({ live, running, canStart, onOrbClick }: AcousticRadarProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const stateRef = useRef({ live, running, canStart })
  const barsRef = useRef<number[]>(new Array(48).fill(0))
  const peaksRef = useRef<number[]>(new Array(48).fill(0))
  const phaseRef = useRef(0)
  const [hovered, setHovered] = useState(false)

  useEffect(() => {
    stateRef.current = { live, running, canStart }
  }, [live, running, canStart])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    let raf = 0
    const cssW = 280
    const cssH = 200

    const draw = () => {
      const dpr = Math.min(2.5, window.devicePixelRatio || 1)
      if (canvas.width !== Math.round(cssW * dpr) || canvas.height !== Math.round(cssH * dpr)) {
        canvas.width = Math.round(cssW * dpr)
        canvas.height = Math.round(cssH * dpr)
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.clearRect(0, 0, cssW, cssH)

      const { live: cur, running: isRun } = stateRef.current
      const style = getComputedStyle(document.documentElement)
      const primary = style.getPropertyValue('--primary').trim() || '#fa2d48'
      const warning = style.getPropertyValue('--warning').trim() || '#f59e0b'
      const success = style.getPropertyValue('--success').trim() || '#22c55e'
      const borderStrong = style.getPropertyValue('--border-strong').trim() || 'rgba(128,128,128,0.2)'
      const textCol = style.getPropertyValue('--text').trim() || '#111'

      const accent = cur.stage === 'fallback' ? warning : cur.stage === 'completed' ? success : primary
      const cx = cssW / 2
      const cy = cssH / 2
      phaseRef.current += isRun ? 0.042 : 0.015

      // Update 48 mirrored radial FFT bars smoothly
      const bands = cur.spectrum_bands || []
      const bars = barsRef.current
      const peaks = peaksRef.current
      for (let i = 0; i < 48; i += 1) {
        let tgt = 0
        if (bands.length > 0 && isRun) {
          const half = 24
          const mirrored = i < half ? i : 47 - i
          const pos = (mirrored / (half - 1)) * (bands.length - 1)
          const idx = Math.floor(pos)
          const nxt = Math.min(bands.length - 1, idx + 1)
          const frac = pos - idx
          tgt = Math.max(0, Math.min(1, bands[idx] * (1 - frac) + bands[nxt] * frac))
        } else if (isRun && (cur.stage === 'listening' || cur.stage === 'matching')) {
          const fallbackFloor = cur.source === 'loopback' ? -92 : -62
          const fallbackSpan = cur.source === 'loopback' ? 76 : 52
          if (cur.level_db > fallbackFloor) {
            const norm = Math.max(0, Math.min(1, (cur.level_db - fallbackFloor) / fallbackSpan))
            tgt = norm * (0.4 + 0.6 * Math.abs(Math.sin(phaseRef.current * 1.9 + i * 0.42))) * 0.85
          }
        }
        const coeff = tgt > bars[i] ? 0.42 : 0.14
        bars[i] = bars[i] + (tgt - bars[i]) * coeff
        if (bars[i] < 0.004) bars[i] = 0
        peaks[i] = bars[i] >= peaks[i] ? bars[i] : Math.max(0, peaks[i] - 0.012)
      }

      // 1. Soft ambient glow
      const haloR = isRun ? 95 : 80
      const halo = ctx.createRadialGradient(cx, cy, 36, cx, cy, haloR)
      halo.addColorStop(0, accent + (isRun ? '2e' : '18'))
      halo.addColorStop(1, accent + '00')
      ctx.fillStyle = halo
      ctx.beginPath()
      ctx.arc(cx, cy, haloR, 0, Math.PI * 2)
      ctx.fill()

      // 2. Subtle concentric guide rings
      for (const [r, alpha] of [
        [64, 0.085],
        [82, 0.048],
      ] as const) {
        ctx.save()
        ctx.globalAlpha = alpha
        ctx.strokeStyle = textCol
        ctx.lineWidth = 1
        ctx.beginPath()
        ctx.arc(cx, cy, r, 0, Math.PI * 2)
        ctx.stroke()
        ctx.restore()
      }

      // 3. Expanding concentric pulse ripples while listening
      if (isRun && (cur.stage === 'waiting_audio' || cur.stage === 'listening' || cur.stage === 'matching')) {
        for (let k = 0; k < 2; k += 1) {
          const t = (phaseRef.current * 0.25 + k * 0.5) % 1
          const rr = 50 + t * 44
          ctx.save()
          ctx.globalAlpha = (1 - t) * 0.34
          ctx.strokeStyle = accent
          ctx.lineWidth = 1.5
          ctx.beginPath()
          ctx.arc(cx, cy, rr, 0, Math.PI * 2)
          ctx.stroke()
          ctx.restore()
        }
      }

      // 4. 48-bar radial FFT ring + peak dots
      if (isRun || bars.some((b) => b > 0.01)) {
        const innerR = 60
        const maxLen = 28
        for (let i = 0; i < 48; i += 1) {
          const angle = (i / 48) * Math.PI * 2 - Math.PI / 2
          const val = bars[i]
          const len = 2.5 + val * maxLen
          const cos = Math.cos(angle)
          const sin = Math.sin(angle)

          ctx.save()
          ctx.globalAlpha = 0.28 + 0.72 * val
          ctx.strokeStyle = accent
          ctx.lineWidth = 2.4
          ctx.lineCap = 'round'
          ctx.beginPath()
          ctx.moveTo(cx + cos * innerR, cy + sin * innerR)
          ctx.lineTo(cx + cos * (innerR + len), cy + sin * (innerR + len))
          ctx.stroke()
          ctx.restore()

          const pk = peaks[i]
          if (pk > 0.1) {
            const pr = innerR + 2.5 + pk * maxLen + 3.4
            ctx.save()
            ctx.globalAlpha = Math.min(0.95, pk)
            ctx.fillStyle = accent
            ctx.beginPath()
            ctx.arc(cx + cos * pr, cy + sin * pr, 1.35, 0, Math.PI * 2)
            ctx.fill()
            ctx.restore()
          }
        }
      }

      // 5. Countdown progress arc
      if (isRun || cur.stage === 'completed') {
        const arcR = 54.5
        ctx.strokeStyle = borderStrong
        ctx.lineWidth = 2.4
        ctx.beginPath()
        ctx.arc(cx, cy, arcR, 0, Math.PI * 2)
        ctx.stroke()

        const prog = Math.max(0, Math.min(1, cur.progress || 0))
        if (prog > 0.005) {
          ctx.strokeStyle = accent
          ctx.lineWidth = 2.8
          ctx.lineCap = 'round'
          ctx.beginPath()
          ctx.arc(cx, cy, arcR, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * prog)
          ctx.stroke()
        }
      }

      raf = requestAnimationFrame(draw)
    }

    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [])

  const order = STAGES.map((s) => s.key)
  const curIdx = order.indexOf(live.stage)
  const isLoopback = live.source === 'loopback'
  const silentCutoff = isLoopback ? -94.5 : -59.5
  const activeLvl = running && live.level_db > (isLoopback ? -88 : -50)
  const statusText =
    live.message || (canStart ? '点击中心按钮开始实时识曲' : '请先在「曲库管理」构建索引')
  const enabled = canStart || running
  const orbBg =
    !enabled && !running
      ? 'var(--control-hover)'
      : live.stage === 'fallback'
        ? 'var(--warning)'
        : live.stage === 'completed'
          ? 'var(--success)'
          : 'var(--primary)'

  return (
    <div className="flex w-full min-w-0 flex-col items-center gap-3">
      {/* Canvas + interactive tactile orb */}
      <div className="relative flex h-[200px] w-[280px] items-center justify-center">
        <canvas ref={canvasRef} className="pointer-events-none h-[200px] w-[280px]" />

        <button
          type="button"
          disabled={!enabled}
          onClick={onOrbClick}
          onMouseEnter={() => setHovered(true)}
          onMouseLeave={() => setHovered(false)}
          className="no-drag absolute flex h-[94px] w-[94px] flex-col items-center justify-center rounded-full text-white transition-transform duration-200 ease-out active:scale-[0.94] disabled:cursor-not-allowed"
          style={{
            background: `linear-gradient(160deg, color-mix(in srgb, ${orbBg} 88%, white), ${orbBg})`,
            transform: hovered && enabled ? 'scale(1.045)' : 'scale(1)',
            boxShadow: enabled
              ? `0 10px 26px -4px color-mix(in srgb, ${orbBg} 48%, transparent), inset 0 1px 1px rgba(255,255,255,0.35)`
              : 'inset 0 1px 1px rgba(255,255,255,0.2)',
            color: enabled ? '#ffffff' : 'var(--text-muted)',
          }}
        >
          {running ? (
            <>
              <span className="tabular-nums text-[18px] font-bold leading-tight">
                {live.stage === 'waiting_audio' ? '…' : `${live.elapsed_s.toFixed(1)}s`}
              </span>
              <span className="mt-0.5 text-[11px] font-medium text-white/90">
                {live.stage === 'waiting_audio' ? '等待发声' : '点击停止'}
              </span>
            </>
          ) : live.stage === 'completed' ? (
            <Check className="h-8 w-8" strokeWidth={2.6} />
          ) : live.source === 'mic' ? (
            <Mic className="h-8 w-8" strokeWidth={2.1} />
          ) : (
            <AudioWaveform className="h-8 w-8" strokeWidth={2.1} />
          )}
        </button>
      </div>

      {/* 4 compact stage pills */}
      <div className="flex flex-wrap items-center justify-center gap-1.5">
        {STAGES.map((st, idx) => {
          const isCur = idx === curIdx
          const isDone = curIdx > idx || live.stage === 'completed'
          return (
            <span
              key={st.key}
              className="rounded-full px-2 py-0.5 text-[11px] font-medium transition-colors"
              style={
                isCur
                  ? {
                      background: st.key === 'fallback' ? 'var(--warning-soft)' : 'var(--primary-soft)',
                      color: st.key === 'fallback' ? 'var(--warning)' : 'var(--primary)',
                      boxShadow: `inset 0 0 0 1px ${st.key === 'fallback' ? 'var(--warning)' : 'var(--primary)'}`,
                      fontWeight: 600,
                    }
                  : isDone
                    ? { background: 'var(--success-soft)', color: 'var(--success)' }
                    : { background: 'var(--control)', color: 'var(--text-muted)' }
              }
            >
              {st.label}
            </span>
          )
        })}
      </div>

      {/* dB readout + status line */}
      <div className="flex w-full min-w-0 items-center justify-center gap-2 px-1">
        <span
          className="tabular-nums shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-medium"
          style={{
            background: activeLvl ? 'var(--success-soft)' : 'var(--control)',
            color: activeLvl ? 'var(--success)' : 'var(--text-sec)',
            borderColor: 'var(--border)',
          }}
        >
          {live.level_db <= silentCutoff ? '静音' : `${Math.round(live.level_db)} dB`}
        </span>
        <span
          title={statusText}
          className="min-w-0 truncate text-[12.5px] font-medium text-[var(--text-sec)]"
        >
          {statusText}
        </span>
      </div>

      {/* Live leading candidate pill */}
      {running && live.leading_title && (
        <div className="mac-card inline-flex max-w-full min-w-0 items-center gap-2 rounded-full px-3 py-1 text-[12px]">
          <span
            className="h-2 w-2 shrink-0 rounded-full"
            style={{ background: live.leading_confident ? 'var(--success)' : 'var(--primary)' }}
          />
          <span
            title={live.leading_title}
            className="min-w-0 truncate font-medium text-[var(--text)]"
          >
            {live.leading_confident ? '疑似锁定：' : '当前领先：'}
            {live.leading_title}
          </span>
          <span
            className="tabular-nums shrink-0 font-semibold"
            style={{ color: live.leading_confident ? 'var(--success)' : 'var(--primary)' }}
          >
            {live.leading_score.toFixed(1)} 分
          </span>
        </div>
      )}
    </div>
  )
}
