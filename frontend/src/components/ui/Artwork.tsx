import { useEffect, useState } from 'react'
import { Music } from 'lucide-react'
import { api, trackGradient } from '../../lib/api'

interface ArtworkProps {
  seed: string
  path?: string | null
  size?: number
  playing?: boolean
  rounded?: string
}

export function Artwork({ seed, path, size = 44, playing = false, rounded = 'rounded-[10px]' }: ArtworkProps) {
  const [hasCover, setHasCover] = useState(Boolean(path && path !== '__live_preview__'))
  const [c1, c2] = trackGradient(seed || 'Music-ID')

  useEffect(() => {
    setHasCover(Boolean(path && path !== '__live_preview__'))
  }, [path])

  return (
    <div
      className={`relative shrink-0 overflow-hidden ${rounded} border border-black/10 dark:border-white/10`}
      style={{
        width: size,
        height: size,
        background: `linear-gradient(135deg, ${c1}, ${c2})`,
      }}
    >
      {hasCover && path && path !== '__live_preview__' ? (
        <img
          src={api.coverUrl(path)}
          alt=""
          className="h-full w-full object-cover"
          onError={() => setHasCover(false)}
        />
      ) : (
        <div className="flex h-full w-full items-center justify-center bg-[radial-gradient(circle_at_25%_20%,rgba(255,255,255,0.28),transparent_62%)]">
          <Music className="text-white/95 drop-shadow-sm" style={{ width: Math.round(size * 0.44), height: Math.round(size * 0.44) }} strokeWidth={2.1} />
        </div>
      )}

      {playing && (
        <div className="absolute inset-0 flex items-end justify-center gap-[3px] bg-black/35 pb-2.5 backdrop-blur-[1px]">
          <span className="h-3.5 w-[3px] animate-[pulse_0.65s_ease-in-out_infinite] rounded-full bg-white" />
          <span className="h-5 w-[3px] animate-[pulse_0.5s_ease-in-out_0.15s_infinite] rounded-full bg-white" />
          <span className="h-2.5 w-[3px] animate-[pulse_0.75s_ease-in-out_0.3s_infinite] rounded-full bg-white" />
        </div>
      )}
    </div>
  )
}
