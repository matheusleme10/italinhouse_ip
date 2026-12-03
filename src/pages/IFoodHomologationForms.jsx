import { useEffect, useRef, useState } from 'react';
import { formatPrice } from '../utils/ifood-official.js';
import {
  CONTEXTS, GROUP_TYPES, LIMITS, LOCALES, PLACEHOLDER_UUID, SCENARIOS, WEEK_DAYS, batchState, batchTextFromItems, buildBatchBody, buildCategoryBody,
  buildInterruptionBody, buildItemBody, buildLanguagesBody, buildOpeningHoursBody, buildPriceBody, buildStatusBody, describeHandled,
  catalogContexts, emptyContexts, emptyGroup, emptyItemForm, emptyLanguages, exampleItemWithGroups, exampleLanguages, exampleSimpleItem, homologationApi,
  localInputValue, openingHoursToText, summarizeFlat, verificationRows, verificationText, verifyHint,
} from '../utils/ifood-homologation.js';

// Formulários da homologação do Catalog/Merchant. Todos só montam o corpo e chamam `ctx.ask(...)`: quem executa é o painel,
// depois da confirmação explícita do administrador (diálogo) — e o servidor ainda aplica todas as travas.

export function Field({ label, hint, wide, children }) {
  return <label className={`ifo-field${wide ? ' ifo-wide' : ''}`}><span>{label}</span>{children}{hint ? <small className="ifo-muted">{hint}</small> : null}</label>;
}

export function Counter({ value, max }) {
  const length = String(value || '').length;
  return <small className={length > max ? 'ifo-over' : 'ifo-muted'}>{length}/{max} caracteres{length > max ? ' — acima do limite do iFood (o portal vai recusar)' : ''}</small>;
}

// Aceita · confirmada · tempo de propagação · limite · contextos — cada um na sua linha (nunca misturados numa frase só).
export function VerificationBlock({ verification }) {
  const rows = verificationRows(verification);
  if (!rows.length) return null;
  const log = verification.attemptsLog || [];
  return (
    <div className="ifo-verify">
      <dl className="ifo-dl">
        {rows.map((row) => <div key={row.label} className={`ifo-vrow ifo-vrow-${row.tone}`}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}
      </dl>
      {log.length > 0 && (
        <details>
          <summary>Leituras de verificação ({log.length}) — resposta de cada tentativa</summary>
          <pre className="ifo-pre">{JSON.stringify(log, null, 2)}</pre>
        </details>
      )}
    </div>
  );
}

export function ResultCard({ entry, children }) {
  if (!entry) return null;
  const handled = entry.ok && entry.kind.startsWith('tratado:');
  const tone = handled ? 'warn' : entry.ok ? 'ok' : 'bad';
  const title = handled ? 'Erro provocado e tratado pelo portal' : entry.ok ? 'Executado no iFood' : 'Não executado / recusado';
  return (
    <div className={`ifo-result ifo-result-${tone}`} role="status">
      <header>
        <strong>{title}</strong><small>{entry.at}</small>
        {entry.upstreamStatus ? <code>iFood HTTP {entry.upstreamStatus}{entry.upstreamCode ? ` · ${entry.upstreamCode}` : ''}</code> : null}
        {entry.durationMs != null ? <small>{entry.durationMs} ms</small> : null}
      </header>
      <p>{entry.verification ? 'Requisição executada no iFood — veja abaixo a conferência por leitura posterior.' : entry.message}</p>
      <VerificationBlock verification={entry.verification} />
      {entry.fields && <ul className="ifo-fields">{Object.entries(entry.fields).map(([field, text]) => <li key={field}><code>{field}</code> {text}</li>)}</ul>}
      {children}
      <details><summary>Ver o que foi enviado e a resposta</summary><pre className="ifo-pre">{JSON.stringify({ enviado: entry.request, resposta: entry.response }, null, 2)}</pre></details>
    </div>
  );
}

function IdPicker({ label, listId, items, value, onChange, hint }) {
  return (
    <Field label={label} hint={hint} wide>
      <input className="ifo-input" list={listId} value={value} onChange={(event) => onChange(event.target.value.trim())} placeholder="Escolha da lista ou cole o ID (UUID)" autoComplete="off" />
      <datalist id={listId}>{items.map((entry) => <option key={entry.id} value={entry.id}>{entry.label}</option>)}</datalist>
    </Field>
  );
}

const itemChoices = (items) => items.filter((i) => i.id).map((i) => ({ id: i.id, label: `${i.name || 'Item'} — ${i.id.slice(0, 8)}` }));
const optionChoices = (items, itemId) => {
  const item = items.find((i) => i.id === itemId);
  const pool = item ? [item] : items;
  return pool.flatMap((i) => (i.optionGroups || []).flatMap((g) => (g.options || []).filter((o) => o.id).map((o) => ({ id: o.id, label: `${i.name || 'Item'} › ${g.name || 'Grupo'} › ${o.name || 'Opção'} — ${String(o.id).slice(0, 8)}` }))));
};

export function ContextGrid({ value, onChange, fields, available = null }) {
  const set = (id, field, next) => onChange({ ...value, [id]: { ...value[id], [field]: next } });
  return (
    <fieldset className="ifo-contexts">
      <legend>Por contexto de venda (opcional)</legend>
      {CONTEXTS.map(([id, label]) => (
        <div key={id} className="ifo-row">
          <strong>{label}</strong>
          {available && !available.includes(id) && <small className="ifo-over" title={`Contextos do catálogo: ${available.join(', ')}`}>fora do catálogo — não é conferido</small>}
          {fields.includes('price') && <input className="ifo-input" inputMode="decimal" placeholder="Preço (ex.: 27,90)" aria-label={`Preço ${id}`} value={value[id]?.price || ''} onChange={(e) => set(id, 'price', e.target.value)} />}
          {fields.includes('status') && (
            <select className="ifo-select" aria-label={`Status ${id}`} value={value[id]?.status || ''} onChange={(e) => set(id, 'status', e.target.value)}>
              <option value="">— manter —</option><option value="AVAILABLE">Disponível</option><option value="UNAVAILABLE">Pausado</option>
            </select>
          )}
        </div>
      ))}
    </fieldset>
  );
}

function Submit({ ctx, children, tone = 'primary', ...rest }) {
  const disabled = !ctx.canWrite || ctx.busy || rest.disabled;
  return <button type="submit" className={tone === 'primary' ? 'ifo-primary' : 'ifo-secondary'} {...rest} disabled={disabled}>{children}</button>;
}

function CategorySelect({ categories, value, onChange }) {
  return (
    <Field label="Categoria">
      <select className="ifo-select" value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">Selecione…</option>
        {categories.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.items ?? 0} item(ns))</option>)}
      </select>
    </Field>
  );
}

function useFirstCategory(categories, value, apply) {
  useEffect(() => { if (!value && categories.length) apply(categories[0].id); }, [categories, value, apply]);
}

// ------------------------------------------------------------------ categorias
export function CategoriesTab({ ctx }) {
  const { merchantId, catalogs, catalogId, categories, results } = ctx;
  const [catalog, setCatalog] = useState('');
  const [create, setCreate] = useState({ name: '', index: '', status: 'AVAILABLE' });
  const [update, setUpdate] = useState({ id: '', name: '', index: '', status: '' });
  useEffect(() => { if (!catalog) setCatalog(catalogId || catalogs?.[0]?.catalogId || ''); }, [catalog, catalogId, catalogs]);

  const submitCreate = (event) => {
    event.preventDefault();
    const body = buildCategoryBody(create);
    ctx.ask({ formId: 'cat-create', kind: 'category.create', title: 'Criar categoria', method: 'POST', endpoint: '/catalogs/{catalogId}/categories', preview: body,
      run: () => homologationApi.createCategory(merchantId, catalog, body) });
  };
  const submitUpdate = (event) => {
    event.preventDefault();
    const body = buildCategoryBody(update, { partial: true });
    ctx.ask({ formId: 'cat-update', title: 'Atualizar categoria', method: 'PATCH', endpoint: '/catalogs/{catalogId}/categories/{categoryId}', preview: body,
      run: () => homologationApi.updateCategory(merchantId, catalog, update.id, body) });
  };
  return (
    <div className="ifo-two">
      <form className="ifo-form" onSubmit={submitCreate}>
        <h3>Criar categoria</h3>
        <Field label="Catálogo">
          <select className="ifo-select" value={catalog} onChange={(e) => setCatalog(e.target.value)}>
            {(catalogs || []).map((c) => <option key={c.catalogId} value={c.catalogId}>{c.catalogId} ({[].concat(c.context || c.catalogContext || []).join(', ') || '—'})</option>)}
          </select>
        </Field>
        <Field label="Nome da categoria"><input className="ifo-input" value={create.name} onChange={(e) => setCreate({ ...create, name: e.target.value })} /><Counter value={create.name} max={LIMITS.title} /></Field>
        <div className="ifo-grid">
          <Field label="Posição (opcional)"><input className="ifo-input" inputMode="numeric" value={create.index} onChange={(e) => setCreate({ ...create, index: e.target.value })} /></Field>
          <Field label="Status"><select className="ifo-select" value={create.status} onChange={(e) => setCreate({ ...create, status: e.target.value })}><option value="AVAILABLE">Disponível</option><option value="UNAVAILABLE">Pausada</option></select></Field>
        </div>
        <Submit ctx={ctx} disabled={!catalog}>Criar categoria…</Submit>
        <ResultCard entry={results['cat-create']} />
      </form>
      <form className="ifo-form" onSubmit={submitUpdate}>
        <h3>Atualizar categoria</h3>
        <IdPicker label="Categoria" listId="ifo-cat-list" items={categories.map((c) => ({ id: c.id, label: `${c.name} — ${String(c.id).slice(0, 8)}` }))} value={update.id} onChange={(id) => setUpdate({ ...update, id })} />
        <Field label="Novo nome (deixe em branco para manter)"><input className="ifo-input" value={update.name} onChange={(e) => setUpdate({ ...update, name: e.target.value })} /><Counter value={update.name} max={LIMITS.title} /></Field>
        <div className="ifo-grid">
          <Field label="Nova posição"><input className="ifo-input" inputMode="numeric" value={update.index} onChange={(e) => setUpdate({ ...update, index: e.target.value })} /></Field>
          <Field label="Status"><select className="ifo-select" value={update.status} onChange={(e) => setUpdate({ ...update, status: e.target.value })}><option value="">— manter —</option><option value="AVAILABLE">Disponível</option><option value="UNAVAILABLE">Pausada</option></select></Field>
        </div>
        <Submit ctx={ctx} disabled={!catalog || !update.id}>Atualizar categoria…</Submit>
        <ResultCard entry={results['cat-update']} />
      </form>
      <section className="ifo-wide">
        <h3>Categorias conhecidas ({categories.length})</h3>
        {categories.length ? (
          <div className="access-table-wrap"><table className="access-table">
            <thead><tr><th>Nome</th><th>ID</th><th>Status</th><th>Itens</th><th /></tr></thead>
            <tbody>{categories.map((c) => (
              <tr key={c.id}><td><strong>{c.name}</strong></td><td><code>{c.id}</code></td><td>{c.status || '—'}</td><td>{c.items ?? 0}</td>
                <td><button type="button" className="ifo-link" onClick={() => setUpdate({ ...update, id: c.id })}>Atualizar esta</button></td></tr>
            ))}</tbody>
          </table></div>
        ) : <p className="ifo-muted">Nenhuma categoria carregada. Carregue o catálogo na aba principal ou crie uma categoria.</p>}
      </section>
    </div>
  );
}

// ------------------------------------------------------------------ itens
function GroupsEditor({ groups, onChange }) {
  const setGroup = (index, patch) => onChange(groups.map((g, i) => (i === index ? { ...g, ...patch } : g)));
  const setOption = (gi, oi, patch) => setGroup(gi, { options: groups[gi].options.map((o, i) => (i === oi ? { ...o, ...patch } : o)) });
  return (
    <div className="ifo-groups">
      {groups.map((group, gi) => (
        <fieldset key={gi} className="ifo-group">
          <legend>Grupo de adicionais {gi + 1}</legend>
          <div className="ifo-grid">
            <Field label="Nome do grupo"><input className="ifo-input" value={group.name} onChange={(e) => setGroup(gi, { name: e.target.value })} /></Field>
            <Field label="Tipo"><select className="ifo-select" value={group.type} onChange={(e) => setGroup(gi, { type: e.target.value })}>{GROUP_TYPES.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></Field>
            <Field label="Mínimo a escolher"><input className="ifo-input" inputMode="numeric" value={group.min} onChange={(e) => setGroup(gi, { min: e.target.value })} /></Field>
            <Field label="Máximo a escolher"><input className="ifo-input" inputMode="numeric" value={group.max} onChange={(e) => setGroup(gi, { max: e.target.value })} /></Field>
          </div>
          {group.options.map((option, oi) => (
            <div key={oi} className="ifo-row">
              <input className="ifo-input" placeholder="Nome do adicional" aria-label={`Adicional ${oi + 1} do grupo ${gi + 1}`} value={option.name} onChange={(e) => setOption(gi, oi, { name: e.target.value })} />
              <input className="ifo-input ifo-short" inputMode="decimal" placeholder="Preço" aria-label={`Preço do adicional ${oi + 1} do grupo ${gi + 1}`} value={option.price} onChange={(e) => setOption(gi, oi, { price: e.target.value })} />
              <button type="button" className="ifo-link" onClick={() => setGroup(gi, { options: group.options.filter((_, i) => i !== oi) })}>Remover</button>
            </div>
          ))}
          <div className="ifo-row">
            <button type="button" className="ifo-link" onClick={() => setGroup(gi, { options: [...group.options, { name: '', price: '0' }] })}>+ Adicionar opção</button>
            <button type="button" className="ifo-link" onClick={() => onChange(groups.filter((_, i) => i !== gi))}>Remover grupo</button>
          </div>
        </fieldset>
      ))}
      <button type="button" className="ifo-link" onClick={() => onChange([...groups, emptyGroup()])}>+ Adicionar grupo de adicionais</button>
    </div>
  );
}

export function ItemLookup({ ctx, presetId }) {
  const [id, setId] = useState('');
  const [state, setState] = useState(null);
  useEffect(() => { if (presetId) setId(presetId); }, [presetId]);
  const lookup = async () => {
    setState({ loading: true });
    const result = await homologationApi.item(ctx.merchantId, id);
    ctx.record('Consulta do item no iFood (GET items/{id}/flat)', result, { itemId: id });
    setState({ result, summary: result.ok ? summarizeFlat(result.data) : null });
  };
  const summary = state?.summary;
  return (
    <section className="ifo-form ifo-wide">
      <h3>Consultar item no iFood</h3>
      <div className="ifo-row">
        <input className="ifo-input ifo-grow" list="ifo-lookup-list" value={id} onChange={(e) => setId(e.target.value.trim())} placeholder="ID do item (UUID)" aria-label="ID do item" />
        <datalist id="ifo-lookup-list">{itemChoices(ctx.items).map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}</datalist>
        <button type="button" className="ifo-secondary" onClick={lookup} disabled={!id || state?.loading}>{state?.loading ? 'Consultando…' : 'Consultar'}</button>
      </div>
      {state?.result && !state.result.ok && <div className="identity-error" role="alert">{ctx.describe(state.result)}</div>}
      {summary && (
        <div className="ifo-summary">
          <p><strong>{summary.name}</strong> · {formatPrice(summary.price)} · {summary.status} · código {summary.externalCode || '—'}</p>
          {summary.description && <p className="ifo-muted">{summary.description}</p>}
          {summary.contexts.length > 0 && <p className="ifo-muted">Contextos: {summary.contexts.map((c) => `${c.context} ${formatPrice(c.price)} ${c.status || ''}`).join(' · ')}</p>}
          {summary.groups.map((g) => (
            <div key={g.id}><b>{g.name}</b> <small>(mín. {g.min ?? '—'}, máx. {g.max ?? '—'})</small>
              <ul>{g.options.map((o) => <li key={o.id}>{o.name || o.id} · {formatPrice(o.price)} · {o.status || '—'}</li>)}</ul></div>
          ))}
        </div>
      )}
      {state?.result?.ok && <details><summary>Resposta completa do iFood</summary><pre className="ifo-pre">{JSON.stringify(state.result.data, null, 2)}</pre></details>}
    </section>
  );
}

export function ItemsTab({ ctx }) {
  const { merchantId, categories, results } = ctx;
  const [form, setForm] = useState(() => emptyItemForm());
  const set = (patch) => setForm((current) => ({ ...current, ...patch }));
  useFirstCategory(categories, form.categoryId, (id) => setForm((current) => ({ ...current, categoryId: id })));
  const created = results.item?.ok ? results.item.response?.ids?.itemId : '';

  const submit = (event) => {
    event.preventDefault();
    const built = buildItemBody(form);
    const hint = built.contexts ? verifyHint({ catalogId: ctx.catalogId }) : null;
    const body = hint ? { ...built, verify: hint } : built;
    ctx.ask({ formId: 'item', kind: 'item.upsert', title: form.groups.length ? `Criar item com ${form.groups.length} grupo(s) de adicionais` : 'Criar item simples',
      method: 'PUT', endpoint: '/items', preview: body, run: () => homologationApi.upsertItem(merchantId, body) });
  };
  return (
    <div className="ifo-two">
      <form className="ifo-form ifo-wide" onSubmit={submit}>
        <h3>Criar item (produto simples ou com adicionais)</h3>
        <div className="ifo-row">
          <button type="button" className="ifo-secondary" onClick={() => setForm(exampleSimpleItem(form.categoryId))}>Exemplo: produto simples</button>
          <button type="button" className="ifo-secondary" onClick={() => setForm(exampleItemWithGroups(form.categoryId))}>Exemplo: com 2 grupos de adicionais</button>
          <button type="button" className="ifo-link" onClick={() => setForm(emptyItemForm(form.categoryId))}>Limpar</button>
        </div>
        <div className="ifo-grid">
          <CategorySelect categories={categories} value={form.categoryId} onChange={(categoryId) => set({ categoryId })} />
          <Field label="Nome do item"><input className="ifo-input" value={form.name} onChange={(e) => set({ name: e.target.value })} /><Counter value={form.name} max={LIMITS.title} /></Field>
          <Field label="Preço (R$)"><input className="ifo-input" inputMode="decimal" placeholder="25,90" value={form.price} onChange={(e) => set({ price: e.target.value })} /></Field>
          <Field label="Status inicial"><select className="ifo-select" value={form.status} onChange={(e) => set({ status: e.target.value })}><option value="AVAILABLE">Disponível</option><option value="UNAVAILABLE">Pausado</option></select></Field>
          <Field label="Código externo (opcional)" hint="Deixe em branco para gerar um código único."><input className="ifo-input" value={form.externalCode} onChange={(e) => set({ externalCode: e.target.value })} /></Field>
        </div>
        <Field label="Descrição" wide><textarea className="ifo-input" rows={2} value={form.description} onChange={(e) => set({ description: e.target.value })} /><Counter value={form.description} max={LIMITS.description} /></Field>
        <ContextGrid value={form.contexts} onChange={(contexts) => set({ contexts })} fields={['price', 'status']} available={catalogContexts(ctx.catalogs, ctx.catalogId)} />
        <GroupsEditor groups={form.groups} onChange={(groups) => set({ groups })} />
        {form.groups.length === 1 && <p className="ifo-muted">O cenário de homologação pede pelo menos dois grupos de adicionais, cada um com seus preços e limites de seleção.</p>}
        <Submit ctx={ctx}>Enviar item ao iFood…</Submit>
        <ResultCard entry={results.item}>
          {results.item?.ok && results.item.response?.ids && <p className="ifo-muted">ID do item: <code>{results.item.response.ids.itemId}</code> · produto: <code>{results.item.response.ids.productId}</code></p>}
        </ResultCard>
      </form>
      <ItemLookup ctx={ctx} presetId={created} />
    </div>
  );
}

// ------------------------------------------------------------------ preço e status (item e adicional)
function PriceStatusBlock({ ctx, subject, idLabel, listId, choices, idValue, onId, priceApi, statusApi, formPrefix, verifyItemId = '' }) {
  const [price, setPrice] = useState('');
  const [priceCtx, setPriceCtx] = useState(emptyContexts());
  const [statusCtx, setStatusCtx] = useState(emptyContexts());
  const available = catalogContexts(ctx.catalogs, ctx.catalogId);
  const verify = { catalogId: ctx.catalogId, itemId: formPrefix === 'option' ? verifyItemId : '' };   // só para o portal conferir depois
  const sendPrice = (event) => {
    event.preventDefault();
    const body = buildPriceBody({ price, contexts: priceCtx, verify });
    ctx.ask({ formId: `${formPrefix}-price`, title: `Alterar preço do ${subject}`, method: 'PATCH', endpoint: `/${formPrefix === 'item' ? 'items' : 'options'}/{id}/price`, preview: body,
      run: () => priceApi(ctx.merchantId, idValue, body) });
  };
  const sendStatus = (status) => {
    const body = buildStatusBody({ status, contexts: statusCtx, verify });
    const verb = status === 'UNAVAILABLE' ? 'Pausar' : status === 'AVAILABLE' ? 'Reativar' : 'Alterar contextos do';
    ctx.ask({ formId: `${formPrefix}-status`, title: `${verb} ${subject}`, method: 'PATCH', endpoint: `/${formPrefix === 'item' ? 'items' : 'options'}/{id}/status`, preview: body,
      run: () => statusApi(ctx.merchantId, idValue, body) });
  };
  return (
    <div className="ifo-two">
      <IdPicker label={idLabel} listId={listId} items={choices} value={idValue} onChange={onId}
        hint={formPrefix === 'option' && !verifyItemId ? 'Escolha o item acima (ou um adicional da lista) para o portal conferir a alteração depois.' : undefined} />
      <form className="ifo-form" onSubmit={sendPrice}>
        <h3>Alterar preço</h3>
        <Field label="Preço geral (R$)"><input className="ifo-input" inputMode="decimal" placeholder="31,50" value={price} onChange={(e) => setPrice(e.target.value)} /></Field>
        <ContextGrid value={priceCtx} onChange={setPriceCtx} fields={['price']} available={available} />
        <Submit ctx={ctx} disabled={!idValue}>Alterar preço…</Submit>
        <ResultCard entry={ctx.results[`${formPrefix}-price`]} />
      </form>
      <div className="ifo-form">
        <h3>Pausar / reativar</h3>
        <ContextGrid value={statusCtx} onChange={setStatusCtx} fields={['status']} available={available} />
        <div className="ifo-row">
          <button type="button" className="ifo-primary" disabled={!ctx.canWrite || ctx.busy || !idValue} onClick={() => sendStatus('UNAVAILABLE')}>Pausar (geral)…</button>
          <button type="button" className="ifo-primary" disabled={!ctx.canWrite || ctx.busy || !idValue} onClick={() => sendStatus('AVAILABLE')}>Reativar (geral)…</button>
          <button type="button" className="ifo-secondary" disabled={!ctx.canWrite || ctx.busy || !idValue} onClick={() => sendStatus('')}>Aplicar só os contextos…</button>
        </div>
        <ResultCard entry={ctx.results[`${formPrefix}-status`]} />
      </div>
    </div>
  );
}

const ownerOf = (items, optionId) => items.find((i) => (i.optionGroups || []).some((g) => (g.options || []).some((o) => o.id === optionId)))?.id || '';

export function PriceStatusTab({ ctx }) {
  const [itemId, setItemId] = useState('');
  const [optionId, setOptionId] = useState('');
  return (
    <div className="ifo-stack">
      <h3>Item</h3>
      <PriceStatusBlock ctx={ctx} subject="item" idLabel="Item" listId="ifo-item-list" choices={itemChoices(ctx.items)} idValue={itemId} onId={setItemId}
        priceApi={homologationApi.itemPrice} statusApi={homologationApi.itemStatus} formPrefix="item" />
      <h3>Adicional (opção de um grupo)</h3>
      <PriceStatusBlock ctx={ctx} subject="adicional" idLabel="Adicional" listId="ifo-option-list" choices={optionChoices(ctx.items, itemId)} idValue={optionId} onId={setOptionId}
        priceApi={homologationApi.optionPrice} statusApi={homologationApi.optionStatus} formPrefix="option" verifyItemId={ownerOf(ctx.items, optionId) || itemId} />
      <ItemLookup ctx={ctx} presetId={itemId} />
    </div>
  );
}

// ------------------------------------------------------------------ idiomas
export function LanguagesTab({ ctx }) {
  const { merchantId, categories, results } = ctx;
  const [categoryId, setCategoryId] = useState('');
  const [externalCode, setExternalCode] = useState('');
  const [rows, setRows] = useState(() => emptyLanguages());
  useFirstCategory(categories, categoryId, setCategoryId);
  const setRow = (index, patch) => setRows((current) => current.map((r, i) => (i === index ? { ...r, ...patch } : r)));
  const submit = (event) => {
    event.preventDefault();
    const body = buildLanguagesBody({ categoryId, externalCode, rows });
    ctx.ask({ formId: 'languages', kind: 'item.languages', title: 'Criar itens por idioma (pt-BR, es-CO, en-US)', method: 'PUT', endpoint: '/items (um por idioma)', preview: body,
      run: () => homologationApi.upsertLanguages(merchantId, body) });
  };
  const outcome = results.languages;
  return (
    <form className="ifo-form" onSubmit={submit}>
      <h3>Idiomas, acentuação e preço por idioma</h3>
      <p className="ifo-muted">O Catalog não tem um campo de idioma: cada idioma é um item com nome, descrição e preço próprios (e código externo com o sufixo do idioma). Os textos seguem em UTF-8, com acentos compostos (NFC).</p>
      <div className="ifo-row">
        <button type="button" className="ifo-secondary" onClick={() => setRows(exampleLanguages())}>Preencher exemplo (3 idiomas)</button>
        <button type="button" className="ifo-link" onClick={() => setRows(emptyLanguages())}>Limpar</button>
      </div>
      <div className="ifo-grid">
        <CategorySelect categories={categories} value={categoryId} onChange={setCategoryId} />
        <Field label="Código externo base (opcional)"><input className="ifo-input" value={externalCode} onChange={(e) => setExternalCode(e.target.value)} /></Field>
      </div>
      {rows.map((row, index) => (
        <fieldset key={row.locale} className="ifo-group">
          <legend>{LOCALES.find(([id]) => id === row.locale)?.[1]} ({row.locale})</legend>
          <div className="ifo-grid">
            <Field label="Nome"><input className="ifo-input" value={row.name} onChange={(e) => setRow(index, { name: e.target.value })} /></Field>
            <Field label="Preço (R$)"><input className="ifo-input" inputMode="decimal" value={row.price} onChange={(e) => setRow(index, { price: e.target.value })} /></Field>
          </div>
          <Field label="Descrição" wide><input className="ifo-input" value={row.description} onChange={(e) => setRow(index, { description: e.target.value })} /></Field>
        </fieldset>
      ))}
      <Submit ctx={ctx}>Enviar os idiomas ao iFood…</Submit>
      <ResultCard entry={outcome}>
        {outcome?.ok && outcome.response?.languages?.map((l) => <p key={l.locale} className="ifo-muted"><strong>{l.locale}</strong> · {l.sent?.products?.[0]?.name} · {formatPrice(l.sent?.item?.price?.value)} — {verificationText(l.verification)}</p>)}
      </ResultCard>
    </form>
  );
}

// ------------------------------------------------------------------ lotes
export function BatchTab({ ctx }) {
  const { merchantId, items, results } = ctx;
  const [kind, setKind] = useState('price');
  const [text, setText] = useState('');
  const [catalogContext, setCatalogContext] = useState('');
  const [includeOptions, setIncludeOptions] = useState(false);
  const [percent, setPercent] = useState('10');
  const [fillStatus, setFillStatus] = useState('UNAVAILABLE');
  const [poll, setPoll] = useState(null);
  const [manualId, setManualId] = useState('');
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const parsed = buildBatchBody({ text, kind, catalogContext, includeOptions });

  const track = async (batchId) => {
    const started = Date.now();
    let last = null;
    for (let attempt = 1; attempt <= 20 && alive.current; attempt += 1) {
      last = await homologationApi.batch(merchantId, batchId);
      const data = last.ok ? last.data : last.data?.detail || null;
      const state = last.ok ? batchState(data) : { done: false, ok: false, label: 'falha na consulta' };
      if (alive.current) setPoll({ batchId, attempt, elapsedMs: Date.now() - started, ok: last.ok && state.ok, data, done: state.done, label: state.label });
      if (state.done || !last.ok) break;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
    if (last) ctx.record(`Andamento do lote ${batchId}`, last, { batchId });
  };
  const submit = (event) => {
    event.preventDefault();
    const { body } = parsed;
    ctx.ask({ formId: 'batch', title: `Lote de ${kind === 'price' ? 'preços' : 'status'} (${parsed.count} registro(s))`, method: 'PATCH', endpoint: `/products/${kind}`,
      preview: { ...body, entries: body.entries.slice(0, 5), totalEntries: body.entries.length }, run: () => homologationApi.batchUpdate(merchantId, kind, body),
      after: (entry) => { if (entry.ok && entry.response?.batchId) track(entry.response.batchId); } });
  };
  return (
    <form className="ifo-form" onSubmit={submit}>
      <h3>Alteração em lote (até {LIMITS.batch} produtos)</h3>
      <p className="ifo-muted">Uma linha por produto: <code>identificador;valor</code> — o identificador é o productId (UUID) ou o código externo; use <code>;</code> porque o preço leva vírgula. O iFood processa o lote de forma assíncrona e devolve um <code>batchId</code>.</p>
      <div className="ifo-grid">
        <Field label="O que alterar"><select className="ifo-select" value={kind} onChange={(e) => setKind(e.target.value)}><option value="price">Preço</option><option value="status">Status (disponível/pausado)</option></select></Field>
        <Field label="Contexto de venda (opcional)"><select className="ifo-select" value={catalogContext} onChange={(e) => setCatalogContext(e.target.value)}><option value="">Todos / padrão</option>{CONTEXTS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></Field>
        <Field label={kind === 'price' ? 'Ajuste ao preencher (%)' : 'Status ao preencher'}>
          {kind === 'price' ? <input className="ifo-input" inputMode="decimal" value={percent} onChange={(e) => setPercent(e.target.value)} />
            : <select className="ifo-select" value={fillStatus} onChange={(e) => setFillStatus(e.target.value)}><option value="UNAVAILABLE">Pausar</option><option value="AVAILABLE">Reativar</option></select>}
        </Field>
      </div>
      <div className="ifo-row">
        <button type="button" className="ifo-secondary" onClick={() => setText(batchTextFromItems(items, kind, { percent: Number(String(percent).replace(',', '.')) || 0, status: fillStatus }))}>Preencher com os itens carregados ({Math.min(items.filter((i) => i.productId).length, LIMITS.batch)})</button>
        <label className="ifo-check"><input type="checkbox" checked={includeOptions} onChange={(e) => setIncludeOptions(e.target.checked)} /> Incluir também os adicionais (OPTION)</label>
      </div>
      <Field label="Linhas do lote" wide><textarea className="ifo-input ifo-mono" rows={8} value={text} onChange={(e) => setText(e.target.value)} placeholder={'SKU-001;25,90\n0b1f0c1e-…;31,50'} /></Field>
      <p className="ifo-muted">{parsed.count} registro(s) válido(s).</p>
      {parsed.errors.length > 0 && <ul className="ifo-fields">{parsed.errors.slice(0, 8).map((e, i) => <li key={i}>{e.line ? `Linha ${e.line}: ` : ''}{e.message}</li>)}</ul>}
      <Submit ctx={ctx} disabled={!parsed.count || parsed.errors.length > 0}>Enviar lote…</Submit>
      <ResultCard entry={results.batch} />
      <div className="ifo-row">
        <input className="ifo-input ifo-grow" value={manualId} onChange={(e) => setManualId(e.target.value.trim())} placeholder="batchId para consultar" aria-label="batchId" />
        <button type="button" className="ifo-secondary" disabled={!manualId} onClick={() => track(manualId)}>Acompanhar lote</button>
      </div>
      {poll && (
        <div className={`ifo-result ifo-result-${poll.ok ? (poll.done ? 'ok' : 'warn') : 'bad'}`} role="status">
          <header><strong>Lote {poll.batchId}</strong><small>{poll.label}</small><small>{Math.round(poll.elapsedMs / 100) / 10} s · consulta {poll.attempt}</small></header>
          <pre className="ifo-pre">{JSON.stringify(poll.data, null, 2)}</pre>
        </div>
      )}
    </form>
  );
}

// ------------------------------------------------------------------ erros
const VALIDATION_TESTS = [
  { id: 'title', label: 'Título com 101 caracteres', run: (m) => homologationApi.createCategory(m, PLACEHOLDER_UUID, { name: 'x'.repeat(101) }) },
  { id: 'description', label: 'Descrição com 501 caracteres', run: (m) => homologationApi.upsertItem(m, { categoryId: PLACEHOLDER_UUID, name: 'Teste', description: 'd'.repeat(501), price: '10' }) },
  { id: 'price-zero', label: 'Preço zero', run: (m) => homologationApi.upsertItem(m, { categoryId: PLACEHOLDER_UUID, name: 'Teste', price: '0' }) },
  { id: 'price-negative', label: 'Preço negativo', run: (m) => homologationApi.upsertItem(m, { categoryId: PLACEHOLDER_UUID, name: 'Teste', price: '-5' }) },
  { id: 'price-text', label: 'Preço não numérico', run: (m) => homologationApi.upsertItem(m, { categoryId: PLACEHOLDER_UUID, name: 'Teste', price: 'abc' }) },
  { id: 'status', label: 'Status inválido', run: (m) => homologationApi.itemStatus(m, PLACEHOLDER_UUID, { status: 'PAUSADO' }) },
  { id: 'min-max', label: 'Grupo com mínimo maior que o máximo', run: (m) => homologationApi.upsertItem(m, { categoryId: PLACEHOLDER_UUID, name: 'Teste', price: '10', optionGroups: [{ name: 'Grupo', min: '3', max: '1', options: [{ name: 'A', price: '1' }] }] }) },
  { id: 'bad-id', label: 'ID de item inválido', run: (m) => homologationApi.itemPrice(m, 'abc', { price: '10' }) },
];

export function ErrorsTab({ ctx }) {
  const { merchantId, categories, items, results } = ctx;
  const [categoryId, setCategoryId] = useState('');
  const [externalCode, setExternalCode] = useState('');
  useFirstCategory(categories, categoryId, setCategoryId);
  useEffect(() => { if (!externalCode && items.length && items[0].externalCode) setExternalCode(items[0].externalCode); }, [items, externalCode]);
  const run = (scenario) => {
    const body = {};
    if (scenario.needs.includes('categoryId')) body.categoryId = categoryId;
    if (scenario.needs.includes('externalCode')) body.externalCode = externalCode;
    ctx.ask({ formId: `scenario-${scenario.id}`, title: `Cenário de erro: ${scenario.label}`, method: 'POST', endpoint: `/error-scenarios/${scenario.id}`, preview: body,
      run: () => homologationApi.scenario(merchantId, scenario.id, body) });
  };
  const runValidation = (test) => ctx.ask({ formId: 'validation', title: `Validação local: ${test.label}`, method: '—', endpoint: 'recusado pelo portal antes de chegar ao iFood', preview: { teste: test.label },
    run: () => test.run(merchantId) });
  return (
    <div className="ifo-stack">
      <section className="ifo-form">
        <h3>Erros devolvidos pelo iFood (tratados e exibidos com clareza)</h3>
        <p className="ifo-muted">Cada cenário envia de propósito uma requisição que o iFood deve recusar. O resultado esperado é o erro: o portal mostra código, mensagem e HTTP sem esconder nada.</p>
        <div className="ifo-grid">
          <CategorySelect categories={categories} value={categoryId} onChange={setCategoryId} />
          <Field label="Código externo de um item existente" hint="Usado só no cenário de código duplicado."><input className="ifo-input" value={externalCode} onChange={(e) => setExternalCode(e.target.value)} /></Field>
        </div>
        <div className="access-table-wrap"><table className="access-table">
          <thead><tr><th>Cenário</th><th>O que é enviado</th><th>Esperado</th><th /></tr></thead>
          <tbody>{SCENARIOS.map((s) => (
            <tr key={s.id}><td><strong>{s.label}</strong></td><td>{s.does}</td><td>{s.expected}</td>
              <td><button type="button" className="ifo-secondary" disabled={!ctx.canWrite || ctx.busy || (s.needs.includes('categoryId') && !categoryId) || (s.needs.includes('externalCode') && !externalCode)} onClick={() => run(s)}>Executar…</button></td></tr>
          ))}</tbody>
        </table></div>
        {SCENARIOS.map((s) => <ResultCard key={s.id} entry={results[`scenario-${s.id}`]}>{results[`scenario-${s.id}`]?.response?.handled && <p className="ifo-muted">{describeHandled(results[`scenario-${s.id}`].response.handled)}</p>}</ResultCard>)}
      </section>
      <section className="ifo-form">
        <h3>Requisições inválidas recusadas pelo próprio portal</h3>
        <p className="ifo-muted">Nada chega ao iFood: o portal valida antes de enviar (títulos até {LIMITS.title}, descrições até {LIMITS.description}, preço positivo, status válido, limites de seleção coerentes, IDs no formato correto).</p>
        <div className="ifo-row">{VALIDATION_TESTS.map((test) => <button key={test.id} type="button" className="ifo-secondary" disabled={!ctx.canWrite || ctx.busy} onClick={() => runValidation(test)}>{test.label}…</button>)}</div>
        <ResultCard entry={results.validation} />
      </section>
    </div>
  );
}

// ------------------------------------------------------------------ Merchant
function Interruptions({ ctx }) {
  const { merchantId, results } = ctx;
  const [list, setList] = useState(null);
  const [error, setError] = useState('');
  const [form, setForm] = useState(() => {
    const start = new Date(); const end = new Date(start.getTime() + 3600 * 1000);
    return { description: 'Pausa de teste (homologação)', start: localInputValue(start), end: localInputValue(end) };
  });
  const reload = async () => {
    const result = await homologationApi.interruptions(merchantId);
    if (result.ok) { setList(result.data.interruptions || []); setError(''); } else setError(ctx.describe(result));
  };
  useEffect(() => { reload(); }, [merchantId]); // eslint-disable-line react-hooks/exhaustive-deps
  const setEndIn = (hours) => setForm((f) => ({ ...f, end: localInputValue(new Date(new Date(f.start).getTime() + hours * 3600 * 1000)) }));
  const create = (event) => {
    event.preventDefault();
    const body = buildInterruptionBody(form);
    ctx.ask({ formId: 'int-create', title: 'Criar interrupção (pausar a loja)', method: 'POST', endpoint: '/interruptions', preview: body, run: () => homologationApi.createInterruption(merchantId, body), after: reload });
  };
  const remove = (entry) => ctx.ask({ formId: 'int-delete', title: 'Remover interrupção (reabrir a loja)', method: 'DELETE', endpoint: '/interruptions/{id}', preview: { id: entry.id },
    run: () => homologationApi.deleteInterruption(merchantId, entry.id), after: reload });
  return (
    <div className="ifo-two">
      <form className="ifo-form" onSubmit={create}>
        <h3>Criar interrupção</h3>
        <Field label="Descrição"><input className="ifo-input" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></Field>
        <div className="ifo-grid">
          <Field label="Início"><input type="datetime-local" className="ifo-input" value={form.start} onChange={(e) => setForm({ ...form, start: e.target.value })} /></Field>
          <Field label="Fim"><input type="datetime-local" className="ifo-input" value={form.end} onChange={(e) => setForm({ ...form, end: e.target.value })} /></Field>
        </div>
        <div className="ifo-row"><small className="ifo-muted">Fim em:</small>{[1, 2, 24, 168].map((h) => <button key={h} type="button" className="ifo-link" onClick={() => setEndIn(h)}>{h === 168 ? '7 dias' : `${h} h`}</button>)}</div>
        <p className="ifo-muted">O iFood aceita pausas de até 7 dias. Para fechar por mais tempo, altere o horário de funcionamento.</p>
        <Submit ctx={ctx}>Criar interrupção…</Submit>
        <ResultCard entry={results['int-create']} />
      </form>
      <div className="ifo-form">
        <h3>Interrupções da loja</h3>
        <div className="ifo-row"><button type="button" className="ifo-secondary" onClick={reload}>Atualizar lista</button></div>
        {error && <div className="identity-error" role="alert">{error}</div>}
        {list && (list.length ? (
          <div className="access-table-wrap"><table className="access-table">
            <thead><tr><th>Descrição</th><th>Início</th><th>Fim</th><th /></tr></thead>
            <tbody>{list.map((entry) => (
              <tr key={entry.id}><td>{entry.description || '—'}<details className="ifo-tech"><summary>Detalhes técnicos</summary><code>{entry.id}</code></details></td><td>{entry.start || '—'}</td><td>{entry.end || '—'}</td>
                <td><button type="button" className="ifo-link" disabled={!ctx.canWrite || ctx.busy} onClick={() => remove(entry)}>Remover…</button></td></tr>
            ))}</tbody>
          </table></div>
        ) : <p className="ifo-muted">Nenhuma interrupção cadastrada.</p>)}
        <ResultCard entry={results['int-delete']} />
      </div>
    </div>
  );
}

function OpeningHours({ ctx }) {
  const { merchantId, results } = ctx;
  const [hours, setHours] = useState(() => openingHoursToText(null));
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState('');
  const [problems, setProblems] = useState([]);
  const reload = async () => {
    const result = await homologationApi.openingHours(merchantId);
    if (result.ok) { setHours(openingHoursToText(result.data.openingHours)); setLoaded(true); setError(''); } else setError(ctx.describe(result));
  };
  useEffect(() => { reload(); }, [merchantId]); // eslint-disable-line react-hooks/exhaustive-deps
  const submit = (event) => {
    event.preventDefault();
    const { body, errors } = buildOpeningHoursBody(hours);
    setProblems(errors);
    if (errors.length) return;
    ctx.ask({ formId: 'hours', title: 'Substituir horários de funcionamento', method: 'PUT', endpoint: '/opening-hours', preview: body, run: () => homologationApi.putOpeningHours(merchantId, body), after: reload });
  };
  return (
    <form className="ifo-form" onSubmit={submit}>
      <h3>Horários de funcionamento</h3>
      <p className="ifo-muted"><strong>Atenção:</strong> o envio SUBSTITUI todos os horários da loja. Dias sem turno ficam fechados. Informe os turnos como <code>09:00-14:00, 18:00-23:00</code>; um turno não pode passar da meia-noite.</p>
      <div className="ifo-row"><button type="button" className="ifo-secondary" onClick={reload}>Carregar horários atuais</button>{loaded && <small className="ifo-muted">Horários atuais carregados.</small>}</div>
      {error && <div className="identity-error" role="alert">{error}</div>}
      <div className="ifo-grid">{WEEK_DAYS.map(([id, label]) => (
        <Field key={id} label={label}><input className="ifo-input" placeholder="fechado" value={hours[id] || ''} onChange={(e) => setHours({ ...hours, [id]: e.target.value })} /></Field>
      ))}</div>
      {problems.length > 0 && <ul className="ifo-fields">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}
      <Submit ctx={ctx}>Substituir horários…</Submit>
      <ResultCard entry={results.hours} />
    </form>
  );
}

export function MerchantTab({ ctx }) {
  return <div className="ifo-stack"><Interruptions ctx={ctx} /><OpeningHours ctx={ctx} /></div>;
}
