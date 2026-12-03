import { C } from '../../constants.js';
import { Ic } from './Icon.jsx';

export function Kpi({ label, value, sub, icon, accent = C.red, accentBg = C.redL, small }) {
  return (
    <div className="kpi-card">
      <div className="kpi-card-top">
        <div className="kpi-card-label">{label}</div>
        {icon && (
          <div className="kpi-card-icon" style={{ background: accentBg }}>
            <Ic n={icon} s={15} c={accent} />
          </div>
        )}
      </div>
      <div className={small ? 'kpi-card-value is-small' : 'kpi-card-value'}>
        {value}
      </div>
      {sub && <div className="kpi-card-sub">{sub}</div>}
    </div>
  );
}
