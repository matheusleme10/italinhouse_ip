import { AVAILABILITY, formatPrice, optionState, statusLine } from '../../utils/ifood-official.js';
import { canActOnOption, targetFromItem, targetFromOption } from '../../utils/ifood-availability.js';
import { unavailableOptionCount, uniqueReasonLabels } from '../../utils/ifood-views.js';
import { RowAction } from './AvailabilityActions.jsx';

// Listagem operacional: produto, categoria, unidade, preço, situação (com o motivo em português) e os botões Pausar/Reativar.
// UUIDs, códigos de motivo e o status geral x canal ficam em "Detalhes técnicos", recolhidos e só para a administração.

export function KindBadge({ kind }) {
  const meta = AVAILABILITY[kind] || { label: kind, tone: 'restriction' };
  return <span className={`ifo-badge ifo-${meta.tone}`} title={meta.hint}>{meta.label}</span>;
}

export function ReasonText({ item }) {
  const labels = uniqueReasonLabels(item);
  if (labels.length) return <ul className="ifo-reason-list">{labels.map((label) => <li key={label}>{label}</li>)}</ul>;
  if (item.availability === 'unexplained') return <small>O iFood não informou o motivo.</small>;
  if (item.availability === 'unknown') return <small>Sem status na leitura do iFood.</small>;
  return null;
}

export function TechnicalDetails({ item }) {
  return (
    <details className="ifo-tech">
      <summary>Detalhes técnicos</summary>
      <dl className="ifo-dl">
        <dt>ID do item</dt><dd><code>{item.id || '—'}</code></dd>
        {item.productId && <><dt>ID do produto</dt><dd><code>{item.productId}</code></dd></>}
        {item.externalCode && <><dt>Código externo</dt><dd>{item.externalCode}</dd></>}
        <dt>Status</dt><dd>{statusLine(item)}</dd>
        {item.reasons?.length > 0 && <><dt>Códigos do iFood</dt><dd>{item.reasons.map((r) => <code key={r.code} className="ifo-code-pill">{r.code}</code>)}</dd></>}
      </dl>
    </details>
  );
}

function OptionGroups({ item, actions, scope, open = false }) {
  const groups = item.optionGroups || [];
  if (!groups.length) return null;
  const down = unavailableOptionCount(item);
  const unknown = groups.some((g) => g.unknownOptions);
  return (
    <details className="ifo-options" open={open && down > 0}>
      <summary>{groups.length} grupo(s) de adicionais{down ? ` — ${down} indisponível(is)` : ''}{unknown ? ' — há não verificados' : ''}</summary>
      {groups.map((group) => (
        <div key={group.id || group.name}><b>{group.name || 'Grupo'}</b>{group.status && group.status !== 'AVAILABLE' ? <small> grupo {group.status}</small> : null}
          <ul>{(group.options || []).map((option) => {
            const state = optionState(option);
            return (
              <li key={option.id || option.productId} className={option.available === false ? 'ifo-opt-paused' : ''}>
                {option.name || 'Adicional'} · {formatPrice(option.price)} · <span className={`ifo-badge ifo-${state.tone}`}>{state.label}</span>
                {actions && canActOnOption(option) && option.id && item.id && <RowAction compact actions={actions} target={targetFromOption(item, group, option, { scope })} />}
              </li>
            );
          })}</ul>
        </div>
      ))}
    </details>
  );
}

export function OptionsNote({ item }) {
  const down = unavailableOptionCount(item);
  return down ? <small className="ifo-opts-note">{down === 1 ? '1 adicional indisponível' : `${down} adicionais indisponíveis`}</small> : null;
}

// `data-label` alimenta o layout em cartões do celular (a tabela larga some; cada linha vira um cartão com o botão à vista).
export function AvailabilityTable({ items, actions = null, scope = 'all', unitName = '', showTechnical = false, openOptions = false }) {
  if (!items.length) return <div className="access-empty">Nenhum produto para estes filtros.</div>;
  return (
    <div className="access-table-wrap" aria-busy={actions?.refreshing ? 'true' : undefined}><table className="access-table ifo-items ifo-avail-table ifo-cardrows">
      <thead><tr><th>Produto</th><th>Categoria</th><th>Unidade</th><th>Preço</th><th>Situação</th>{actions && <th>Ação</th>}</tr></thead>
      <tbody>{items.map((item) => (
        <tr key={item.id || item.productId || item.name}>
          <td><strong>{item.name || 'Produto sem nome'}</strong>
            <OptionGroups item={item} actions={actions} scope={scope} open={openOptions} />
            {showTechnical && <TechnicalDetails item={item} />}
          </td>
          <td data-label="Categoria">{item.categoryName || '—'}{item.categoryStatus && item.categoryStatus !== 'AVAILABLE' ? <small>categoria pausada</small> : null}</td>
          <td data-label="Unidade">{unitName || '—'}</td>
          <td data-label="Preço">{formatPrice(item.price)}</td>
          <td data-label="Situação"><div><KindBadge kind={item.availability} /><ReasonText item={item} /><OptionsNote item={item} /></div></td>
          {actions && <td data-label="Ação">{item.id ? <RowAction actions={actions} target={targetFromItem(item, { scope })} /> : <small>sem identificador</small>}</td>}
        </tr>
      ))}</tbody>
    </table></div>
  );
}
