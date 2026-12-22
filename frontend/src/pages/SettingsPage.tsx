import { useEffect, useState } from 'react'
import { useApp } from '../hooks/useAppStore'
import { api } from '../lib/api'
import type { AccentKey, SettingItem, ThemeMode } from '../types'
import { MacSegmented } from '../components/ui/MacSegmented'
import { MacSlider } from '../components/ui/MacSlider'
import { MacSwitch } from '../components/ui/MacSwitch'

const ACCENT_DOTS: { key: AccentKey; label: string; color: string }[] = [
  { key: 'rose', label: '玫瑰红', color: '#FA2D48' },
  { key: 'blue', label: '系统蓝', color: '#007AFF' },
  { key: 'indigo', label: '靛紫', color: '#5856D6' },
  { key: 'green', label: '翡翠绿', color: '#28CD41' },
]

function SettingControlRow({
  item,
  onSave,
}: {
  item: SettingItem
  onSave: (key: string, val: number | string) => Promise<boolean>
}) {
  const [draft, setDraft] = useState(String(item.value))
  const [sliderVal, setSliderVal] = useState(item.value)
  const [error, setError] = useState(false)

  useEffect(() => {
    setDraft(String(item.value))
    setSliderVal(item.value)
    setError(false)
  }, [item.value])

  const commitValue = async (raw: number | string) => {
    const ok = await onSave(item.key, raw)
    if (!ok) {
      setError(true)
      setDraft(String(item.value))
      setSliderVal(item.value)
      window.setTimeout(() => setError(false), 1200)
    } else {
      setError(false)
    }
  }

  return (
    <div className="flex items-center justify-between gap-4 py-3">
      <div className="min-w-0 flex-1">
        <div className="text-[13.5px] font-medium text-[var(--text)]">{item.label}</div>
        <div className="mt-0.5 text-[12px] text-[var(--text-muted)]">{item.hint}</div>
      </div>

      <div className="flex shrink-0 items-center gap-3">
        <div className="w-[152px]">
          <MacSlider
            value={Math.max(item.min, Math.min(item.max, sliderVal))}
            min={item.min}
            max={item.max}
            step={item.step}
            onChange={(v) => {
              const formatted = item.type === 'int' ? Math.round(v) : Number(v.toFixed(2))
              setSliderVal(formatted)
              setDraft(String(formatted))
            }}
            onCommit={(v) => {
              const formatted = item.type === 'int' ? Math.round(v) : Number(v.toFixed(2))
              commitValue(formatted)
            }}
          />
        </div>
        <input
          type="text"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={() => {
            if (draft.trim() !== String(item.value)) {
              commitValue(draft.trim())
            }
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              ;(e.target as HTMLInputElement).blur()
            }
          }}
          className={`tabular-nums h-[30px] w-[72px] rounded-[8px] border bg-[var(--surface)] text-center text-[13px] font-medium text-[var(--text)] outline-none transition-colors focus:border-[var(--primary)] ${
            error ? 'border-[var(--danger)] bg-[var(--danger-soft)]' : 'border-[var(--border-strong)]'
          }`}
        />
      </div>
    </div>
  )
}

export function SettingsPage() {
  const { state, debugOpen, setDebugOpen, pushToast } = useApp()
  const prefs = state?.preferences
  const settings = state?.settings

  const handleSaveSetting = async (key: string, val: number | string) => {
    try {
      await api.updateSetting(key, val)
      return true
    } catch (err) {
      pushToast(String((err as Error).message || err), 'danger')
      return false
    }
  }

  return (
    <div className="h-full overflow-y-auto overflow-x-hidden px-7 py-5">
      <div className="mx-auto flex max-w-[920px] flex-col gap-5 pb-4">
        {/* Appearance & General */}
        <section>
          <h3 className="mb-2 px-1 text-[14.5px] font-bold text-[var(--text)]">外观与通用</h3>
          <div className="mac-card divide-y divide-[var(--separator)] rounded-[14px] px-4.5">
            <div className="flex items-center justify-between gap-4 py-3.5">
              <div>
                <div className="text-[13.5px] font-medium text-[var(--text)]">外观模式</div>
                <div className="mt-0.5 text-[12px] text-[var(--text-muted)]">
                  默认自动识别并实时跟随 Windows 深浅色切换
                </div>
              </div>
              <MacSegmented<ThemeMode>
                value={prefs?.theme ?? 'system'}
                layoutId="settings-theme-seg"
                size="sm"
                onChange={(t) => api.patchPreferences({ theme: t }).catch(() => {})}
                options={[
                  { value: 'system', label: '跟随系统' },
                  { value: 'light', label: '浅色' },
                  { value: 'dark', label: '深色' },
                ]}
              />
            </div>

            <div className="flex items-center justify-between gap-4 py-3.5">
              <div>
                <div className="text-[13.5px] font-medium text-[var(--text)]">强调色</div>
                <div className="mt-0.5 text-[12px] text-[var(--text-muted)]">
                  自定义全局按钮、选中项与声波主色
                </div>
              </div>
              <div className="flex items-center gap-2.5">
                {ACCENT_DOTS.map((dot) => {
                  const active = (prefs?.accent ?? 'rose') === dot.key
                  return (
                    <button
                      key={dot.key}
                      type="button"
                      title={dot.label}
                      onClick={() => api.patchPreferences({ accent: dot.key }).catch(() => {})}
                      className="flex h-6 w-6 cursor-pointer items-center justify-center rounded-full transition-transform duration-150 hover:scale-110"
                      style={{
                        boxShadow: active ? `0 0 0 2px var(--surface), 0 0 0 4px ${dot.color}` : 'none',
                        background: dot.color,
                      }}
                    >
                      {active && <span className="h-1.5 w-1.5 rounded-full bg-white" />}
                    </button>
                  )
                })}
              </div>
            </div>

            <div className="flex items-center justify-between gap-4 py-3.5">
              <div>
                <div className="text-[13.5px] font-medium text-[var(--text)]">拖入后自动识别</div>
                <div className="mt-0.5 text-[12px] text-[var(--text-muted)]">
                  拖入音视频文件到窗口时立即开始匹配
                </div>
              </div>
              <MacSwitch
                checked={prefs?.auto_query_on_drop ?? true}
                onCheckedChange={(v) => api.patchPreferences({ auto_query_on_drop: v }).catch(() => {})}
              />
            </div>

            <div className="flex items-center justify-between gap-4 py-3.5">
              <div>
                <div className="text-[13.5px] font-medium text-[var(--text)]">显示调试控制台</div>
                <div className="mt-0.5 text-[12px] text-[var(--text-muted)]">
                  在右侧滑出实时运行日志与诊断信息 (Ctrl+`)
                </div>
              </div>
              <MacSwitch checked={debugOpen} onCheckedChange={setDebugOpen} />
            </div>
          </div>
        </section>

        {/* Quick Presets */}
        {settings && (
          <section>
            <h3 className="mb-2 px-1 text-[14.5px] font-bold text-[var(--text)]">快捷调优预设</h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {settings.presets.map((preset) => (
                <button
                  key={preset.key}
                  type="button"
                  onClick={() =>
                    api.applyPreset(preset.key).catch((err) => pushToast(String(err.message), 'danger'))
                  }
                  className="mac-card flex cursor-pointer flex-col items-start rounded-[13px] p-4 text-left transition-all duration-150 hover:border-[var(--primary)] hover:bg-[var(--surface-hover)] active:scale-[0.99]"
                >
                  <div className="text-[13.5px] font-semibold text-[var(--text)]">{preset.title}</div>
                  <div className="mt-1 text-[12px] text-[var(--text-muted)]">{preset.desc}</div>
                </button>
              ))}
            </div>
          </section>
        )}

        {/* Exposed Algorithm Setting Groups */}
        {settings?.groups.map((group) => (
          <section key={group.title}>
            <h3 className="mb-2 px-1 text-[14.5px] font-bold text-[var(--text)]">{group.title}</h3>
            <div className="mac-card divide-y divide-[var(--separator)] rounded-[14px] px-4.5">
              {group.items.map((item) => (
                <SettingControlRow key={item.key} item={item} onSave={handleSaveSetting} />
              ))}
            </div>
          </section>
        ))}
      </div>
    </div>
  )
}
