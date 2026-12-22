import * as Switch from '@radix-ui/react-switch'

interface MacSwitchProps {
  checked: boolean
  onCheckedChange: (checked: boolean) => void
  label?: string
  disabled?: boolean
}

export function MacSwitch({ checked, onCheckedChange, label, disabled }: MacSwitchProps) {
  return (
    <label className={`no-drag inline-flex items-center gap-2.5 ${disabled ? 'cursor-not-allowed opacity-55' : 'cursor-pointer'}`}>
      <Switch.Root
        checked={checked}
        onCheckedChange={onCheckedChange}
        disabled={disabled}
        className="relative inline-flex h-[22px] w-[38px] shrink-0 items-center rounded-full bg-[var(--control-hover)] p-[2px] transition-colors duration-200 outline-none focus-visible:ring-2 focus-visible:ring-[var(--primary-ring)] data-[state=checked]:bg-[var(--primary)]"
      >
        <Switch.Thumb
          className="block h-[18px] w-[18px] rounded-full bg-white transition-transform duration-200 ease-out data-[state=checked]:translate-x-[16px]"
          style={{ boxShadow: '0 1px 3px rgba(0, 0, 0, 0.24)' }}
        />
      </Switch.Root>
      {label && <span className="text-[13px] font-medium text-[var(--text)]">{label}</span>}
    </label>
  )
}
