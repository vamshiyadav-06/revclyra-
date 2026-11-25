export type AdminTileTone = 'brand' | 'success' | 'warn' | 'violet' | 'danger' | 'neutral';

interface AdminTileProps {
  label: string;
  /** null while loading or when the source failed; never a placeholder number. */
  value: number | null;
  /** Colour of the small status dot before the label ('neutral' shows none). */
  tone?: AdminTileTone;
  hint?: string;
  loading?: boolean;
  error?: boolean;
  /** Display format for the value (default: locale-grouped integer). */
  format?: (value: number) => string;
}

/** One figure in a stats strip. Shows a skeleton while loading and "Unavailable" if its endpoint failed. */
export function AdminTile({
  label,
  value,
  tone = 'neutral',
  hint,
  loading = false,
  error = false,
  format = (n) => n.toLocaleString(),
}: AdminTileProps) {
  return (
    <div className={`adm-tile adm-tone-${tone}`} aria-busy={loading || undefined}>
      <span className="adm-tile-label">{label}</span>
      {loading ? (
        <span className="adm-skeleton adm-tile-skeleton" aria-label={`${label}: loading`} />
      ) : error || value === null ? (
        <span className="adm-tile-value adm-tile-unavailable">Unavailable</span>
      ) : (
        <span className="adm-tile-value">{format(value)}</span>
      )}
      {hint && !loading && <span className="adm-tile-hint">{hint}</span>}
    </div>
  );
}
