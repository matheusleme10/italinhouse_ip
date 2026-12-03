import { formatPrice, optionState } from '../../utils/ifood-official.js';
import { unavailableOptionCount } from '../../utils/ifood-views.js';
import { KindBadge, TechnicalDetails } from './AvailabilityTable.jsx';
import { ScheduleCell } from './ScheduleEditor.jsx';

// Cardápio como o operador pensa nele: uma seção por categoria, com os produtos e os adicionais logo abaixo.
// Pausar/reativar fica na página Disponibilidade; criar/editar fica nos formulários autorizados. A agenda de disponibilidade do produto
// (turnos por dia da semana) fica nos detalhes do produto: todos a consultam, só a administração (com escrita liberada) a edita.

function Addons({ item }) {
  const groups = item.optionGroups || [];
  if (!groups.length) return <small>—</small>;
  const down = unavailableOptionCount(item);
  return (
    <details className="ifo-options">
      <summary>{groups.length} grupo(s){down ? ` — ${down} indisponível(is)` : ''}</summary>
      {groups.map((group) => (
        <div key={group.id || group.name}><b>{group.name || 'Grupo'}</b>
          <ul>{(group.options || []).map((option) => {
            const state = optionState(option);
            return <li key={option.id || option.productId} className={option.available === false ? 'ifo-opt-paused' : ''}>
              {option.name || 'Adicional'} · {formatPrice(option.price)} · <span className={`ifo-badge ifo-${state.tone}`}>{state.label}</span></li>;
          })}</ul>
        </div>
      ))}
    </details>
  );
}

export function MenuByCategory({ groups, showTechnical = false, schedule = null }) {
  if (!groups.length) return <div className="access-empty">Nenhuma categoria ou produto para estes filtros.</div>;
  return (
    <div className="ifo-menu">
      {groups.map((group) => {
        const paused = group.status && group.status !== 'AVAILABLE';
        return (
          <details key={group.id} className="ifo-cat" open={group.items.length > 0 && groups.length <= 6}>
            <summary><strong>{group.name}</strong>
              <span className="ifo-cat-meta">{group.items.length === group.total ? `${group.total} produto(s)` : `${group.items.length} de ${group.total} produto(s)`}</span>
              {paused && <span className="ifo-badge ifo-manual">Categoria pausada</span>}
            </summary>
            {group.items.length ? (
              <div className="access-table-wrap"><table className="access-table ifo-items ifo-cardrows">
                <thead><tr><th>Produto</th><th>Preço</th><th>Situação</th><th>Adicionais</th><th>Agenda</th></tr></thead>
                <tbody>{group.items.map((item) => (
                  <tr key={item.id || item.productId || item.name}>
                    <td><strong>{item.name || 'Produto sem nome'}</strong>{showTechnical && <TechnicalDetails item={item} />}</td>
                    <td data-label="Preço">{formatPrice(item.price)}</td>
                    <td data-label="Situação"><KindBadge kind={item.availability} /></td>
                    <td data-label="Adicionais"><Addons item={item} /></td>
                    <td data-label="Agenda"><ScheduleCell item={item} editor={schedule} canEdit={showTechnical && Boolean(schedule)} /></td>
                  </tr>
                ))}</tbody>
              </table></div>
            ) : <p className="ifo-muted">Nenhum produto nesta categoria.</p>}
          </details>
        );
      })}
    </div>
  );
}
