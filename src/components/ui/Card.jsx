export function Card({ children, style, onClick, className = '' }) {
  return (
    <div
      className={`surface-card${onClick ? ' interactive' : ''}${className ? ` ${className}` : ''}`}
      onClick={onClick}
      style={{
        padding: 18,
        ...style,
        cursor: onClick ? 'pointer' : undefined,
      }}
    >
      {children}
    </div>
  );
}
