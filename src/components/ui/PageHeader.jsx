export function PageHeader({ eyebrow, title, description, meta = null }) {
  return (
    <header className="ui-page-header">
      <div className="ui-page-header-copy">
        {eyebrow && <span className="eyebrow">{eyebrow}</span>}
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {meta && <div className="ui-page-header-meta">{meta}</div>}
    </header>
  );
}
