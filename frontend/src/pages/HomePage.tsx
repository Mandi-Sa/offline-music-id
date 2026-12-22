import { AudioWaveform, Mic, Play, Upload } from 'lucide-react'
import { useApp } from '../hooks/useAppStore'
import {
  api,
  desktopBridge,
  formatCompactNumber,
  formatMmss,
  formatRelativeTime,
} from '../lib/api'
import { Artwork } from '../components/ui/Artwork'
import { MiddleTruncate } from '../components/ui/MiddleTruncate'

export function HomePage() {
  const { state, setPage, playTrack, pushToast } = useApp()
  const lib = state?.library
  const info = lib?.info
  const active = state?.active_task
  const recent = state?.recent_matches ?? []

  const quickLive = async (source: 'loopback' | 'mic') => {
    try {
      await api.setQueryMode('live')
      await api.setLiveSource(source)
      setPage('recognize')
      if (lib?.is_ready && !active) {
        await api.startLiveQuery(false)
      }
    } catch (err) {
      pushToast(String((err as Error).message || err), 'warning')
    }
  }

  const quickPickFile = async () => {
    const picked = await desktopBridge.pickQueryFile()
    if (!picked) {
      setPage('recognize')
      api.setQueryMode('file').catch(() => {})
      return
    }
    try {
      setPage('recognize')
      await api.selectQueryFile(picked, state?.preferences.auto_query_on_drop ?? true)
    } catch (err) {
      pushToast(String((err as Error).message || err), 'danger')
    }
  }

  const quickUpdateLibrary = async () => {
    setPage('library')
    try {
      await api.startBuild(false)
    } catch (err) {
      pushToast(String((err as Error).message || err), 'warning')
    }
  }

  let badgeText = '未设置'
  let badgeStyle = { background: 'var(--control)', color: 'var(--text-sec)' }
  let showUpdateBtn = false
  let updateLabel = '增量更新'

  if (lib?.dir) {
    if (active === 'build') {
      badgeText = '构建中'
      badgeStyle = { background: 'var(--primary-soft)', color: 'var(--primary)' }
    } else if (active === 'inspect' || !info) {
      badgeText = '检查中'
      badgeStyle = { background: 'var(--primary-soft)', color: 'var(--primary)' }
    } else if (info.empty_library) {
      badgeText = '曲库为空'
    } else if (!info.index_exists) {
      badgeText = '缺失索引'
      badgeStyle = { background: 'var(--danger-soft)', color: 'var(--danger)' }
      showUpdateBtn = true
      updateLabel = '立即建库'
    } else if (info.needs_update) {
      badgeText = '建议更新'
      badgeStyle = { background: 'var(--warning-soft)', color: 'var(--warning)' }
      showUpdateBtn = true
      updateLabel = '增量更新'
    } else {
      badgeText = '状态正常'
      badgeStyle = { background: 'var(--success-soft)', color: 'var(--success)' }
    }
  }

  return (
    <div className="h-full overflow-y-auto overflow-x-hidden px-7 py-5">
      <div className="mx-auto flex max-w-[1160px] flex-col gap-5">
        {/* Hero launch card */}
        <section
          className="mac-card relative overflow-hidden rounded-[16px] p-6"
          style={{
            borderColor: 'color-mix(in srgb, var(--primary) 26%, var(--border))',
            backgroundImage:
              'radial-gradient(ellipse 60% 80% at 8% 0%, color-mix(in srgb, var(--primary) 8%, transparent), transparent 70%)',
          }}
        >
          <div className="flex flex-col gap-5 lg:flex-row lg:items-center">
            <div className="min-w-0 flex-1">
              <div className="text-[12px] font-semibold tracking-[0.03em] text-[var(--primary)]">
                本地离线声纹识别
              </div>
              <h2 className="mt-1 text-[26px] font-bold tracking-[-0.03em] text-[var(--text)]">
                一秒听出本地曲库的声音
              </h2>
              <p className="mt-1.5 text-[13.5px] text-[var(--text-sec)]">
                支持 WASAPI 电脑内录、麦克风拾音与音视频拖拽识曲，全程离线本地高速检索。
              </p>

              <div className="mt-5 flex flex-wrap items-center gap-2.5">
                <button
                  type="button"
                  onClick={() => quickLive('loopback')}
                  className="inline-flex h-[36px] cursor-pointer items-center gap-2 rounded-[9px] px-4 text-[13px] font-semibold text-white shadow-xs transition-opacity hover:opacity-92 active:scale-[0.98]"
                  style={{ background: 'var(--primary)' }}
                >
                  <AudioWaveform className="h-4 w-4" strokeWidth={2.2} />
                  开始内录识曲
                </button>
                <button
                  type="button"
                  onClick={() => quickLive('mic')}
                  className="inline-flex h-[36px] cursor-pointer items-center gap-2 rounded-[9px] border border-[var(--border-strong)] bg-[var(--surface)] px-4 text-[13px] font-medium text-[var(--text)] transition-colors hover:bg-[var(--surface-hover)]"
                >
                  <Mic className="h-4 w-4" strokeWidth={2} />
                  麦克风识曲
                </button>
                <button
                  type="button"
                  onClick={quickPickFile}
                  className="inline-flex h-[36px] cursor-pointer items-center gap-2 rounded-[9px] border border-[var(--border-strong)] bg-[var(--surface)] px-4 text-[13px] font-medium text-[var(--text)] transition-colors hover:bg-[var(--surface-hover)]"
                >
                  <Upload className="h-4 w-4" strokeWidth={2} />
                  选择音视频
                </button>
              </div>
            </div>

            <button
              type="button"
              onClick={quickPickFile}
              className="mac-card-alt group flex h-[124px] w-full shrink-0 cursor-pointer flex-col items-center justify-center gap-1.5 rounded-[13px] px-5 transition-colors hover:border-[var(--primary)] hover:bg-[var(--surface-hover)] lg:w-[206px]"
            >
              <div
                className="flex h-10 w-10 items-center justify-center rounded-[11px] transition-transform duration-150 group-hover:-translate-y-0.5"
                style={{ background: 'var(--primary-soft)', color: 'var(--primary)' }}
              >
                <Upload className="h-5 w-5" strokeWidth={2.1} />
              </div>
              <div className="text-[13px] font-semibold text-[var(--text)]">拖入音视频文件</div>
              <div className="text-[11.5px] text-[var(--text-muted)]">拖至窗口任意位置即可</div>
            </button>
          </div>
        </section>

        {/* 3-card Bento KPI row */}
        <section className="grid grid-cols-1 gap-3.5 md:grid-cols-11">
          <div className="mac-card flex flex-col justify-between rounded-[14px] p-4 md:col-span-5">
            <div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12.5px] font-medium text-[var(--text-sec)]">当前曲库</span>
                <span className="rounded-full px-2.5 py-0.5 text-[11px] font-semibold" style={badgeStyle}>
                  {badgeText}
                </span>
              </div>
              <MiddleTruncate
                text={lib?.dir ? lib.name || lib.dir : '尚未选择曲库目录'}
                approxCharPx={9}
                className="mt-1.5 text-[16px] font-bold text-[var(--text)]"
              />
              <MiddleTruncate
                text={lib?.dir || '点击「管理曲库」选择包含歌曲的文件夹'}
                approxCharPx={6.8}
                className="mt-0.5 text-[12px] text-[var(--text-muted)]"
              />
            </div>

            <div className="mt-4 flex items-center gap-2">
              <button
                type="button"
                onClick={() => setPage('library')}
                className="h-[30px] cursor-pointer rounded-[8px] border border-[var(--border-strong)] bg-[var(--surface)] px-3 text-[12.5px] font-medium text-[var(--text)] hover:bg-[var(--surface-hover)]"
              >
                管理曲库
              </button>
              {showUpdateBtn && (
                <button
                  type="button"
                  onClick={quickUpdateLibrary}
                  className="h-[30px] cursor-pointer rounded-[8px] px-3 text-[12.5px] font-semibold text-white hover:opacity-92"
                  style={{ background: 'var(--primary)' }}
                >
                  {updateLabel}
                </button>
              )}
            </div>
          </div>

          <div className="mac-card flex flex-col justify-between rounded-[14px] p-4 md:col-span-3">
            <span className="text-[12.5px] font-medium text-[var(--text-sec)]">已索引歌曲</span>
            <div className="tabular-nums my-2 text-[28px] font-bold tracking-[-0.03em] text-[var(--text)]">
              {formatCompactNumber(info?.song_count ?? 0)}
            </div>
            <span className="text-[11.5px] text-[var(--text-muted)]">
              支持 MP3 / FLAC / WAV / M4A 等 8 种格式
            </span>
          </div>

          <div className="mac-card flex flex-col justify-between rounded-[14px] p-4 md:col-span-3">
            <span className="text-[12.5px] font-medium text-[var(--text-sec)]">声纹指纹总数</span>
            <div className="tabular-nums my-2 text-[28px] font-bold tracking-[-0.03em] text-[var(--text)]">
              {formatCompactNumber(info?.fingerprint_count ?? 0)}
            </div>
            <span className="text-[11.5px] text-[var(--text-muted)]">SQLite 本地倒排索引 · 频谱白化抗噪</span>
          </div>
        </section>

        {/* Recent matches */}
        <section className="flex flex-col gap-2.5 pb-2">
          <div className="flex items-center justify-between px-0.5">
            <h3 className="text-[15px] font-bold text-[var(--text)]">最近识曲记录</h3>
            <span className="tabular-nums text-[12px] text-[var(--text-muted)]">{recent.length} 条</span>
          </div>

          {recent.length === 0 ? (
            <div className="mac-card flex flex-col items-center justify-center rounded-[14px] px-6 py-9 text-center">
              <div className="text-[14px] font-semibold text-[var(--text)]">暂无识曲记录</div>
              <div className="mt-1 text-[12.5px] text-[var(--text-muted)]">
                完成一次实时识曲或文件识别后，结果会自动记录在这里
              </div>
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {recent.slice(0, 8).map((entry, idx) => {
                const scoreCol =
                  entry.confidence === 'high'
                    ? 'var(--success)'
                    : entry.confidence === 'medium'
                      ? 'var(--warning)'
                      : 'var(--text-muted)'
                return (
                  <div
                    key={`${entry.path}-${entry.timestamp}-${idx}`}
                    className="mac-card flex items-center gap-3 rounded-[12px] px-3.5 py-2.5 transition-colors hover:bg-[var(--surface-hover)]"
                  >
                    <Artwork seed={entry.title} path={entry.path} size={40} rounded="rounded-[9px]" />
                    <div className="min-w-0 flex-1">
                      <MiddleTruncate
                        text={entry.title}
                        approxCharPx={8}
                        className="text-[13.5px] font-semibold text-[var(--text)]"
                      />
                      <div className="truncate text-[12px] text-[var(--text-muted)]">
                        {entry.artist_or_folder} · {entry.mode === 'live' ? '实时识曲' : '文件识曲'}
                        {entry.timestamp ? ` · ${formatRelativeTime(entry.timestamp)}` : ''}
                      </div>
                    </div>

                    <span className="tabular-nums shrink-0 rounded-[6px] bg-[var(--control)] px-2 py-0.5 text-[11.5px] font-medium text-[var(--text-sec)]">
                      @{formatMmss(entry.offset_seconds)}
                    </span>
                    <span
                      className="tabular-nums w-[52px] shrink-0 text-right text-[13.5px] font-bold"
                      style={{ color: scoreCol }}
                    >
                      {entry.score.toFixed(1)}
                    </span>
                    <button
                      type="button"
                      title="从匹配位置试听"
                      onClick={() =>
                        playTrack(entry.path, {
                          startSeconds: entry.offset_seconds,
                          title: entry.title,
                          subtitle: entry.artist_or_folder,
                        })
                      }
                      className="flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-full border border-[var(--border)] bg-[var(--control)] text-[var(--text)] transition-colors hover:bg-[var(--control-hover)]"
                    >
                      <Play className="ml-0.5 h-3.5 w-3.5 fill-current" />
                    </button>
                  </div>
                )
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
