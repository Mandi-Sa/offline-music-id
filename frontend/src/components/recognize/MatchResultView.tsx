import { motion } from 'framer-motion'
import {
  AlertCircle,
  Copy,
  Download,
  FolderOpen,
  Play,
  RefreshCw,
  SearchX,
  VolumeX,
} from 'lucide-react'
import { useApp } from '../../hooks/useAppStore'
import { desktopBridge, formatMmss } from '../../lib/api'
import type { LiveOutcomeData, MatchCandidate, MatchResultData } from '../../types'
import { Artwork } from '../ui/Artwork'
import { MiddleTruncate } from '../ui/MiddleTruncate'

interface HeroCardProps {
  candidate: MatchCandidate
  badgeText: string
  accentVar: 'success' | 'warning'
  queryUniqueHashes: number
  clipDurationS?: number
  reason?: string
  summaryText?: string
  extraActions?: React.ReactNode
}

function HeroMatchCard({
  candidate,
  badgeText,
  accentVar,
  queryUniqueHashes,
  clipDurationS = 10,
  reason,
  summaryText,
  extraActions,
}: HeroCardProps) {
  const { player, playTrack, pushToast } = useApp()
  const accent = accentVar === 'success' ? 'var(--success)' : 'var(--warning)'
  const accentSoft = accentVar === 'success' ? 'var(--success-soft)' : 'var(--warning-soft)'
  const isPlayingThis = player.isPlaying && player.path === candidate.path
  const offset = candidate.best_offset_seconds || 0
  const totalEst = Math.max(offset + Math.max(4, clipDurationS) + 24, 120)
  const startPct = Math.max(0, Math.min(92, (offset / totalEst) * 100))
  const widthPct = Math.max(6, Math.min(100 - startPct, (Math.max(4, clipDurationS) / totalEst) * 100))

  const copyPath = () => {
    navigator.clipboard?.writeText(candidate.path).then(() => pushToast('已复制文件路径', 'success'))
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.22, ease: 'easeOut' }}
      className="mac-card relative overflow-hidden rounded-[15px] p-[18px]"
      style={{
        borderColor: `color-mix(in srgb, ${accent} 38%, var(--border))`,
        backgroundImage: `linear-gradient(180deg, color-mix(in srgb, ${accent} 6%, transparent) 0%, transparent 96px)`,
      }}
    >
      {/* Top badges & primary play controls */}
      <div className="mb-3 flex items-center gap-2">
        <span
          className="rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold"
          style={{ background: accentSoft, color: accent }}
        >
          {badgeText}
        </span>
        <span className="rounded-[6px] bg-[var(--control)] px-2 py-0.5 text-[11px] font-semibold text-[var(--text-sec)]">
          {candidate.ext_badge}
        </span>

        <div className="ml-auto flex items-center gap-2">
          {offset > 0.5 && (
            <button
              type="button"
              onClick={() =>
                playTrack(candidate.path, {
                  startSeconds: offset,
                  clipDuration: clipDurationS,
                  title: candidate.title,
                  subtitle: candidate.artist_or_folder,
                })
              }
              className="inline-flex h-[32px] cursor-pointer items-center gap-1.5 rounded-[8px] px-3 text-[12.5px] font-semibold text-white shadow-xs transition-opacity hover:opacity-92 active:scale-[0.98]"
              style={{ background: 'var(--primary)' }}
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              从 {formatMmss(offset)} 起播
            </button>
          )}
          <button
            type="button"
            title="从头播放"
            onClick={() =>
              playTrack(candidate.path, {
                startSeconds: 0,
                title: candidate.title,
                subtitle: candidate.artist_or_folder,
              })
            }
            className="flex h-[32px] w-[32px] cursor-pointer items-center justify-center rounded-full border border-[var(--border-strong)] bg-[var(--control)] text-[var(--text)] transition-colors hover:bg-[var(--control-hover)]"
          >
            <Play className="ml-0.5 h-3.5 w-3.5 fill-current" />
          </button>
        </div>
      </div>

      {/* Main track metadata & score */}
      <div className="mb-3.5 flex items-center gap-3.5">
        <Artwork seed={candidate.title} path={candidate.path} size={62} playing={isPlayingThis} rounded="rounded-[12px]" />

        <div className="min-w-0 flex-1">
          <MiddleTruncate
            text={candidate.title}
            approxCharPx={9.6}
            className="text-[17px] font-bold tracking-[-0.02em] text-[var(--text)]"
          />
          <div className="mt-0.5 truncate text-[12.5px] text-[var(--text-sec)]">
            {candidate.artist_or_folder} · {candidate.size_str}
          </div>
          <div className="mt-1 flex items-center gap-1">
            <MiddleTruncate
              text={candidate.path}
              approxCharPx={6.8}
              className="flex-1 text-[11.5px] text-[var(--text-muted)]"
            />
            <button
              type="button"
              title="复制文件路径"
              onClick={copyPath}
              className="flex h-6 w-6 shrink-0 cursor-pointer items-center justify-center rounded-[6px] text-[var(--text-muted)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
            >
              <Copy className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              title="在资源管理器中定位"
              onClick={() => desktopBridge.revealInExplorer(candidate.path)}
              className="flex h-6 w-6 shrink-0 cursor-pointer items-center justify-center rounded-[6px] text-[var(--text-muted)] hover:bg-[var(--sidebar-hover)] hover:text-[var(--text)]"
            >
              <FolderOpen className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        <div className="shrink-0 text-right">
          <div className="tabular-nums text-[26px] font-bold leading-none tracking-[-0.03em]" style={{ color: accent }}>
            {candidate.score.toFixed(2)}
          </div>
          <div className="mt-1 text-[11px] font-medium text-[var(--text-muted)]">
            综合得分 · {candidate.confidence.toUpperCase()}
          </div>
        </div>
      </div>

      {/* Fingerprint evidence inset box */}
      <div className="mac-card-alt rounded-[11px] px-3.5 py-2.5">
        <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px]">
          <div>
            <span className="text-[var(--text-muted)]">命中哈希 </span>
            <span className="tabular-nums font-semibold text-[var(--text)]">
              {candidate.matched_hashes.toLocaleString()}
              {queryUniqueHashes > 0 ? ` / ${queryUniqueHashes.toLocaleString()}` : ''}
            </span>
          </div>
          <div>
            <span className="text-[var(--text-muted)]">偏移对齐票 </span>
            <span className="tabular-nums font-semibold text-[var(--text)]">
              {candidate.best_offset_votes.toLocaleString()}
            </span>
          </div>
          <div>
            <span className="text-[var(--text-muted)]">匹配起点 </span>
            <span className="tabular-nums font-semibold text-[var(--text)]">{formatMmss(offset)}</span>
          </div>
        </div>

        <div className="mb-2.5 grid grid-cols-2 gap-4">
          <div>
            <div className="mb-1 flex items-center justify-between text-[11.5px]">
              <span className="text-[var(--text-sec)]">指纹覆盖率</span>
              <span className="tabular-nums font-semibold text-[var(--text)]">
                {(candidate.coverage_ratio * 100).toFixed(1)}%
              </span>
            </div>
            <div className="h-[5px] overflow-hidden rounded-full bg-[var(--control-hover)]">
              <motion.div
                initial={{ width: 0 }}
                animate={{ width: `${Math.min(100, candidate.coverage_ratio * 100)}%` }}
                transition={{ duration: 0.45, ease: 'easeOut' }}
                className="h-full rounded-full"
                style={{ background: 'var(--primary)' }}
              />
            </div>
          </div>

          <div>
            <div className="mb-1 flex items-center justify-between text-[11.5px]">
              <span className="text-[var(--text-sec)]">偏移集中度</span>
              <span className="tabular-nums font-semibold text-[var(--text)]">
                {(candidate.offset_concentration * 100).toFixed(1)}%
              </span>
            </div>
            <div className="h-[5px] overflow-hidden rounded-full bg-[var(--control-hover)]">
              <motion.div
                initial={{ width: 0 }}
                animate={{ width: `${Math.min(100, candidate.offset_concentration * 100)}%` }}
                transition={{ duration: 0.45, ease: 'easeOut', delay: 0.05 }}
                className="h-full rounded-full"
                style={{ background: accent }}
              />
            </div>
          </div>
        </div>

        {/* Clickable offset timeline */}
        <button
          type="button"
          onClick={() =>
            playTrack(candidate.path, {
              startSeconds: offset,
              clipDuration: clipDurationS,
              title: candidate.title,
              subtitle: candidate.artist_or_folder,
            })
          }
          className="group block w-full cursor-pointer text-left"
        >
          <div className="mb-1 flex items-center justify-between text-[11.5px]">
            <span className="tabular-nums text-[var(--text-sec)]">
              原曲偏移定位 · {formatMmss(offset)} — {formatMmss(offset + Math.max(4, clipDurationS))}
            </span>
            <span className="font-medium text-[var(--primary)] group-hover:underline">点击亮段起播</span>
          </div>
          <div className="relative h-[6px] w-full overflow-hidden rounded-full bg-[var(--control-hover)]">
            <div
              className="absolute inset-y-0 rounded-full transition-transform duration-150 group-hover:scale-y-125"
              style={{
                left: `${startPct}%`,
                width: `${widthPct}%`,
                background: 'var(--primary)',
              }}
            />
          </div>
        </button>
      </div>

      {reason && (
        <div className="mt-2.5 text-[12px] font-medium" style={{ color: accent }}>
          {reason}
        </div>
      )}
      {summaryText && (
        <MiddleTruncate text={summaryText} approxCharPx={6.8} className="mt-1 text-[11.5px] text-[var(--text-muted)]" />
      )}
      {extraActions && <div className="mt-3 flex flex-wrap items-center gap-2">{extraActions}</div>}
    </motion.div>
  )
}

function CandidateRow({
  rank,
  candidate,
  topScore,
  index,
}: {
  rank: number
  candidate: MatchCandidate
  topScore: number
  index: number
}) {
  const { playTrack } = useApp()
  const isHigh = candidate.confidence === 'high'
  const isMedium = candidate.confidence === 'medium'
  const isLow = !isHigh && !isMedium
  const pct = Math.max(4, Math.min(100, (candidate.score / Math.max(topScore, 1)) * 100))
  const barCol = isHigh
    ? 'var(--success)'
    : isMedium
      ? 'var(--warning)'
      : 'color-mix(in srgb, var(--text-muted) 55%, transparent)'
  const badgeStyle = isHigh
    ? { background: 'var(--success-soft)', color: 'var(--success)' }
    : isMedium
      ? { background: 'var(--warning-soft)', color: 'var(--warning)' }
      : { background: 'var(--control)', color: 'var(--text-muted)' }

  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2, delay: 0.04 * index }}
      className={`mac-card flex items-center gap-3 rounded-[11px] px-3.5 py-2.5 transition-all hover:bg-[var(--surface-hover)] ${
        isLow ? 'opacity-85 hover:opacity-100' : ''
      }`}
    >
      <span className="tabular-nums flex h-6 w-7 shrink-0 items-center justify-center rounded-[6px] bg-[var(--control)] text-[11.5px] font-semibold text-[var(--text-sec)]">
        #{rank}
      </span>
      <div className="min-w-0 flex-1">
        <MiddleTruncate
          text={candidate.title}
          approxCharPx={7.8}
          className="text-[13px] font-semibold text-[var(--text)]"
        />
        <MiddleTruncate
          text={`${candidate.artist_or_folder} · ${candidate.path}`}
          approxCharPx={6.6}
          className="text-[11.5px] text-[var(--text-muted)]"
        />
      </div>
      <div className="hidden h-[5px] w-[76px] shrink-0 overflow-hidden rounded-full bg-[var(--control-hover)] sm:block">
        <div className="h-full rounded-full" style={{ width: `${pct}%`, background: barCol }} />
      </div>
      <div className="shrink-0 text-right">
        <div className="flex items-center justify-end gap-1.5">
          <span
            className={`tabular-nums text-[12.5px] font-semibold ${
              isLow ? 'text-[var(--text-sec)]' : 'text-[var(--text)]'
            }`}
          >
            {candidate.score.toFixed(2)}
          </span>
          <span
            className="rounded-full px-1.5 py-0.5 text-[10px] font-semibold leading-none"
            style={badgeStyle}
          >
            {candidate.confidence.toUpperCase()}
          </span>
        </div>
        <div className="mt-0.5 tabular-nums text-[10.5px] text-[var(--text-muted)]">
          {candidate.best_offset_votes} 票 · {(candidate.offset_concentration * 100).toFixed(1)}% 集中
        </div>
      </div>
      <button
        type="button"
        title="试听"
        onClick={() =>
          playTrack(candidate.path, {
            startSeconds: candidate.best_offset_seconds || 0,
            title: candidate.title,
            subtitle: candidate.artist_or_folder,
          })
        }
        className="flex h-7 w-7 shrink-0 cursor-pointer items-center justify-center rounded-full border border-[var(--border)] bg-[var(--control)] text-[var(--text)] transition-colors hover:bg-[var(--control-hover)]"
      >
        <Play className="ml-0.5 h-3 w-3 fill-current" />
      </button>
    </motion.div>
  )
}

function OutcomeBanner({
  title,
  reason,
  summaryText,
  icon,
  level = 'warning',
  actions,
}: {
  title: string
  reason?: string
  summaryText?: string
  icon: 'alert' | 'mute' | 'search'
  level?: 'warning' | 'danger' | 'info'
  actions?: React.ReactNode
}) {
  const accent = level === 'danger' ? 'var(--danger)' : level === 'info' ? 'var(--primary)' : 'var(--warning)'
  const soft = level === 'danger' ? 'var(--danger-soft)' : level === 'info' ? 'var(--primary-soft)' : 'var(--warning-soft)'
  const IconComp = icon === 'mute' ? VolumeX : icon === 'search' ? SearchX : AlertCircle

  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      className="mac-card rounded-[14px] p-4"
      style={{ borderColor: `color-mix(in srgb, ${accent} 38%, var(--border))` }}
    >
      <div className="flex items-start gap-3">
        <div
          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[10px]"
          style={{ background: soft, color: accent }}
        >
          <IconComp className="h-[18px] w-[18px]" strokeWidth={2.1} />
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-[14.5px] font-bold" style={{ color: accent }}>
            {title}
          </div>
          {reason && <div className="mt-0.5 text-[12.5px] text-[var(--text-sec)]">{reason}</div>}
          {summaryText && (
            <MiddleTruncate text={summaryText} approxCharPx={6.8} className="mt-1.5 text-[11.5px] text-[var(--text-muted)]" />
          )}
          {actions && <div className="mt-3 flex flex-wrap items-center gap-2">{actions}</div>}
        </div>
      </div>
    </motion.div>
  )
}

export function FileMatchResults({
  result,
  notice,
}: {
  result: MatchResultData | null
  notice: { title: string; level: string } | null
}) {
  if (notice) {
    return (
      <OutcomeBanner
        title={notice.title}
        icon="alert"
        level={notice.level === 'danger' ? 'danger' : 'warning'}
      />
    )
  }
  if (!result) return null

  const top = result.best
  if (!top) {
    const cands = result.top_candidates || []
    const maxScore = Math.max(1, ...cands.map((c) => c.score))
    return (
      <div className="flex flex-col gap-2.5">
        <OutcomeBanner
          title="未找到可信匹配；以下候选仅供参考"
          reason="可以尝试更换更清晰的片段，或在系统配置中微调匹配阈值。"
          icon="search"
        />
        {cands.map((c, idx) => (
          <CandidateRow key={`${c.path}-${idx}`} rank={idx + 1} candidate={c} topScore={maxScore} index={idx} />
        ))}
      </div>
    )
  }

  const others = (result.top_candidates || []).slice(1)
  const maxScore = Math.max(1, top.score, ...others.map((c) => c.score))
  const isHigh = top.confidence === 'high'
  return (
    <div className="flex flex-col gap-2.5">
      <HeroMatchCard
        candidate={top}
        badgeText={isHigh ? '高置信度 · 可信匹配' : '疑似匹配（中等置信度）'}
        accentVar={isHigh ? 'success' : 'warning'}
        queryUniqueHashes={result.query_unique_hashes}
      />
      {others.length > 0 && (
        <>
          <div className="pt-1 text-[12.5px] font-semibold text-[var(--text-sec)]">其他候选结果</div>
          {others.map((c, idx) => (
            <CandidateRow key={`${c.path}-${idx}`} rank={idx + 2} candidate={c} topScore={maxScore} index={idx} />
          ))}
        </>
      )}
    </div>
  )
}

export function LiveMatchResults({
  outcome,
  notice,
  onExtend,
  onRetry,
  onPlayRecording,
  onExportRecording,
}: {
  outcome: LiveOutcomeData | null
  notice: { title: string; level: string } | null
  onExtend: () => void
  onRetry: () => void
  onPlayRecording: () => void
  onExportRecording: () => void
}) {
  if (notice && !outcome) {
    return (
      <OutcomeBanner
        title={notice.title}
        icon="alert"
        level={notice.level === 'danger' ? 'danger' : 'warning'}
      />
    )
  }
  if (!outcome) return null

  const actionRow = (includeExtend: boolean) => (
    <>
      {includeExtend && (
        <button
          type="button"
          onClick={onExtend}
          className="inline-flex h-[30px] cursor-pointer items-center gap-1.5 rounded-[8px] px-3 text-[12.5px] font-semibold text-white transition-opacity hover:opacity-92"
          style={{ background: 'var(--primary)' }}
        >
          续录 +{Math.round(outcome.extend_listen_s)}s
        </button>
      )}
      {outcome.has_audio && (
        <>
          <button
            type="button"
            onClick={onPlayRecording}
            className="inline-flex h-[30px] cursor-pointer items-center gap-1.5 rounded-[8px] border border-[var(--border-strong)] bg-[var(--surface)] px-3 text-[12.5px] font-medium text-[var(--text)] hover:bg-[var(--surface-hover)]"
          >
            <Play className="h-3.5 w-3.5 fill-current" />
            试听录音
          </button>
          <button
            type="button"
            onClick={onExportRecording}
            className="inline-flex h-[30px] cursor-pointer items-center gap-1.5 rounded-[8px] border border-[var(--border-strong)] bg-[var(--surface)] px-3 text-[12.5px] font-medium text-[var(--text)] hover:bg-[var(--surface-hover)]"
          >
            <Download className="h-3.5 w-3.5" />
            保存 WAV
          </button>
        </>
      )}
      <button
        type="button"
        onClick={onRetry}
        className="inline-flex h-[30px] cursor-pointer items-center gap-1.5 rounded-[8px] border border-[var(--border-strong)] bg-[var(--surface)] px-3 text-[12.5px] font-medium text-[var(--text)] hover:bg-[var(--surface-hover)]"
      >
        <RefreshCw className="h-3.5 w-3.5" />
        重新录制
      </button>
    </>
  )

  if ((outcome.status === 'high_match' || outcome.status === 'medium_match') && outcome.result?.best) {
    const top = outcome.result.best
    const isHigh = outcome.status === 'high_match'
    let badge = isHigh ? `高置信度 · ${outcome.match_source_label}` : '疑似匹配（中等置信度）'
    if (outcome.corroborated) badge += isHigh ? ' · 交叉确认' : ' · 连续两段交叉确认'
    const others = (outcome.result.top_candidates || []).slice(1)
    const maxScore = Math.max(1, top.score, ...others.map((c) => c.score))

    return (
      <div className="flex flex-col gap-2.5">
        <HeroMatchCard
          candidate={top}
          badgeText={badge}
          accentVar={isHigh ? 'success' : 'warning'}
          queryUniqueHashes={outcome.result.query_unique_hashes}
          clipDurationS={outcome.recorded_duration_s}
          reason={outcome.reason}
          summaryText={outcome.summary_text}
          extraActions={actionRow(!isHigh)}
        />
        {others.length > 0 && (
          <>
            <div className="pt-1 text-[12.5px] font-semibold text-[var(--text-sec)]">其他候选结果</div>
            {others.map((c, idx) => (
              <CandidateRow key={`${c.path}-${idx}`} rank={idx + 2} candidate={c} topScore={maxScore} index={idx} />
            ))}
          </>
        )}
      </div>
    )
  }

  if (outcome.status === 'no_audio') {
    return (
      <OutcomeBanner
        title="未检测到有效音频输入"
        reason={outcome.reason}
        summaryText={outcome.summary_text}
        icon="mute"
        actions={actionRow(false)}
      />
    )
  }

  const cands = outcome.result?.top_candidates || []
  const maxScore = Math.max(1, ...cands.map((c) => c.score))
  return (
    <div className="flex flex-col gap-2.5">
      <OutcomeBanner
        title="本地曲库未找到可信匹配"
        reason={outcome.reason}
        summaryText={outcome.summary_text}
        icon="search"
        actions={actionRow(true)}
      />
      {cands.length > 0 && (
        <>
          <div className="pt-1 text-[12.5px] font-semibold text-[var(--text-sec)]">低置信度候选（仅供参考）</div>
          {cands.map((c, idx) => (
            <CandidateRow key={`${c.path}-${idx}`} rank={idx + 1} candidate={c} topScore={maxScore} index={idx} />
          ))}
        </>
      )}
    </div>
  )
}
