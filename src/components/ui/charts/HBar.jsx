import { C } from '../../../constants.js';
import { pct } from '../../../utils/format.js';

export function HBar({ data, maxItems = 8, color = C.red, fmtVal }) {
  // Alguns nomes vêm da planilha com espaços sobrando (ou, raramente,
  // vazios) — sem o trim/fallback aqui o rótulo podia renderizar em
  // branco mesmo com a barra e o valor certos.
  const top = [...data]
    .map((d) => ({ ...d, n: String(d.n ?? '').trim() || 'Item sem nome' }))
    .sort((a, b) => b.v - a.v)
    .slice(0, maxItems);
  const max = top[0]?.v || 1;

  return (
    <div className="hbar-list">
      {top.map((d, i) => {
        const col = typeof color === 'function' ? color(d, i) : color;
        return (
          <div key={i} className="hbar-row">
            <div title={d.n} className="hbar-label">{d.n}</div>
            <div className="hbar-track">
              <div
                className="hbar-fill"
                style={{ width: `${pct(d.v, max)}%`, background: col }}
              />
            </div>
            <div className="hbar-val">
              {fmtVal ? fmtVal(d.v) : d.v.toLocaleString('pt-BR')}
            </div>
          </div>
        );
      })}
      {top.length === 0 && (
        <div className="empty-state" style={{ padding: '20px 12px' }}>
          Sem dados neste recorte
        </div>
      )}
    </div>
  );
}
