import { C } from '../../constants.js';

export function Pill({ children, color = C.red, bg = C.redL, s = 11 }) {
  return (
    <span
      className="ui-pill"
      style={{
        background: bg,
        color,
        fontSize: Math.max(10, s),
      }}
    >
      {children}
    </span>
  );
}
