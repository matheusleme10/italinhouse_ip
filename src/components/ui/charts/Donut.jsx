import { PAL } from '../../../constants.js';
import { pct } from '../../../utils/format.js';

export function Donut({ data, size = 152 }) {
  const r = size / 2 - 12;
  const circ = 2 * Math.PI * r;
  const total = data.reduce((s, d) => s + d.v, 0) || 1;
  let off = 0;

  return (
    <div className="donut-wrap">
      <svg width={size} height={size} style={{ transform: 'rotate(-90deg)', flexShrink: 0 }} role="img" aria-label="Distribuição por categoria">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--bg-muted)" strokeWidth={18} />
        {data.map((d, i) => {
          const dash = circ * (d.v / total);
          const el = (
            <circle
              key={i}
              cx={size / 2}
              cy={size / 2}
              r={r}
              fill="none"
              stroke={PAL[i % PAL.length]}
              strokeWidth={18}
              strokeDasharray={`${dash} ${circ - dash}`}
              strokeDashoffset={-off}
            />
          );
          off += dash;
          return el;
        })}
      </svg>
      <div className="donut-legend">
        {data.slice(0, 7).map((d, i) => (
          <div key={i} className="donut-legend-row">
            <span className="donut-swatch" style={{ background: PAL[i % PAL.length] }} />
            <span className="donut-name" title={d.n}>{d.n}</span>
            <span className="donut-pct">{pct(d.v, total)}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}
