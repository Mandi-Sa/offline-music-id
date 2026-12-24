import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import * as Tooltip from '@radix-ui/react-tooltip'

let measureCanvas: HTMLCanvasElement | null = null

function measureTextWidth(text: string, font: string): number {
  if (!measureCanvas) {
    measureCanvas = document.createElement('canvas')
  }
  const ctx = measureCanvas.getContext('2d')
  if (!ctx) return text.length * 8
  ctx.font = font
  return ctx.measureText(text).width
}

function fitMiddleElide(text: string, maxWidthPx: number, font: string): string {
  if (!text || maxWidthPx <= 0) return text
  if (measureTextWidth(text, font) <= maxWidthPx) return text
  const ellipsis = '…'
  const ellW = measureTextWidth(ellipsis, font)
  const budget = Math.max(0, maxWidthPx - ellW)
  if (budget <= 0) return ellipsis

  // Binary search maximum total kept characters that strictly fit inside budget.
  let lo = 2
  let hi = text.length - 1
  let best = `${text.slice(0, 1)}${ellipsis}${text.slice(-1)}`
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    const head = Math.ceil(mid * 0.56)
    const tail = mid - head
    const candidate = `${text.slice(0, head)}${ellipsis}${tail > 0 ? text.slice(text.length - tail) : ''}`
    if (measureTextWidth(candidate, font) <= maxWidthPx) {
      best = candidate
      lo = mid + 1
    } else {
      hi = mid - 1
    }
  }
  return best
}

interface MiddleTruncateProps {
  text: string
  className?: string
  approxCharPx?: number
}

export function MiddleTruncate({ text, className = '' }: MiddleTruncateProps) {
  const ref = useRef<HTMLSpanElement | null>(null)
  const budgetRef = useRef<{ active: boolean; budget: number; passes: number; font: string }>({
    active: false,
    budget: 0,
    passes: 0,
    font: '',
  })
  const [display, setDisplay] = useState(text)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    let mounted = true
    const recompute = () => {
      const w = el.clientWidth
      if (w <= 16) {
        budgetRef.current = { active: false, budget: 0, passes: 0, font: '' }
        setDisplay(text)
        return
      }
      const cs = getComputedStyle(el)
      const font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`
      const baseBudget = Math.max(0, w - 2)
      budgetRef.current = { active: true, budget: baseBudget, passes: 0, font }
      setDisplay(fitMiddleElide(text, baseBudget, font))
    }
    recompute()
    const obs = new ResizeObserver(recompute)
    obs.observe(el)
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => {
        if (mounted) recompute()
      })
    }
    return () => {
      mounted = false
      obs.disconnect()
    }
  }, [text])

  useLayoutEffect(() => {
    const el = ref.current
    const state = budgetRef.current
    if (!el || !state.active || state.passes >= 3) return
    const w = el.clientWidth
    if (w <= 16 || el.scrollWidth <= w + 1) return
    const measuredDisplay = measureTextWidth(display, state.font)
    const ratio = Math.max(0.2, Math.min(0.98, w / el.scrollWidth))
    const base = measuredDisplay > 0 ? Math.min(state.budget, measuredDisplay) : state.budget
    const nextBudget = Math.max(0, Math.floor(base * ratio) - 2)
    state.budget = nextBudget
    state.passes += 1
    const next = fitMiddleElide(text, nextBudget, state.font)
    if (next !== display) {
      setDisplay(next)
    }
  }, [display, text])

  const isTruncated = display !== text

  if (!isTruncated) {
    return (
      <span ref={ref} className={`block min-w-0 overflow-hidden whitespace-nowrap ${className}`}>
        {display}
      </span>
    )
  }

  return (
    <Tooltip.Root delayDuration={240}>
      <Tooltip.Trigger asChild>
        <span ref={ref} className={`block min-w-0 overflow-hidden whitespace-nowrap ${className}`}>
          {display}
        </span>
      </Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content
          side="top"
          sideOffset={6}
          className="mac-popover z-50 max-w-[480px] break-all rounded-[9px] px-2.5 py-1.5 text-[12px] leading-snug text-[var(--text)]"
        >
          {text}
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  )
}
