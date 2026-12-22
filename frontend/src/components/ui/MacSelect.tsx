import * as Select from '@radix-ui/react-select'
import { Check, ChevronsUpDown } from 'lucide-react'

export interface SelectOption {
  value: string
  label: string
}

interface MacSelectProps {
  value: string
  options: SelectOption[]
  onValueChange: (value: string) => void
  disabled?: boolean
  placeholder?: string
  className?: string
}

export function MacSelect({
  value,
  options,
  onValueChange,
  disabled,
  placeholder = '请选择',
  className = '',
}: MacSelectProps) {
  return (
    <Select.Root value={value} onValueChange={onValueChange} disabled={disabled}>
      <Select.Trigger
        className={`no-drag group inline-flex h-[34px] w-full min-w-0 items-center justify-between gap-2 rounded-[9px] border border-[var(--border-strong)] bg-[var(--surface)] px-3 text-[13px] font-medium text-[var(--text)] outline-none transition-colors duration-150 hover:bg-[var(--surface-hover)] focus-visible:border-[var(--primary)] focus-visible:ring-2 focus-visible:ring-[var(--primary-ring)] disabled:cursor-not-allowed disabled:opacity-55 ${className}`}
      >
        <span className="min-w-0 flex-1 truncate text-left">
          <Select.Value placeholder={placeholder} />
        </span>
        <Select.Icon className="shrink-0 text-[var(--text-muted)] transition-colors group-hover:text-[var(--text-sec)]">
          <ChevronsUpDown className="h-3.5 w-3.5" strokeWidth={2} />
        </Select.Icon>
      </Select.Trigger>

      <Select.Portal>
        <Select.Content
          position="popper"
          sideOffset={6}
          align="start"
          className="mac-popover z-50 max-h-[260px] min-w-[var(--radix-select-trigger-width)] max-w-[440px] overflow-hidden rounded-[12px] p-1.5 backdrop-blur-xl"
        >
          <Select.Viewport className="flex flex-col gap-0.5">
            {options.map((opt) => (
              <Select.Item
                key={opt.value}
                value={opt.value}
                className="relative flex w-full min-w-0 cursor-pointer select-none items-center rounded-[8px] py-1.5 pl-8 pr-3 text-[13px] font-normal text-[var(--text)] outline-none transition-colors data-[highlighted]:bg-[var(--primary)] data-[highlighted]:text-white data-[state=checked]:font-medium"
              >
                <Select.ItemIndicator className="absolute left-2.5 inline-flex items-center justify-center">
                  <Check className="h-3.5 w-3.5" strokeWidth={2.4} />
                </Select.ItemIndicator>
                <span className="block min-w-0 flex-1 truncate">
                  <Select.ItemText>{opt.label}</Select.ItemText>
                </span>
              </Select.Item>
            ))}
          </Select.Viewport>
        </Select.Content>
      </Select.Portal>
    </Select.Root>
  )
}
