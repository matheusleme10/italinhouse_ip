import { C } from '../../../constants.js';

export function Gauge({ value, size = 196 }) {
  const safeValue = Math.max(0, Math.min(100, Number(value) || 0));
  const color = safeValue >= 80 ? C.green : safeValue >= 60 ? C.amber : C.red;
  const label = safeValue >= 80 ? 'Ótimo' : safeValue >= 60 ? 'Atenção' : 'Crítico';
  const R = size / 2 - 16;
  const toRad = (d) => (d * Math.PI) / 180;
  const angle = (safeValue / 100) * 180;
  const endX = size / 2 + R * Math.cos(toRad(180 - angle));
  const endY = size / 2 - R * Math.sin(toRad(180 - angle));
  const bgPath = `M ${size / 2 - R} ${size / 2} A ${R} ${R} 0 0 1 ${size / 2 + R} ${size / 2}`;
  const fillPath = safeValue > 0
    ? `M ${size / 2 - R} ${size / 2} A ${R} ${R} 0 ${angle > 180 ? 1 : 0} 1 ${endX} ${endY}`
    : '';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }} role="img" aria-label={`Disponibilidade ${safeValue}% — ${label}`}>
      <svg width={size} height={size / 2 + 26}>
        <path d={bgPath} fill="none" stroke="var(--bg-muted)" strokeWidth={12} strokeLinecap="round" />
        {fillPath && (
          <path d={fillPath} fill="none" stroke={color} strokeWidth={12} strokeLinecap="round" style={{ transition: 'all .35s ease' }} />
        )}
        <text
          x={size / 2}
          y={size / 2 - 2}
          textAnchor="middle"
          style={{ fontSize: 28, fontWeight: 700, fill: 'var(--text-primary)', fontVariantNumeric: 'tabular-nums' }}
        >
          {safeValue}%
        </text>
        <text
          x={size / 2}
          y={size / 2 + 18}
          textAnchor="middle"
          style={{ fontSize: 11.5, fontWeight: 600, fill: color }}
        >
          {label}
        </text>
      </svg>
    </div>
  );
}
