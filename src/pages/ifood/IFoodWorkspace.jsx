import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { IFoodContext } from './IFoodContext.js';
import { describeError, ifoodApi } from '../../utils/ifood-official.js';
import { describeWriteError, homologationApi } from '../../utils/ifood-homologation.js';
import { ifoodPage } from '../../utils/ifood-nav.js';
import { merchantOptions } from '../../utils/ifood-views.js';
import { brandById, identifyBrand } from '../../utils/brands.js';
import { brandThemeVars } from '../../config/brand-themes.js';
import { useAvailabilityActions } from '../../components/ifood/AvailabilityActions.jsx';
import { IFoodMenuPage } from './IFoodMenuPage.jsx';
import { IFoodAvailabilityPage } from './IFoodAvailabilityPage.jsx';
import { IFoodStorePage } from './IFoodStorePage.jsx';
import { IFoodIntegrationsPage } from './IFoodIntegrationsPage.jsx';
import { IFoodHomologationPage } from './IFoodHomologationPage.jsx';

// Estado compartilhado da "Gestão iFood (API)": loja, catálogo lido, travas e as ações Pausar/Reativar. Fica montado enquanto o
// administrador navega entre as páginas do grupo, então trocar de página não repete a consulta ao iFood. Nada aqui grava no banco.

export function useIFoodWorkspace({ canSeeTechnical = true } = {}) {
  const [status, setStatus] = useState(null);
  const [auth, setAuth] = useState(null);
  const [merchants, setMerchants] = useState(null);
  const [merchantId, setMerchantId] = useState('');
  const [overview, setOverview] = useState(null);
  const [catalogs, setCatalogs] = useState(null);
  const [catalogId, setCatalogId] = useState('');
  const [snapshot, setSnapshot] = useState(null);
  const [errors, setErrors] = useState({});
  const [busy, setBusy] = useState({});
  const [report, setReport] = useState(null);
  const [guard, setGuard] = useState(null);
  const [guardError, setGuardError] = useState('');
  const [scope, setScope] = useState('all');
  const triedCatalog = useRef('');
  // Respostas atrasadas: trocar de unidade (ou pedir outra leitura) enquanto uma consulta está em andamento NUNCA pode deixar a
  // resposta antiga aparecer sob a unidade nova. `loadSeq` numera as leituras do catálogo; `merchantRef` é a unidade atual.
  const loadSeq = useRef(0);
  const merchantRef = useRef('');
  merchantRef.current = merchantId;

  const setErr = useCallback((key, value) => setErrors((previous) => ({ ...previous, [key]: value })), []);
  const setBusyKey = useCallback((key, value) => setBusy((previous) => ({ ...previous, [key]: value })), []);

  const connect = useCallback(async (force = false) => {
    setBusyKey('connect', true);
    setErr('status', ''); setErr('auth', ''); setErr('merchants', '');
    const st = await ifoodApi.status();
    if (st.ok) setStatus(st.data); else setErr('status', describeError(st));
    if (st.ok && st.data.configured) {
      const a = await ifoodApi.authCheck(force);
      if (a.ok) setAuth({ ok: true, expiresIn: a.data.expiresIn }); else setAuth({ ok: false, message: describeError(a) });
      if (a.ok) {
        const m = await ifoodApi.merchants();
        if (m.ok) {
          setMerchants(m.data.merchants || []);
          setMerchantId((current) => current || (m.data.merchants?.[0]?.id ?? ''));
        } else setErr('merchants', describeError(m));
      }
    }
    setBusyKey('connect', false);
  }, [setBusyKey, setErr]);
  useEffect(() => { connect(false); }, [connect]);

  useEffect(() => {
    if (!merchantId) return undefined;
    let alive = true;
    loadSeq.current += 1;                                   // invalida a leitura do catálogo que estiver em andamento (outra unidade)
    setOverview(null); setCatalogs(null); setSnapshot(null); setCatalogId(''); setReport(null); setErr('overview', ''); setErr('catalogs', ''); setErr('catalog', ''); setScope('all');
    setBusyKey('catalog', false);
    triedCatalog.current = '';
    ifoodApi.merchant(merchantId).then((r) => { if (alive) { if (r.ok) setOverview(r.data); else setErr('overview', describeError(r)); } });
    ifoodApi.catalogs(merchantId).then((r) => { if (alive) { if (r.ok) setCatalogs(r.data.catalogs || []); else setErr('catalogs', describeError(r)); } });
    return () => { alive = false; };
  }, [merchantId, setErr, setBusyKey]);

  const loadCatalog = useCallback(async (id = catalogId, refresh = false) => {
    if (!merchantId) return;
    const seq = ++loadSeq.current;
    setBusyKey('catalog', true); setErr('catalog', '');
    const r = await ifoodApi.catalog(merchantId, { catalogId: id || undefined, refresh });
    if (seq !== loadSeq.current || merchantRef.current !== merchantId) return;      // resposta velha: outra leitura/unidade já assumiu
    if (r.ok) { setSnapshot(r.data); setCatalogId(r.data.catalog?.catalogId || id || ''); } else setErr('catalog', describeError(r));
    setBusyKey('catalog', false);
  }, [merchantId, catalogId, setBusyKey, setErr]);

  // As páginas operacionais carregam o catálogo sozinhas na primeira visita (somente leitura). Sem laço: uma tentativa por loja.
  const ensureCatalog = useCallback(() => {
    if (!merchantId || !catalogs || snapshot || triedCatalog.current === merchantId) return;
    triedCatalog.current = merchantId;
    loadCatalog('', false);
  }, [merchantId, catalogs, snapshot, loadCatalog]);

  const diagnose = useCallback(async () => {
    if (!merchantId) return;
    setBusyKey('diagnose', true); setErr('diagnose', '');
    const r = await ifoodApi.diagnostics(merchantId, catalogId || undefined);
    if (merchantRef.current !== merchantId) return;
    if (r.ok) setReport(r.data); else setErr('diagnose', describeError(r));
    setBusyKey('diagnose', false);
  }, [merchantId, catalogId, setBusyKey, setErr]);

  // Travas de escrita: só informativo (o servidor revalida tudo a cada operação). Sem escrita liberada, os botões ficam desabilitados.
  const loadGuard = useCallback(async () => {
    if (!merchantId) return;
    setGuardError('');
    const r = await homologationApi.status(merchantId);
    if (merchantRef.current !== merchantId) return;          // a trava de OUTRA unidade nunca habilita botões desta
    if (r.ok) setGuard(r.data); else { setGuard(null); setGuardError(describeWriteError(r)); }
  }, [merchantId]);
  useEffect(() => { setGuard(null); loadGuard(); }, [loadGuard]);

  const actions = useAvailabilityActions({ merchantId, catalogId, canWrite: guard?.canWrite, reload: () => loadCatalog(catalogId, false) });
  const selected = useMemo(() => (merchants || []).find((m) => m.id === merchantId) || null, [merchants, merchantId]);
  // Ainda conectando/listando as unidades (nem erro, nem "sem configuração"): as páginas mostram "conectando", não "selecione uma unidade".
  const loadingUnits = merchants === null && !errors.status && !errors.merchants && !(status && !status.configured) && !(auth && !auth.ok);

  return {
    status, auth, merchants, merchantId, setMerchantId, selected, overview, catalogs, catalogId, snapshot, errors, busy, report, guard, guardError, loadGuard,
    scope, setScope, actions, connect, loadCatalog, ensureCatalog, diagnose, canSeeTechnical, loadingUnits,
  };
}

const PAGES = {
  'ifood-menu': IFoodMenuPage,
  'ifood-avail': IFoodAvailabilityPage,
  'ifood-store': IFoodStorePage,
  'ifood-integ': IFoodIntegrationsPage,
  'ifood-homolog': IFoodHomologationPage,
};

function UnitBar({ ws }) {
  const options = useMemo(() => merchantOptions(ws.merchants || []), [ws.merchants]);
  if (!options.length) return null;
  return (
    <div className="ifo-unitbar">
      <span className="ifo-unitbar-brand">
        <span className="ifo-unitbar-dot" aria-hidden="true" />
        <label htmlFor="ifo-unit">Unidade</label>
      </span>
      <select id="ifo-unit" className="ifo-select" value={ws.merchantId} onChange={(event) => ws.setMerchantId(event.target.value)} aria-label="Unidade">
        {options.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
      </select>
      <small className="ifo-muted">{ws.status?.restrictedToAllowlist ? 'Somente as unidades liberadas para consulta.' : 'Unidades autorizadas ao aplicativo.'}</small>
    </div>
  );
}

export function IFoodWorkspace({ page = 'ifood-menu', onNavigate = () => {}, canSeeTechnical = true }) {
  const ws = useIFoodWorkspace({ canSeeTechnical });
  const meta = ifoodPage(page);
  const Page = PAGES[page] || IFoodMenuPage;
  const anyError = Object.values(ws.errors).filter(Boolean);
  const value = useMemo(() => ({ ...ws, go: onNavigate }), [ws, onNavigate]);
  const connectionDown = ws.status && (!ws.status.configured || (ws.auth && !ws.auth.ok));
  const unitBrand = ws.selected?.name ? brandById(identifyBrand(ws.selected.name)) : null;

  return (
    <IFoodContext.Provider value={value}>
      <section className="access-page ifo-page" style={brandThemeVars(unitBrand)}>
        <header className="access-hero">
          <div>
            <span className="eyebrow">GESTÃO iFOOD (API)</span>
            <h1>{meta.title}</h1>
            <p>{meta.blurb}</p>
          </div>
        </header>

        {ws.status?.writesEnabled
          ? <div className="av2-banner" role="status"><strong>Modo homologação.</strong> Pausar, reativar e demais alterações só valem para a loja de teste (nunca em produção) e ficam auditadas.</div>
          : <div className="av2-banner" role="status"><strong>Modo somente leitura.</strong> Nenhuma alteração no iFood está habilitada neste ambiente.</div>}
        {connectionDown && page !== 'ifood-integ' && (
          <div className="identity-error" role="alert">A conexão com o iFood não está pronta. <button type="button" className="ifo-link" onClick={() => onNavigate('ifood-integ')}>Ver Integrações</button></div>
        )}
        {anyError.map((message) => <div key={message} className="identity-error" role="alert">{message}</div>)}

        <UnitBar ws={ws} />
        <Page />
      </section>
    </IFoodContext.Provider>
  );
}
