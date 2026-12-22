import * as Slider from '@radix-ui/react-slider'

interface MacSliderProps {
  value: number
  min: number
  max: number
  step?: number
  onChange: (value: number) => void
  onCommit?: (value: number) => void
  className?: string
  thumbSize?: 'sm' | 'md'
  accentTrack?: boolean
}

export function MacSlider({
  value,
  min,
  max,
  step = 1,
  onChange,
  onCommit,
  className = '',
  thumbSize = 'md',
  accentTrack = true,
}: MacSliderProps) {
  const thumbCls = thumbSize === 'sm' ? 'h-3 w-3' : 'h-[15px] w-[15px]'
  return (
    <Slider.Root
      value={[value]}
      min={min}
      max={max}
      step={step}
      onValueChange={(vals) => onChange(vals[0])}
      onValueCommit={(vals) => onCommit?.(vals[0])}
      className={`no-drag relative flex h-5 w-full touch-none select-none items-center cursor-pointer ${className}`}
    >
      <Slider.Track className="relative h-[4px] grow overflow-hidden rounded-full bg-[var(--control-hover)]">
        <Slider.Range
          className="absolute h-full rounded-full"
          style={{ background: accentTrack ? 'var(--primary)' : 'var(--text-sec)' }}
        />
      </Slider.Track>
      <Slider.Thumb
        className={`block ${thumbCls} rounded-full border border-[var(--border-strong)] bg-white outline-none transition-transform duration-150 hover:scale-110 focus-visible:ring-2 focus-visible:ring-[var(--primary-ring)]`}
        style={{ boxShadow: '0 1px 3px rgba(0,0,0,0.22)' }}
      />
    </Slider.Root>
  )
}
