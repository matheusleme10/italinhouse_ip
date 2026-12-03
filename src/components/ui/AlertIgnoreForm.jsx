import { useMemo, useState } from 'react';
import { C } from '../../constants.js';
import { brandById } from '../../utils/brands.js';

const emptyForm = { type: 'category', scope: 'network', brandId: '', storeKey: '', storeLabel: '', target: '' };

export function AlertIgnoreForm({
  catalogOptions, onCreate, fixedType, fixedTarget, onDone, compact = false,
}) {
  const [form, setForm] = useState({
    ...emptyForm,
    type: fixedType || emptyForm.type,
    target: fixedTarget || '',
  });
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const availableBrands = catalogOptions.brands;

  const formStoreOptions = useMemo(() => {
    if (!form.brandId) return [];
    const map = catalogOptions.storesByBrand.get(form.brandId);
    return map
      ? [...map.entries()].map(([key, label]) => ({ key, label })).sort((a, b) => a.label.localeCompare(b.label, 'pt-BR'))
      : [];
  }, [catalogOptions.storesByBrand, form.brandId]);

  const targetOptions = useMemo(() => {
    if (fixedTarget) return [fixedTarget];
    return form.type === 'category' ? catalogOptions.categories : catalogOptions.items;
  }, [catalogOptions, form.type, fixedTarget]);

  function updateForm(patch) {
    setForm((current) => {
      const next = { ...current, ...patch };
      if (patch.scope !== undefined && patch.scope !== current.scope) {
        next.brandId = ''; next.storeKey = ''; next.storeLabel = '';
        if (!fixedTarget) next.target = '';
      }
      if (patch.brandId !== undefined && patch.brandId !== current.brandId) {
        next.storeKey = ''; next.storeLabel = '';
        if (!fixedTarget) next.target = '';
      }
      if (patch.type !== undefined && patch.type !== current.type && !fixedTarget) {
        next.target = '';
      }
      return next;
    });
    setError('');
    setConfirming(false);
  }

  async function handleSubmit() {
    if (!form.target) { setError('Selecione a categoria ou o item.'); return; }
    if (form.scope !== 'network' && !form.brandId) { setError('Selecione a marca.'); return; }
    if (form.scope === 'store' && !form.storeKey) { setError('Selecione a unidade.'); return; }
    if (!confirming) { setConfirming(true); return; }
    setSubmitting(true);
    setError('');
    try {
      const rule = await onCreate({
        type: form.type,
        target: form.target,
        scope: form.scope,
        brandId: form.scope === 'network' ? null : form.brandId,
        storeKey: form.scope === 'store' ? form.storeKey : null,
        storeLabel: form.scope === 'store' ? form.storeLabel : null,
      });
      setForm({ ...emptyForm, type: fixedType || emptyForm.type, target: fixedTarget || '' });
      setConfirming(false);
      onDone?.(rule);
    } catch (err) {
      setError(err.message);
      setConfirming(false);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="alerts-ignore-box" style={compact ? { padding: 10 } : undefined}>
      {!compact && <div style={{ fontWeight: 700, fontSize: 13, color: C.text }}>Nova exclusão</div>}
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        {!fixedType && (
          <label className="alerts-ignore-field">
            Tipo
            <select className="ui-select" value={form.type} onChange={(event) => updateForm({ type: event.target.value })}>
              <option value="category">Categoria</option>
              <option value="item">Item</option>
            </select>
          </label>
        )}
        <label className="alerts-ignore-field">
          Escopo
          <select className="ui-select" value={form.scope} onChange={(event) => updateForm({ scope: event.target.value })}>
            <option value="network">Rede inteira</option>
            <option value="brand">Marca</option>
            <option value="store">Unidade</option>
          </select>
        </label>
        {form.scope !== 'network' && (
          <label className="alerts-ignore-field">
            Marca
            <select className="ui-select" value={form.brandId} onChange={(event) => updateForm({ brandId: event.target.value })}>
              <option value="">Selecione...</option>
              {availableBrands.map((brand) => <option key={brand.id} value={brand.id}>{brand.name}</option>)}
            </select>
          </label>
        )}
        {form.scope === 'store' && (
          <label className="alerts-ignore-field">
            Unidade
            <select
              className="ui-select"
              value={form.storeKey}
              disabled={!form.brandId}
              onChange={(event) => {
                const option = formStoreOptions.find((s) => s.key === event.target.value);
                updateForm({ storeKey: event.target.value, storeLabel: option?.label || '' });
              }}
            >
              <option value="">Selecione...</option>
              {formStoreOptions.map((store) => <option key={store.key} value={store.key}>{store.label}</option>)}
            </select>
          </label>
        )}
        {!fixedTarget && (
          <label className="alerts-ignore-field" style={{ flex: '1 1 220px' }}>
            {form.type === 'category' ? 'Categoria' : 'Item'}
            <select className="ui-select" value={form.target} onChange={(event) => updateForm({ target: event.target.value })}>
              <option value="">Selecione...</option>
              {targetOptions.map((option) => <option key={option} value={option}>{option}</option>)}
            </select>
          </label>
        )}
      </div>

      {error && <div style={{ fontSize: 12, color: C.red, fontWeight: 600 }}>{error}</div>}

      {!confirming ? (
        <div>
          <button type="button" className="ui-btn ui-btn-primary ui-btn-sm" onClick={handleSubmit} disabled={submitting}>
            {fixedTarget ? 'Ignorar' : 'Criar exclusão'}
          </button>
        </div>
      ) : (
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ fontSize: 12.5, color: C.text }}>
            Confirma ignorar {form.type === 'category' ? 'a categoria' : 'o item'} <strong>{form.target}</strong> em{' '}
            {form.scope === 'network' && 'toda a rede'}
            {form.scope === 'brand' && `toda a marca ${brandById(form.brandId)?.name}`}
            {form.scope === 'store' && `${form.storeLabel} (${brandById(form.brandId)?.name})`}?
          </span>
          <button type="button" className="ui-btn ui-btn-primary ui-btn-sm" onClick={handleSubmit} disabled={submitting}>Confirmar</button>
          <button type="button" className="ui-btn ui-btn-secondary ui-btn-sm" onClick={() => setConfirming(false)}>Cancelar</button>
        </div>
      )}
    </div>
  );
}
