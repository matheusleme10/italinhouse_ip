export function IHMonogram({ className = '', text = 'IH' }) {
  return <span className={`ih-monogram ${className}`.trim()} aria-hidden="true">{text}</span>;
}

// Marca gráfica do tema ativo: logo oficial quando configurado (`mark.logo`), senão o monograma. Sem marca → o monograma IH de sempre.
export function BrandMark({ mark = null, className = '' }) {
  if (mark?.logo) return <img className={`brand-logo ${className}`.trim()} src={mark.logo} alt="" aria-hidden="true" />;
  return <IHMonogram className={`${mark?.gradient ? 'ih-monogram-brand ' : ''}${className}`.trim()} text={mark?.text || 'IH'} />;
}
