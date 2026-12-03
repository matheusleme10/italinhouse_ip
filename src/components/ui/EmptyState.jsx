import { Ic } from './Icon.jsx';

export function EmptyState({ icon = 'item', title = 'Nenhum dado disponível', description = '', action = null }) {
  return (
    <div className="ui-empty">
      <div className="ui-empty-icon">
        <Ic n={icon} s={20} c="currentColor" />
      </div>
      <div className="ui-empty-title">{title}</div>
      {description && <div className="ui-empty-desc">{description}</div>}
      {action}
    </div>
  );
}
