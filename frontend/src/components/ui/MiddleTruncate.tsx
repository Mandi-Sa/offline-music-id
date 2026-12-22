import { useEffect, useRef, useState } from 'react'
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
  const [display, setDisplay] = useState(text)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const recompute = () => {
      const w = el.clientWidth
      if (w <= 16) {
        setDisplay(text)
        return
      }
      const cs = getComputedStyle(el)
      const font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`
      setDisplay(fitMiddleElide(text, Math.max(0, w - 2), font))
    }
    recompute()
    const obs = new ResizeObserver(recompute)
    obs.observe(el)
    return () => obs.disconnect()
  }, [text])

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
