import { AudioWaveform, Mic, RefreshCw, Square, Upload } from 'lucide-react'
import { useApp } from '../hooks/useAppStore'
import { api, desktopBridge } from '../lib/api'
import { AcousticRadar } from '../components/recognize/AcousticRadar'
import { FileMatchResults, LiveMatchResults } from '../components/recognize/MatchResultView'
import { MacSegmented } from '../components/ui/MacSegmented'
import { MacSelect } from '../components/ui/MacSelect'
import { MacSwitch } from '../components/ui/MacSwitch'
import { MiddleTruncate } from '../components/ui/MiddleTruncate'

const FILE_STEPS = ['索引检查', '音频解码', '频谱计算', '峰值指纹', '检索匹配']
const FILE_THRESHOLDS = [0.05, 0.14, 0.3, 0.48, 0.62]

export function RecognizePage() {
  const { state, playLivePreview, stopPlayback, pushToast } = useApp()

  const rec = state?.recognize
  const live = rec?.live
  const mode = rec?.mode ?? 'live'
  const active = state?.active_task
  const busy = active !== null && active !== undefined
  const runningFile = active === 'query'
  const runningLive = active === 'live_query'
  const libReady = Boolean(state?.library.is_ready)

  const matchingDevices = (live?.devices ?? []).filter((d) => d.source === (live?.source ?? 'loopback'))
  const liveCanStart = !busy && libReady && !live?.device_error && matchingDevices.length > 0

  const deviceOptions = [
    { value: '__default__', label: '默认设备（自动跟随）' },
    ...matchingDevices.map((d) => ({
      value: String(d.index),
      label: `${d.name} · ${Math.round(d.sample_rate / 1000)}kHz${d.is_default ? ' (默认)' : ''}`,
    })),
  ]

  const currentDeviceVal =
    live?.selected_device != null && matchingDevices.some((d) => d.index === live.selected_device)
      ? String(live.selected_device)
      : '__default__'

  const handlePickFile = async () => {
    const picked = await desktopBridge.pickQueryFile()
    if (!picked) return
    try {
      await api.selectQueryFile(picked, false)
    } catch (err) {
      pushToast(String((err as Error).message || err), 'danger')
    }
  }

  const handleStartFile = async () => {
    try {
      await api.startFileQuery()
    } catch (err) {
      pushToast(String((err as Error).message || err), 'warning')
    }
  }

  const handleStartLive = async (extend = false) => {
    stopPlayback()
    try {
      await api.startLiveQuery(extend)
    } catch (err) {
      pushToast(String((err as Error).message || err), 'warning')
    }
  }

  const handleExportRecording = async () => {
    const target = await desktopBridge.saveRecordingDialog()
    if (!target) return
    try {
      await api.exportLiveRecording(target)
    } catch (err) {
      pushToast(String((err as Error).message || err), 'danger')
    }
  }

  const hasFileResults = Boolean(rec?.query_result || rec?.query_notice)
  const hasLiveResults = Boolean(live?.outcome || rec?.query_notice)
  const hasResults = mode === 'live' ? hasLiveResults : hasFileResults

  let activeStepIdx = 0
  const fp = rec?.query_progress ?? 0
  FILE_THRESHOLDS.forEach((th, idx) => {
    if (fp >= th) activeStepIdx = idx
  })

  return (
    <div className="flex h-full flex-col gap-3.5 overflow-hidden px-6 py-4">
      {/* Pinned top mode switcher bar */}
      <div className="flex shrink-0 items-center justify-between gap-3">
        <span className="text-[13px] font-medium text-[var(--text-sec)]">选择识曲方式</span>
        <MacSegmented
          value={mode}
          layoutId="recognize-mode-seg"
          disabled={busy}
          onChange={(m) => api.setQueryMode(m).catch(() => {})}
          options={[
            { value: 'file', label: '文件识曲' },
            { value: 'live', label: '实时识曲' },
          ]}
        />
      </div>

      {/* LIVE MODE: Native Desktop Side-by-Side Split Studio */}
      {mode === 'live' && live && (
        <div className="flex min-h-0 flex-1 gap-4 overflow-hidden">
          {/* Left fixed 336px Acoustic Radar & Device Stage */}
          <section className="mac-card flex w-[336px] shrink-0 flex-col overflow-hidden rounded-[16px] p-4">
            <div className="flex justify-center">
              <MacSegmented
                value={live.source}
                layoutId="live-source-seg"
                size="sm"
                disabled={busy}
                onChange={(src) => api.setLiveSource(src).catch(() => {})}
                options={[
                  { value: 'loopback', label: '电脑播放内录' },
                  { value: 'mic', label: '麦克风录音' },
                ]}
              />
            </div>

            <div className="mt-3 flex items-center gap-2">
              <div className="min-w-0 flex-1">
                <MacSelect
                  value={currentDeviceVal}
                  options={deviceOptions}
                  disabled={busy || Boolean(live.device_error)}
                  onValueChange={(val) =>
                    api.setLiveDevice(val === '__default__' ? null : Number(val)).catch(() => {})
                  }
                />
              </div>
              <button
                type="button"
                title="刷新音频设备"
                disabled={busy}
                onClick={() => api.refreshLiveDevices().catch(() => {})}
                className="flex h-[34px] w-[34px] shrink-0 cursor-pointer items-center justify-center rounded-[9px] border border-[var(--border-strong)] bg-[var(--surface)] text-[var(--text-sec)] transition-colors hover:bg-[var(--surface-hover)] hover:text-[var(--text)] disabled:cursor-not-allowed disabled:opacity-50"
              >
                <RefreshCw className="h-[15px] w-[15px]" strokeWidth={2} />
              </button>
            </div>

            {live.device_error ? (
              <div className="mt-2 rounded-[8px] bg-[var(--warning-soft)] px-2.5 py-1.5 text-[12px] text-[var(--warning)]">
                音频设备不可用: {live.device_error}
              </div>
            ) : matchingDevices.length === 0 ? (
              <div className="mt-2 rounded-[8px] bg-[var(--warning-soft)] px-2.5 py-1.5 text-[12px] text-[var(--warning)]">
                未检测到可用设备，请检查系统音频设置后点击刷新
              </div>
            ) : null}

            <div className="flex w-full min-w-0 flex-1 items-center justify-center py-2">
              <AcousticRadar
                live={live}
                running={runningLive}
                canStart={liveCanStart}
                onOrbClick={() => {
                  if (runningLive) {
                    api.stopTask()
                  } else if (liveCanStart) {
                    handleStartLive(false)
                  }
                }}
              />
            </div>

            <div className="flex items-center justify-center gap-2.5 pt-1">
              <button
                type="button"
                disabled={!liveCanStart}
                onClick={() => handleStartLive(false)}
                className="inline-flex h-[35px] cursor-pointer items-center gap-1.5 rounded-[9px] px-4 text-[13px] font-semibold text-white transition-opacity hover:opacity-92 active:scale-[0.98] disabled:cursor-not-allowed disabled:border disabled:border-[var(--border)] disabled:bg-[var(--control)] disabled:text-[var(--text-muted)]"
                style={liveCanStart ? { background: 'var(--primary)' } : undefined}
              >
                {live.source === 'mic' ? (
                  <Mic className="h-4 w-4" strokeWidth={2.2} />
                ) : (
                  <AudioWaveform className="h-4 w-4" strokeWidth={2.2} />
                )}
                开始实时识曲
              </button>

              <button
                type="button"
                disabled={!runningLive}
                onClick={() => api.stopTask()}
                className="inline-flex h-[35px] cursor-pointer items-center gap-1.5 rounded-[9px] px-3.5 text-[13px] font-semibold transition-colors disabled:cursor-not-allowed disabled:border disabled:border-[var(--border)] disabled:bg-[var(--control)] disabled:text-[var(--text-muted)]"
                style={runningLive ? { background: 'var(--danger-soft)', color: 'var(--danger)' } : undefined}
              >
                <Square className="h-3 w-3 fill-current" />
                停止
              </button>
            </div>
          </section>

          {/* Right Flex Results Stage */}
          <section className="flex min-h-0 min-w-0 flex-1 flex-col gap-2.5 overflow-hidden">
            <div className="flex shrink-0 items-center justify-between px-0.5">
              <h2 className="text-[15px] font-bold text-[var(--text)]">识别结果</h2>
              <span className="text-[12px] text-[var(--text-muted)]">
                {runningLive ? '监听中…' : hasLiveResults ? '' : '就绪'}
              </span>
            </div>

            {runningLive ? (
              <div className="mac-card flex flex-1 flex-col items-center justify-center gap-2.5 rounded-[15px] p-8 text-center">
                <div
                  className="flex h-12 w-12 items-center justify-center rounded-[14px]"
                  style={{ background: 'var(--primary-soft)', color: 'var(--primary)' }}
                >
                  <AudioWaveform className="h-6 w-6 animate-pulse" strokeWidth={2.1} />
                </div>
                <div className="text-[15px] font-semibold text-[var(--text)]">正在实时监听与声纹比对</div>
                <div className="max-w-[360px] text-[12.5px] leading-relaxed text-[var(--text-sec)]">
                  实时提取频谱峰值指纹并与本地倒排索引交叉比对，达到可信阈值后将自动提前锁定并展示匹配详情。
                </div>
              </div>
            ) : !hasLiveResults ? (
              <div className="mac-card flex flex-1 flex-col items-center justify-center gap-2.5 rounded-[15px] p-8 text-center">
                <div
                  className="flex h-12 w-12 items-center justify-center rounded-[14px]"
                  style={{ background: 'var(--primary-soft)', color: 'var(--primary)' }}
                >
                  <AudioWaveform className="h-6 w-6" strokeWidth={2.1} />
                </div>
                <div className="text-[15px] font-semibold text-[var(--text)]">等待识曲结果</div>
                <div className="max-w-[340px] text-[12.5px] text-[var(--text-sec)]">
                  点击左侧红色声纹按钮开始实时监听，命中曲目与时间轴将直接展示在此区域。
                </div>
              </div>
            ) : (
              <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden pr-0.5">
                <LiveMatchResults
                  outcome={live.outcome}
                  notice={rec?.query_notice ?? null}
                  onExtend={() => handleStartLive(true)}
                  onRetry={() => handleStartLive(false)}
                  onPlayRecording={playLivePreview}
                  onExportRecording={handleExportRecording}
                />
              </div>
            )}
          </section>
        </div>
      )}

      {/* FILE MODE: Pinned Compact Drop Card + Full-Height Results Viewport */}
      {mode === 'file' && (
        <div className="flex min-h-0 flex-1 flex-col gap-3.5 overflow-hidden">
          <section className="mac-card flex shrink-0 flex-col gap-3 rounded-[15px] p-4">
            <div className="mac-card-alt flex items-center gap-3.5 rounded-[11px] px-4 py-3">
              <div
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-[10px]"
                style={{ background: 'var(--primary-soft)', color: 'var(--primary)' }}
              >
                <Upload className="h-5 w-5" strokeWidth={2.1} />
              </div>
              <div className="min-w-0 flex-1">
                <div className="text-[14px] font-semibold text-[var(--text)]">拖入音频或视频文件，或点击选择</div>
                <MiddleTruncate
                  text={
                    rec?.query_file
                      ? `已选择: ${rec.query_file.title} (${rec.query_file.ext_badge} · ${rec.query_file.size_str})`
                      : '已选择: 未选择'
                  }
                  approxCharPx={7.2}
                  className="mt-0.5 text-[12.5px] text-[var(--text-sec)]"
                />
              </div>
              <button
                type="button"
                disabled={busy}
                onClick={handlePickFile}
                className="inline-flex h-[34px] shrink-0 cursor-pointer items-center gap-1.5 rounded-[8px] border border-[var(--border-strong)] bg-[var(--surface)] px-3.5 text-[13px] font-medium text-[var(--text)] hover:bg-[var(--surface-hover)] disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Upload className="h-4 w-4" strokeWidth={2} />
                选择文件
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                disabled={busy || !libReady || !rec?.query_file}
                onClick={handleStartFile}
                className="inline-flex h-[35px] cursor-pointer items-center gap-1.5 rounded-[9px] px-4 text-[13px] font-semibold text-white transition-opacity hover:opacity-92 disabled:cursor-not-allowed disabled:border disabled:border-[var(--border)] disabled:bg-[var(--control)] disabled:text-[var(--text-muted)]"
                style={!busy && libReady && rec?.query_file ? { background: 'var(--primary)' } : undefined}
              >
                <AudioWaveform className="h-4 w-4" strokeWidth={2.2} />
                开始识别
              </button>

              <button
                type="button"
                disabled={!runningFile}
                onClick={() => api.stopTask()}
                className="inline-flex h-[35px] cursor-pointer items-center gap-1.5 rounded-[9px] px-3.5 text-[13px] font-semibold transition-colors disabled:cursor-not-allowed disabled:border disabled:border-[var(--border)] disabled:bg-[var(--control)] disabled:text-[var(--text-muted)]"
                style={runningFile ? { background: 'var(--danger-soft)', color: 'var(--danger)' } : undefined}
              >
                <Square className="h-3 w-3 fill-current" />
                停止
              </button>

              <div className="ml-2">
                <MacSwitch
                  checked={state?.preferences.auto_query_on_drop ?? true}
                  disabled={busy}
                  label="拖入后自动识别"
                  onCheckedChange={(v) => api.patchPreferences({ auto_query_on_drop: v }).catch(() => {})}
                />
              </div>
            </div>
          </section>

          {runningFile ? (
            <section className="mac-card flex shrink-0 flex-col gap-3 rounded-[14px] p-4">
              <div className="text-[14px] font-bold text-[var(--text)]">识别进度</div>
              <div className="grid grid-cols-5 gap-2">
                {FILE_STEPS.map((label, idx) => (
                  <div
                    key={label}
                    className="flex h-7 items-center justify-center rounded-[8px] text-[12px] font-semibold"
                    style={
                      idx < activeStepIdx
                        ? { background: 'var(--success-soft)', color: 'var(--success)' }
                        : idx === activeStepIdx
                          ? {
                              background: 'var(--primary-soft)',
                              color: 'var(--primary)',
                              boxShadow: 'inset 0 0 0 1px var(--primary)',
                            }
                          : { background: 'var(--control)', color: 'var(--text-muted)', fontWeight: 500 }
                    }
                  >
                    {label}
                  </div>
                ))}
              </div>
              <div className="h-[6px] overflow-hidden rounded-full bg-[var(--control-hover)]">
                <div
                  className="h-full rounded-full transition-all duration-200"
                  style={{ width: `${Math.round(fp * 100)}%`, background: 'var(--primary)' }}
                />
              </div>
              <div className="text-[12.5px] text-[var(--text-sec)]">{rec?.query_status || '处理中…'}</div>
            </section>
          ) : (
            <section className="flex min-h-0 flex-1 flex-col gap-2.5 overflow-hidden">
              <div className="flex shrink-0 items-center justify-between px-0.5">
                <h2 className="text-[15px] font-bold text-[var(--text)]">识别结果</h2>
                <span className="text-[12px] text-[var(--text-muted)]">{hasResults ? '' : '就绪'}</span>
              </div>

              {!hasFileResults ? (
                <div className="mac-card flex flex-1 flex-col items-center justify-center gap-2.5 rounded-[15px] p-8 text-center">
                  <div
                    className="flex h-12 w-12 items-center justify-center rounded-[14px]"
                    style={{ background: 'var(--primary-soft)', color: 'var(--primary)' }}
                  >
                    <AudioWaveform className="h-6 w-6" strokeWidth={2.1} />
                  </div>
                  <div className="text-[15px] font-semibold text-[var(--text)]">等待识曲结果</div>
                  <div className="max-w-[380px] text-[12.5px] text-[var(--text-sec)]">
                    拖入任意本地音频或视频文件，或点击上方「选择文件」开始离线声纹匹配。
                  </div>
                </div>
              ) : (
                <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden pr-0.5">
                  <FileMatchResults result={rec?.query_result ?? null} notice={rec?.query_notice ?? null} />
                </div>
              )}
            </section>
          )}
        </div>
      )}
    </div>
  )
}
