import { useQuery } from '@tanstack/react-query';
import { listSippPresets } from '../../api/sipp';
import { Button } from '../../components/ui/Button';
import { Spinner } from '../../components/ui/Spinner';
import type { SippRunConfig, SippPresetDefaults } from '../../types/sipp';

interface SippPresetGridProps {
  isRunning: boolean;
  onRun: (config: Partial<SippRunConfig>, presetId: number) => void;
}


const PRESET_ACCENT = 'var(--t-accent-line)';

export function SippPresetGrid({ isRunning, onRun }: SippPresetGridProps) {
  const { data: presets, isLoading, isError } = useQuery({
    queryKey: ['sipp', 'presets'],
    queryFn: listSippPresets,
    staleTime: 5 * 60 * 1000,
  });

  if (isLoading) {
    return (
      <div className="flex items-center gap-2.5 text-[color:var(--t-text-dim)] py-8">
        <Spinner /> Loading presets…
      </div>
    );
  }

  if (isError) {
    return (
      <div
        style={{
          padding: '12px 16px',
          borderRadius: 10,
          background: 'color-mix(in srgb, var(--t-danger-solid) 8%, transparent)',
          border: '1px solid color-mix(in srgb, var(--t-danger-solid) 20%, transparent)',
          color: 'var(--t-danger-fg)',
          fontSize: '0.875rem',
        }}
      >
        Failed to load SIPp presets.
      </div>
    );
  }

  if (!presets || presets.length === 0) {
    return <p style={{ color: 'var(--t-text-dim)', fontSize: '0.875rem', padding: '16px 0' }}>No presets available.</p>;
  }

  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
      {presets.map((preset) => {
        // `GET /sipp/presets` shape: call_rate / call_limit / duration_seconds / scenario.
        const d: SippPresetDefaults = preset.defaults ?? {};

        return (
          <div
            key={preset.id}
            style={{
              background: 'linear-gradient(135deg, var(--t-surface) 0%, var(--t-surface) 100%)',
              border: '1px solid var(--t-line)',
              borderRadius: 16,
              padding: '20px',
              display: 'flex',
              flexDirection: 'column',
              gap: 16,
              boxShadow: '0 4px 20px color-mix(in srgb, var(--u-shadow) 30%, transparent)',
              transition: 'border-color 0.2s, box-shadow 0.2s',
              position: 'relative',
              overflow: 'hidden',
            }}
            onMouseEnter={(e) => {
              (e.currentTarget as HTMLDivElement).style.borderColor = `color-mix(in srgb, ${PRESET_ACCENT} 25%, transparent)`;
              (e.currentTarget as HTMLDivElement).style.boxShadow = `0 0 0 1px color-mix(in srgb, ${PRESET_ACCENT} 13%, transparent), 0 8px 30px color-mix(in srgb, var(--u-shadow) 40%, transparent)`;
            }}
            onMouseLeave={(e) => {
              (e.currentTarget as HTMLDivElement).style.borderColor = 'var(--t-line)';
              (e.currentTarget as HTMLDivElement).style.boxShadow = '0 4px 20px color-mix(in srgb, var(--u-shadow) 30%, transparent)';
            }}
          >
            {/* Top accent line */}
            <div
              style={{
                position: 'absolute',
                top: 0,
                left: 24,
                right: 24,
                height: 2,
                background: `linear-gradient(90deg, transparent, color-mix(in srgb, ${PRESET_ACCENT} 50%, transparent), transparent)`,
                opacity: 0.4,
              }}
            />

            <div>
              <div
                style={{
                  fontSize: '0.9rem',
                  fontWeight: 700,
                  color: 'var(--t-text)',
                  letterSpacing: '-0.01em',
                }}
              >
                {preset.name}
              </div>
              {preset.description && (
                <p
                  style={{
                    fontSize: '0.78rem',
                    color: 'var(--t-text-dim)',
                    marginTop: 6,
                    lineHeight: 1.55,
                  }}
                >
                  {preset.description}
                </p>
              )}
            </div>

            {/* Default params grid */}
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: '1fr 1fr',
                gap: '6px 16px',
                fontSize: '0.78rem',
                background: 'var(--t-surface-sunken)',
                borderRadius: 10,
                padding: '12px',
                border: '1px solid var(--t-line-soft)',
              }}
            >
              <ParamRow label="Rate" value={`${d.call_rate ?? '—'} CPS`} />
              <ParamRow label="Calls" value={String(d.call_limit ?? '—')} />
              <ParamRow label="Timeout" value={d.duration_seconds != null ? `${d.duration_seconds}s` : '—'} />
              <ParamRow label="Target" value="Set on the runner" />
            </div>

            <div style={{ marginTop: 'auto' }}>
              <Button
                size="sm"
                disabled={isRunning}
                onClick={() =>
                  onRun(
                    {
                      preset_id: preset.id,
                      call_rate: Number(d.call_rate ?? 1),
                      call_limit: Number(d.call_limit ?? 1),
                      duration_seconds: Number(d.duration_seconds ?? 10),
                      scenario: d.scenario ?? null,
                    },
                    preset.id,
                  )
                }
              >
                {isRunning ? 'Running…' : 'Run Test'}
              </Button>
            </div>
          </div>
        );
      })}
    </div>
  );
}

function ParamRow({ label, value }: { label: string; value: string }) {
  return (
    <>
      <span style={{ color: 'var(--t-text-faint)' }}>{label}</span>
      <span
        style={{
          fontWeight: 600,
          color: 'var(--t-text)',
          fontVariantNumeric: 'tabular-nums',
        }}
      >
        {value}
      </span>
    </>
  );
}
