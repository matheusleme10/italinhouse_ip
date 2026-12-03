export function PageSkeleton({ label = 'Carregando…' }) {
  return (
    <div className="ui-skeleton-page" role="status" aria-label={label}>
      <div className="ui-skeleton" style={{ width: 220, height: 24 }} />
      <div className="ui-skeleton" style={{ width: '55%', height: 14 }} />
      <div className="ui-skeleton-kpis">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="ui-skeleton" style={{ height: 92 }} />
        ))}
      </div>
      <div className="ui-skeleton" style={{ height: 240 }} />
    </div>
  );
}
