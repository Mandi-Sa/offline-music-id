import { motion } from 'framer-motion'

export interface SegmentOption<T extends string> {
  value: T
  label: string
}

interface MacSegmentedProps<T extends string> {
  value: T
  options: SegmentOption<T>[]
  onChange: (value: T) => void
  layoutId: string
  disabled?: boolean
  size?: 'sm' | 'md'
}

export function MacSegmented<T extends string>({
  value,
  options,
  onChange,
  layoutId,
  disabled = false,
  size = 'md',
}: MacSegmentedProps<T>) {
  const heightClass = size === 'sm' ? 'h-[30px]' : 'h-[34px]'
  return (
    <div
      className={`no-drag inline-flex ${heightClass} items-center rounded-[10px] border border-[var(--border)] bg-[var(--segment-track)] p-[3px] ${
        disabled ? 'pointer-events-none opacity-60' : ''
      }`}
    >
      {options.map((opt) => {
        const active = opt.value === value
        return (
          <button
            key={opt.value}
            type="button"
            disabled={disabled}
            onClick={() => onChange(opt.value)}
            className={`relative flex h-full cursor-pointer items-center justify-center rounded-[7px] px-3.5 text-[13px] transition-colors duration-150 ${
              active ? 'font-semibold text-[var(--text)]' : 'font-medium text-[var(--text-sec)] hover:text-[var(--text)]'
            }`}
          >
            {active && (
              <motion.span
                layoutId={layoutId}
                transition={{ type: 'spring', stiffness: 520, damping: 38 }}
                className="absolute inset-0 rounded-[7px] bg-[var(--segment-thumb)]"
                style={{ boxShadow: 'var(--shadow-thumb)' }}
              />
            )}
            <span className="relative z-10 whitespace-nowrap">{opt.label}</span>
          </button>
        )
      })}
    </div>
  )
}
