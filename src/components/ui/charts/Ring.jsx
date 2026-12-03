import { C } from '../../../constants.js';

export function Ring({ v, size = 48 }) {
  const safe = Math.max(0, Math.min(100, Number(v) || 0));
  const color = safe >= 80 ? C.green : safe >= 60 ? C.amber : C.red;
  const r = size / 2 - 4;
  const circ = 2 * Math.PI * r;
  const dash = circ * (safe / 100);

  return (
    <svg width={size} height={size} style={{ transform: 'rotate(-90deg)', flexShrink: 0 }} aria-hidden="true">
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--bg-muted)" strokeWidth={4.5} />
      <circle
        cx={size / 2}
        cy={size / 2}
        r={r}
        fill="none"
        stroke={color}
        strokeWidth={4.5}
        strokeDasharray={`${dash} ${circ - dash}`}
        strokeLinecap="round"
      />
      <text
        x={size / 2}
        y={size / 2}
        textAnchor="middle"
        dominantBaseline="central"
        style={{
          fontSize: Math.max(10, Math.round(size * 0.23)),
          fontWeight: 700,
          fill: color,
          fontVariantNumeric: 'tabular-nums',
          transform: 'rotate(90deg)',
          transformOrigin: `${size / 2}px ${size / 2}px`,
        }}
      >
        {safe}%
      </text>
    </svg>
  );
}
