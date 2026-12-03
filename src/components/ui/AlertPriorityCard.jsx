import { C } from '../../constants.js';
import { Card } from './Card.jsx';
import { Ic } from './Icon.jsx';
import { Pill } from './Pill.jsx';

export function AlertRow({ color, bg, border, ignored, children }) {
  return (
    <div style={{
      display: 'flex', gap: 10, alignItems: 'flex-start', padding: '10px 13px',
      background: bg, borderRadius: 8, border: `1px solid ${border}`,
      opacity: ignored ? 0.58 : 1,
    }}
    >
      <Ic n="alert" s={14} c={color} style={{ marginTop: 2, flexShrink: 0 }} />
      <div style={{ flex: 1, minWidth: 0, fontSize: 12.5, lineHeight: 1.45, color: C.text }}>{children}</div>
    </div>
  );
}

export function AlertGroup({ label, rows }) {
  if (!rows.length) return null;
  return (
    <div style={{ marginBottom: 6 }}>
      <div style={{
        display: 'flex', alignItems: 'center', gap: 6,
        fontSize: 11, fontWeight: 700, letterSpacing: '0.04em', color: C.muted,
        textTransform: 'uppercase', margin: '4px 0 8px', paddingTop: 10, borderTop: `1px dashed ${C.border}`,
      }}
      >
        <span>{label}</span>
        <span className="tabular-nums" style={{ opacity: 0.75 }}>({rows.length})</span>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>{rows}</div>
    </div>
  );
}

export function PriorityCard({ icon, iconColor, iconBg, title, subtitle, titleColor, groups }) {
  const totalCount = groups.reduce((sum, g) => sum + g.rows.length, 0);
  if (!totalCount) return null;
  return (
    <Card className="alerts-priority-card" style={{ borderLeftColor: iconColor }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginBottom: 8 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <div style={{
            width: 30, height: 30, borderRadius: 8, background: iconBg,
            display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0,
          }}
          >
            <Ic n={icon} s={15} c={iconColor} />
          </div>
          <div>
            <div style={{ fontWeight: 700, fontSize: 13.5, color: titleColor }}>{title}</div>
            <div style={{ fontSize: 11.5, color: C.muted }}>{subtitle}</div>
          </div>
        </div>
        <Pill color={iconColor} bg={iconBg} s={11}>{totalCount}</Pill>
      </div>
      {groups.map((group) => <AlertGroup key={group.label} label={group.label} rows={group.rows} />)}
    </Card>
  );
}
