import { useMemo, useState } from 'react';
import { C } from '../../constants.js';
import { Card } from './Card.jsx';
import { Pill } from './Pill.jsx';
import { AlertIgnoreForm } from './AlertIgnoreForm.jsx';
import { brandById } from '../../utils/brands.js';
import { findShadowingRule } from '../../utils/alert-ignores.js';

function formatRuleDate(iso) {
  if (!iso) return '-';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '-';
  return date.toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit', year: 'numeric' });
}

function scopeLabel(rule) {
  if (rule.scope === 'network') return 'Rede inteira';
  if (rule.scope === 'brand') return `Marca: ${brandById(rule.brandId)?.name || rule.brandId}`;
  return `Unidade: ${rule.storeLabel || rule.storeKey} (${brandById(rule.brandId)?.name || rule.brandId})`;
}

export function AlertIgnoreManager({ rules, loading, error, catalogOptions, onCreate, onRestore }) {
  const [manageFilter, setManageFilter] = useState({ scope: 'all', brandId: 'all', type: 'all' });

  const availableBrands = catalogOptions.brands;

  const visibleRules = useMemo(() => rules
    .filter((rule) => manageFilter.scope === 'all' || rule.scope === manageFilter.scope)
    .filter((rule) => manageFilter.brandId === 'all' || rule.brandId === manageFilter.brandId)
    .filter((rule) => manageFilter.type === 'all' || rule.type === manageFilter.type)
    .sort((a, b) => String(b.createdAt || '').localeCompare(String(a.createdAt || ''))), [rules, manageFilter]);

  async function handleRestore(ruleId) {
    try {
      await onRestore(ruleId);
    } catch { /* retry via button */ }
  }

  return (
    <Card>
      <div className="ui-card-header">
        <div>
          <h2 className="ui-card-title">Exclusões de monitoramento</h2>
          <p className="ui-card-subtitle">
            Categorias e itens ignorados saem da exibição e da contagem em Itens, Categorias e Central de Alertas. Disponibilidade, histórico, preços e catálogo continuam intocados.
          </p>
        </div>
      </div>

      {error && (
        <div className="ui-alert ui-alert-danger" style={{ marginBottom: 12 }}>
          Não foi possível carregar as exclusões cadastradas ({error}). As páginas podem estar mostrando itens que deveriam estar ocultos até isso ser resolvido.
        </div>
      )}

      <div style={{ marginBottom: 16 }}>
        <AlertIgnoreForm catalogOptions={catalogOptions} onCreate={onCreate} />
      </div>

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
        <select className="ui-select" value={manageFilter.type} onChange={(event) => setManageFilter((c) => ({ ...c, type: event.target.value }))} aria-label="Filtrar por tipo">
          <option value="all">Todos os tipos</option>
          <option value="category">Categorias</option>
          <option value="item">Itens</option>
        </select>
        <select className="ui-select" value={manageFilter.scope} onChange={(event) => setManageFilter((c) => ({ ...c, scope: event.target.value }))} aria-label="Filtrar por escopo">
          <option value="all">Todos os escopos</option>
          <option value="network">Rede</option>
          <option value="brand">Marca</option>
          <option value="store">Unidade</option>
        </select>
        <select className="ui-select" value={manageFilter.brandId} onChange={(event) => setManageFilter((c) => ({ ...c, brandId: event.target.value }))} aria-label="Filtrar por marca">
          <option value="all">Todas as marcas</option>
          {availableBrands.map((brand) => <option key={brand.id} value={brand.id}>{brand.name}</option>)}
        </select>
      </div>

      {loading && <div style={{ fontSize: 12.5, color: C.muted }}>Carregando exclusões...</div>}
      {!loading && !visibleRules.length && (
        <div className="empty-state" style={{ padding: '24px 12px' }}>Nenhuma exclusão cadastrada com esse filtro.</div>
      )}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
        {visibleRules.map((rule) => {
          const shadow = findShadowingRule(rule, rules);
          return (
            <div
              key={rule.id}
              style={{
                display: 'flex', gap: 10, alignItems: 'center', padding: '10px 12px', borderRadius: 10,
                border: `1px solid ${C.border}`, background: 'var(--bg-subtle)', opacity: rule.status === 'restored' ? 0.55 : 1,
              }}
            >
              <Pill color={rule.type === 'category' ? C.purple : C.blue} bg={rule.type === 'category' ? C.purpleL : C.blueL}>
                {rule.type === 'category' ? 'Categoria' : 'Item'}
              </Pill>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 13, fontWeight: 600, color: C.text }}>{rule.target}</div>
                <div style={{ fontSize: 11.5, color: C.muted, marginTop: 2 }}>
                  {scopeLabel(rule)} · criada em {formatRuleDate(rule.createdAt)}
                  {rule.status === 'restored' && ` · restaurada em ${formatRuleDate(rule.restoredAt)}`}
                </div>
                {shadow && rule.status === 'active' && (
                  <div style={{ fontSize: 11, color: C.amber, marginTop: 3 }}>
                    Já oculto por uma regra de {shadow.scope === 'network' ? 'rede' : `marca (${brandById(shadow.brandId)?.name})`} ativa — restaurar esta não reativa o alerta sozinha.
                  </div>
                )}
              </div>
              {rule.status === 'active' ? (
                <button type="button" className="ui-btn ui-btn-secondary ui-btn-sm" onClick={() => handleRestore(rule.id)}>Restaurar</button>
              ) : (
                <Pill color={C.green} bg={C.greenL}>Restaurada</Pill>
              )}
            </div>
          );
        })}
      </div>
    </Card>
  );
}
