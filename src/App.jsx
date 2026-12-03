import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from 'react';
import { Splash } from './components/layout/Splash.jsx';
import { PortalHeader } from './components/layout/PortalHeader.jsx';
import { ChunkErrorBoundary } from './components/layout/ChunkErrorBoundary.jsx';
import { AnalysisFilters } from './components/ui/AnalysisFilters.jsx';
import { BrandScopeBar } from './components/ui/BrandScopeBar.jsx';
import { PageSkeleton } from './components/ui/Skeleton.jsx';
import { DashPage } from './pages/DashPage.jsx';
import { FranchPage } from './pages/FranchPage.jsx';
import { ItemsOverviewPage } from './pages/ItemsOverviewPage.jsx';
import { CatPage } from './pages/CatPage.jsx';
import { RankPage } from './pages/RankPage.jsx';
import { NetworkPage } from './pages/NetworkPage.jsx';
import { PotentialPageV2 } from './pages/PotentialPageV2.jsx';
import { FranchiseCatalogPage } from './pages/FranchiseCatalogPage.jsx';
import { ForneriaPage } from './pages/ForneriaPage.jsx';
import {
  getSyncTriggerStatus, loadCatalogChunk, loadDataRemote, loadSummaryRemote, triggerSyncNow,
} from './utils/remote-storage.js';
import { combineCatalogCubes } from './utils/merge.js';
import { compareShifts, monthsBetween, resolvePeriodRange } from './utils/period.js';
import { PortalLogin } from './components/PortalLogin.jsx';
import { PortalLoginV2 } from './components/PortalLoginV2.jsx';
import { FirstAccess } from './components/FirstAccess.jsx';
import { ForgotPassword, ResetPassword } from './components/PasswordRecovery.jsx';
import { ROLE_LABELS, fetchAuthConfig, fetchMe, logoutV2, readResetRoute, setCsrfToken } from './utils/auth-v2.js';
import { BrandSelector } from './components/BrandSelector.jsx';
import { PotentialAccessGate } from './components/PotentialAccessGate.jsx';
import { FranchiseIdentityGate } from './components/FranchiseIdentityGate.jsx';
import { FranchiseFeedbackPage } from './pages/FranchiseFeedbackPage.jsx';
import { AlertsPage } from './pages/AlertsPage.jsx';
import { FranchiseAlertsPage } from './pages/FranchiseAlertsPage.jsx';
import { brandById, identifyBrand } from './utils/brands.js';
import { brandThemeVars } from './config/brand-themes.js';
import { tabEnabled } from './config/features.js';
import { decodeCatalogCube } from './utils/pivot-cache.js';
import { isSameStore, resolveStoreSelection } from './utils/stores.js';
import { applyPriceDrafts, emptyDrafts, withPriceDraft } from './utils/price-drafts.js';
import { applyPriceOverrides, fetchPriceOverrides, overrideKey, savePriceOverride } from './utils/price-overrides.js';
import { collapseShiftRows } from './utils/analytics.js';
import { useAlertIgnores } from './hooks/useAlertIgnores.js';
import { buildAlertCatalogOptions } from './utils/alert-ignores.js';
import { IFOOD_TAB_IDS, isIfoodTab } from './utils/ifood-nav.js';

const AdminPage = lazy(() => import('./pages/AdminPage.jsx').then((module) => ({ default: module.AdminPage })));
const AutomatedNotificationPage = lazy(() => import('./pages/AutomatedNotificationPage.jsx').then((module) => ({ default: module.AutomatedNotificationPage })));
const IFoodWorkspace = lazy(() => import('./pages/ifood/IFoodWorkspace.jsx').then((module) => ({ default: module.IFoodWorkspace })));
const UserManagementPage = lazy(() => import('./pages/UserManagementPage.jsx').then((module) => ({ default: module.UserManagementPage })));
const ManagementPage = lazy(() => import('./pages/ManagementPage.jsx').then((module) => ({ default: module.ManagementPage })));

// Abas que não usam os filtros de período/turno.
const NON_ANALYSIS_TABS = ['notify', 'update', 'access', 'users', ...IFOOD_TAB_IDS];

function summarizeUnits(entries, effectiveTo, effectiveShift) {
  const range = new Map();
  entries.forEach((entry) => {
    const current = range.get(entry.label) || {
      ...entry, total: 0, active: 0, paused: 0, pausedRevenue: 0, observations: 0,
    };
    current.total += entry.total;
    current.active += entry.active;
    current.paused += entry.paused;
    current.pausedRevenue += Number(entry.pausedRevenue) || 0;
    current.observations += 1;
    current.pausedPct = current.total ? current.paused / current.total : 0;
    range.set(entry.label, current);
  });
  return [...range.values()].map((entry) => ({
    loja: entry.label,
    categoria: '',
    item: '',
    dia: effectiveTo,
    shift: effectiveShift,
    status: 'Resumo',
    precoNum: 0,
    unitTotal: entry.total,
    unitActive: entry.active,
    unitPaused: entry.paused,
    unitPausedPct: entry.pausedPct,
    unitPausedRevenue: entry.pausedRevenue,
    observations: entry.observations,
    summaryOnly: true,
  }));
}

export function App() {
  const [splash, setSplash] = useState(true);
  const [auth, setAuth] = useState(null);
  const [sessionReady, setSessionReady] = useState(false);
  // Login individual (v2): só aparece quando o servidor informa que a feature flag está ligada.
  const [v2Config, setV2Config] = useState({ enabled: false });
  const [v2Me, setV2Me] = useState(null);
  const [authScreen, setAuthScreen] = useState('login'); // 'login' | 'forgot' | 'legacy'
  const [resetToken, setResetToken] = useState(() => readResetRoute());
  const [context, setContext] = useState(null);
  const [tab, setTab] = useState('network');
  const [all, setAll] = useState([]);
  const [syncing, setSyncing] = useState(false);
  // "Sincronizado às" — quando o dashboard buscou este snapshot (uploadedAt
  // do payload), distinto de "Dados até" (a última carga REAL, ver
  // latestFullLoad abaixo). Nunca usamos isso pra fingir que os dados em si
  // são mais recentes do que realmente são.
  const [dataUploadedAt, setDataUploadedAt] = useState(null);
  // Estado do botão admin "Atualizar dados": 'idle' | 'requesting' |
  // 'requested' | 'running' | 'updated' | 'no_new_data' | 'failed' |
  // 'unknown' | 'cooldown'. Espelha o campo `outcome` de
  // GET /api/data/sync-status (que consulta a API do GitHub Actions de
  // verdade) — nunca promete um resultado que o backend não confirmou.
  const [syncTrigger, setSyncTrigger] = useState({ status: 'idle', error: null, cooldownRemaining: 0 });
  // Ajustes de preço locais (não salvos) para itens sem preço cadastrado —
  // ver src/utils/price-drafts.js. Fica no App porque precisa refletir em
  // todas as páginas que usam detailRows/productRows, não só na de Potencial.
  const [priceDrafts, setPriceDrafts] = useState(emptyDrafts());
  const [priceOverrides, setPriceOverrides] = useState({});
  const setPriceDraft = (info) => setPriceDrafts((current) => withPriceDraft(current, info));
  const persistPrice = async (info) => {
    const result = await savePriceOverride(info);
    setPriceOverrides((current) => ({ ...current, [overrideKey(info.store, info.item)]: result.override }));
    return result.override;
  };
  // preset: 'last' (padrão — sempre a última carga REAL) | '7' | '14' |
  // 'custom' (usa customFrom/customTo, escolhidos no calendário do
  // "Personalizado" em AnalysisFilters.jsx). Nunca guardamos from/to brutos
  // aqui — eles são sempre recalculados a partir de sortedDates via
  // resolvePeriodRange (src/utils/period.js), o que garante que um reload
  // sempre reabra em "Última carga" usando a maior data real disponível.
  const [filters, setFilters] = useState({
    preset: 'last',
    customFrom: null,
    customTo: null,
    shift: null,
    brandId: 'all',
  });

  useEffect(() => {
    localStorage.removeItem('italinhouse_v6');
    let cancelled = false;
    (async () => {
      const config = await fetchAuthConfig();
      if (cancelled) return;
      setV2Config(config);
      try {
        const response = await fetch('/api/session', { credentials: 'same-origin', cache: 'no-store' });
        if (response.ok) {
          const session = await response.json();
          if (session?.v2) {
            setCsrfToken(session.csrfToken);
            const me = await fetchMe();
            if (me.ok) setV2Me(me.data);
          }
          if (!cancelled) {
            setAuth(session?.authenticated ? {
              role: session.role, identified: session.identified, identity: session.identity, v2: Boolean(session.v2),
            } : null);
          }
        } else if (response.status === 403 && response.headers.get('x-auth-action') === 'change-password') {
          const me = await fetchMe();                 // sessão v2 em primeiro acesso: só a troca de senha é permitida
          if (me.ok) { setCsrfToken(me.data.csrfToken); setV2Me(me.data); }
        }
      } catch { /* sem sessão */ }
      if (!cancelled) setSessionReady(true);
    })();
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!auth?.role || (auth.role === 'franchise' && !auth.identified)) return;
    setSyncing(true);
    setAll([]);
    loadDataRemote()
      .then((result) => {
        if (result?.rows?.length) {
          setAll(result.rows);
          setDataUploadedAt(result.uploadedAt || null);
          setFilters({ from: null, to: null, shift: null, brandId: 'all' });
        }
      })
      .finally(() => setSyncing(false));
  }, [auth, context?.store]);

  // Login individual com UMA loja liberada: não há o que escolher — o servidor já entrega só essa loja.
  useEffect(() => {
    if (!auth?.v2 || auth.role !== 'franchise' || context || !all.length) return;
    if (v2Me?.networkWide || (v2Me?.units || []).length !== 1) return;
    const meta = all.find((row) => row.unitHistory?.length) || {};
    const labels = [...new Set((meta.unitHistory || []).map((entry) => entry.label).filter(Boolean))];
    if (labels.length === 1) selectFranchiseContext({ brandId: identifyBrand(labels[0]), store: labels[0] });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [auth, all, context, v2Me]);

  // Arquitetura particionada (summary.json.gz + catalog-chunks/{YYYY-MM}) —
  // ver backend/catalog_chunks.py. Carregado EM PARALELO ao "all" legado
  // acima: enquanto o summary não existir (pré-migração) ou o backend
  // decidir que o current.json.gz legado é mais recente (upload manual
  // feito depois da migração — ver _active_summary_source no backend),
  // `summary` fica null e o app cai de volta no caminho 100% legado (nada
  // muda visualmente nesse caso).
  const [summary, setSummary] = useState(null);
  const [combinedCube, setCombinedCube] = useState(null);
  const [catalogLoading, setCatalogLoading] = useState(false);

  useEffect(() => {
    if (!auth?.role || (auth.role === 'franchise' && !auth.identified)) return;
    let cancelled = false;
    loadSummaryRemote().then((data) => {
      if (cancelled) return;
      setSummary(data);
      if (data?.uploadedAt) setDataUploadedAt(data.uploadedAt);
    });
    return () => { cancelled = true; };
  }, [auth, context?.store]);

  const legacyMetadata = useMemo(() => all.find((row) => row.networkSummary || row.catalogRows) || {}, [all]);
  const metadata = useMemo(() => (summary ? {
    networkSummary: summary.networkSummary ?? null,
    networkHistory: summary.networkHistory || [],
    unitHistory: summary.unitHistory || [],
    unitStats: summary.unitStats || [],
    dataShift: summary.dataShift,
    lastSourceDataAt: summary.lastSourceDataAt,
    catalogHistory: legacyMetadata.catalogHistory || [],
    catalogRows: legacyMetadata.catalogRows || [],
    productHistory: legacyMetadata.productHistory || [],
    forneriaSummaryHistory: legacyMetadata.forneriaSummaryHistory || [],
    catalogCube: combinedCube,
  } : legacyMetadata), [summary, combinedCube, legacyMetadata]);

  // Estados em que ainda vale a pena continuar consultando o GitHub Actions
  // — os "terminais" (updated/no_new_data/failed/unknown) não entram aqui:
  // eles só mudam de novo quando o admin clicar de novo.
  const SYNC_TRACKING_STATUSES = ['requested', 'running'];

  // Consulta o estado do disparo ao abrir, pra já mostrar o botão
  // desabilitado/retomar o acompanhamento se outra aba/pessoa acabou de
  // disparar (ou se a página foi recarregada no meio do processo).
  useEffect(() => {
    if (auth?.role !== 'admin') return;
    getSyncTriggerStatus().then((status) => {
      if (!status) return;
      if (SYNC_TRACKING_STATUSES.includes(status.outcome)) {
        setSyncTrigger({ status: status.outcome, error: null, cooldownRemaining: status.cooldownRemaining || 0 });
      } else if (status.inFlight) {
        setSyncTrigger({ status: 'requested', error: null, cooldownRemaining: status.cooldownRemaining || 0 });
      } else if (status.cooldownRemaining) {
        setSyncTrigger({ status: 'cooldown', error: null, cooldownRemaining: status.cooldownRemaining });
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [auth?.role]);

  // Enquanto o disparo estiver em 'requested'/'running', consulta
  // GET /api/data/sync-status periodicamente — esse endpoint agora consulta
  // a API real do GitHub Actions e devolve o outcome verdadeiro (nunca
  // inferido só pelo uploadedAt ter mudado). Só quando outcome === 'updated'
  // é que recarregamos os dados (GET /api/data) pra pegar as linhas novas.
  useEffect(() => {
    if (!SYNC_TRACKING_STATUSES.includes(syncTrigger.status)) return;
    let cancelled = false;
    const interval = setInterval(async () => {
      const status = await getSyncTriggerStatus();
      if (cancelled) return;
      if (!status) return; // falha de rede pontual — tenta de novo no próximo tick
      const outcome = status.outcome;
      if (outcome === 'updated') {
        const result = await loadDataRemote();
        if (cancelled) return;
        if (result?.rows?.length) {
          setAll(result.rows);
          setDataUploadedAt(result.uploadedAt || null);
        }
        setSyncTrigger({ status: 'updated', error: null, cooldownRemaining: 0 });
      } else if (outcome === 'no_new_data' || outcome === 'failed') {
        setSyncTrigger({ status: outcome, error: null, cooldownRemaining: 0 });
      } else if (outcome === 'requested' || outcome === 'running') {
        setSyncTrigger((current) => (
          current.status === outcome ? current : { status: outcome, error: null, cooldownRemaining: 0 }
        ));
      }
      // outcome null/'unknown' enquanto ainda tracking: mantém o status atual
      // e tenta de novo no próximo tick — só desiste no timeout abaixo.
    }, 10_000);
    // Não fica esperando pra sempre: depois de 6min sem uma conclusão real
    // (completed com sucesso ou falha), assume estado indeterminado — nunca
    // "Dados atualizados" nem "Nenhum dado novo" sem confirmação do GitHub.
    const timeout = setTimeout(() => {
      if (!cancelled) setSyncTrigger((current) => (
        SYNC_TRACKING_STATUSES.includes(current.status)
          ? { status: 'unknown', error: null, cooldownRemaining: 0 }
          : current
      ));
    }, 6 * 60_000);
    return () => { cancelled = true; clearInterval(interval); clearTimeout(timeout); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [syncTrigger.status]);

  async function handleTriggerSync() {
    setSyncTrigger({ status: 'requesting', error: null, cooldownRemaining: 0 });
    try {
      const result = await triggerSyncNow();
      setSyncTrigger({ status: 'requested', error: null, cooldownRemaining: result.cooldownSeconds || 0 });
    } catch (error) {
      // 'failed' (não 'idle') é o que liga o estilo de erro do botão
      // (is-error) e o rótulo "Falha na atualização" — ver PortalHeader.jsx.
      setSyncTrigger({ status: 'failed', error: error.message, cooldownRemaining: 0 });
    }
  }

  useEffect(() => {
    if (!auth?.role || (auth.role === 'franchise' && !context?.store)) return;
    fetchPriceOverrides().then(setPriceOverrides);
  }, [auth?.role, context?.store]);

  const unitHistory = metadata.unitHistory || [];
  const catalogHistory = metadata.catalogHistory?.length
    ? metadata.catalogHistory
    : (metadata.catalogRows || []);
  const productHistory = metadata.productHistory || [];
  const networkHistoryList = metadata.networkHistory || [];
  const sortedDates = useMemo(() => [...new Set([
    ...networkHistoryList.map((entry) => entry.date),
    ...unitHistory.map((entry) => entry.date),
    ...catalogHistory.map((entry) => entry.dia),
    ...productHistory.map((entry) => entry.dia),
  ].filter(Boolean))].sort(), [metadata, unitHistory, catalogHistory, productHistory]);
  const lastDate = sortedDates.at(-1) || null;
  // Nem toda carga enviada traz o catálogo completo (a de Jantar às vezes só
  // tem o consolidado da Forneria). Por isso a data/turno padrão seguem a
  // última carga que realmente tem catálogo completo (networkHistory), e não
  // o rótulo do último arquivo importado — senão a tela abre "vazia" mesmo
  // com dados completos já salvos na nuvem.
  const latestFullLoad = useMemo(() => {
    // No perfil franqueado o backend remove o consolidado da rede por
    // segurança. Nesse caso, a unitHistory da própria loja passa a ser a
    // fonte para descobrir a última data/turno disponível.
    const availableLoads = networkHistoryList.length ? networkHistoryList : unitHistory;
    if (!availableLoads.length) return null;
    // Em caso de empate de data, o turno cronologicamente mais tarde vence
    // (Jantar > Almoço, sempre — ver compareShifts). ANTES comparava
    // `a.shift === metadata.dataShift`, um rótulo residual que a
    // sincronização automática do Postgres nunca recalcula (fica travado no
    // valor do último upload manual de planilha) — isso fazia uma carga de
    // Jantar do mesmo dia perder pra uma de Almoço sempre que dataShift
    // estivesse (incorretamente) travado em "Almoço".
    return [...availableLoads].sort((a, b) => {
      if (a.date !== b.date) return a.date < b.date ? -1 : 1;
      return compareShifts(a.shift, b.shift);
    }).at(-1);
  }, [networkHistoryList, unitHistory]);
  const defaultDate = latestFullLoad?.date || lastDate;
  const defaultShift = latestFullLoad?.shift
    || (['Almoço', 'Jantar', 'Ambos'].includes(metadata.dataShift) ? metadata.dataShift : null)
    || 'Jantar';
  // Período da análise: sempre derivado de sortedDates (datas REAIS de
  // carga) via resolvePeriodRange (src/utils/period.js) — nunca de
  // "últimos 3 meses" nem de "hoje". Preset padrão é 'last', então um
  // reload sempre reabre com De = Até = última carga real disponível. A
  // janela de retenção de 3 meses (summary.effectiveFrom/effectiveTo,
  // calculada no backend — ver backend/catalog_chunks.py::cutoff_from)
  // continua existindo só para limitar quais chunks existem/são
  // publicados; ela não é mais o período *default* exibido na tela.
  const periodRange = useMemo(
    () => resolvePeriodRange(filters.preset, sortedDates, { from: filters.customFrom, to: filters.customTo }),
    [filters.preset, filters.customFrom, filters.customTo, sortedDates],
  );
  const effectiveFrom = periodRange.from || defaultDate;
  const effectiveTo = periodRange.to || defaultDate;
  const effectiveShift = filters.shift || defaultShift;
  const selectedDate = effectiveTo;

  // Busca só os chunks mensais (catalogCube) que o período selecionado
  // realmente cobre — nunca o histórico inteiro. O cache em
  // loadCatalogChunk (remote-storage.js) já evita rebaixar um chunk cujo
  // updatedAt não mudou desde a última busca.
  useEffect(() => {
    if (!summary?.chunks) { setCombinedCube(null); return undefined; }
    const periods = monthsBetween(effectiveFrom, effectiveTo).filter((period) => summary.chunks[period]);
    if (!periods.length) { setCombinedCube(null); return undefined; }
    let cancelled = false;
    setCatalogLoading(true);
    Promise.all(periods.map((period) => loadCatalogChunk(period, summary.chunks[period]?.updatedAt)))
      .then((cubes) => { if (!cancelled) setCombinedCube(combineCatalogCubes(cubes)); })
      .finally(() => { if (!cancelled) setCatalogLoading(false); });
    return () => { cancelled = true; };
  }, [summary, effectiveFrom, effectiveTo]);
  const isAdmin = auth?.role === 'admin';
  // Fonte única das regras de exclusão de monitoramento (ver
  // src/hooks/useAlertIgnores.js) — chamada uma vez aqui e repassada como
  // prop pras páginas que consomem (Itens, Categorias, Alertas, Gestão),
  // igual ao padrão já usado para priceOverrides. Só habilita a busca
  // quando já há sessão (e, pra franquia, unidade selecionada) — mesma
  // condição de fetchPriceOverrides abaixo.
  const alertIgnoresEnabled = Boolean(auth?.role) && (auth.role !== 'franchise' || Boolean(context?.store));
  const alertIgnores = useAlertIgnores(alertIgnoresEnabled);
  const scopeBrand = isAdmin ? filters.brandId : (context?.brandId || 'all');
  const franchiseStoreCandidates = useMemo(() => [...new Set(unitHistory
    .map((entry) => entry.label)
    .filter((label) => label && (scopeBrand === 'all' || identifyBrand(label) === scopeBrand)))], [unitHistory, scopeBrand]);
  const resolvedFranchiseStore = useMemo(() => (
    resolveStoreSelection(context?.store, franchiseStoreCandidates)
  ), [context?.store, franchiseStoreCandidates]);
  const scopeStore = isAdmin ? 'all' : (resolvedFranchiseStore || context?.store || 'all');
  const matchesScope = useCallback((store) => (
    (scopeBrand === 'all' || identifyBrand(store) === scopeBrand)
    && (scopeStore === 'all' || isSameStore(store, scopeStore))
  ), [scopeBrand, scopeStore]);
  // 'Ambos' combina Almoço e Jantar em vez de filtrar por um turno só — útil
  // porque um item pode pausar em turnos diferentes (ou no mesmo) e cada
  // pausa é uma perda de receita separada; olhando só um turno por vez isso
  // fica subestimado.
  const matchesShift = useCallback(
    (shift) => effectiveShift === 'Ambos' || !shift || shift === effectiveShift,
    [effectiveShift],
  );
  const unitEntries = useMemo(() => unitHistory.filter((entry) => (
    entry.date >= effectiveFrom
    && entry.date <= effectiveTo
    && matchesShift(entry.shift)
    && matchesScope(entry.label)
  )), [unitHistory, effectiveFrom, effectiveTo, matchesShift, matchesScope]);
  const networkRows = useMemo(
    () => summarizeUnits(unitEntries, effectiveTo, effectiveShift),
    [unitEntries, effectiveTo, effectiveShift],
  );
  const rankingEntries = useMemo(() => unitHistory.filter((entry) => (
    entry.date >= effectiveFrom
    && entry.date <= effectiveTo
    && matchesShift(entry.shift)
    && (scopeBrand === 'all' || identifyBrand(entry.label) === scopeBrand)
  )), [unitHistory, effectiveFrom, effectiveTo, matchesShift, scopeBrand]);
  const rankingRows = useMemo(
    () => summarizeUnits(rankingEntries, effectiveTo, effectiveShift),
    [rankingEntries, effectiveTo, effectiveShift],
  );
  const scopedSnapshot = useMemo(() => networkRows.reduce((summary, row) => ({
    activeItems: summary.activeItems + row.unitActive,
    pausedItems: summary.pausedItems + row.unitPaused,
    totalItems: summary.totalItems + row.unitTotal,
    shift: effectiveShift,
    updatedAt: `${effectiveFrom}${effectiveFrom !== effectiveTo ? ` a ${effectiveTo}` : ''}`,
  }), { activeItems: 0, pausedItems: 0, totalItems: 0 }), [networkRows, effectiveShift, effectiveFrom, effectiveTo]);
  const networkHistoryEntries = useMemo(() => (metadata.networkHistory || []).filter((entry) => (
    entry.date >= effectiveFrom
    && entry.date <= effectiveTo
    && matchesShift(entry.shift)
  )), [metadata.networkHistory, effectiveFrom, effectiveTo, matchesShift]);
  const networkSnapshot = scopeBrand === 'all' && scopeStore === 'all' && networkHistoryEntries.length
    ? networkHistoryEntries.reduce((summary, entry) => ({
      activeItems: summary.activeItems + entry.activeItems,
      pausedItems: summary.pausedItems + entry.pausedItems,
      totalItems: summary.totalItems + entry.totalItems,
      shift: effectiveShift,
      updatedAt: `${effectiveFrom}${effectiveFrom !== effectiveTo ? ` a ${effectiveTo}` : ''}`,
    }), { activeItems: 0, pausedItems: 0, totalItems: 0 })
    : scopedSnapshot;
  const cubeRows = useMemo(() => decodeCatalogCube(metadata.catalogCube, {
    from: effectiveFrom,
    to: effectiveTo,
    shift: effectiveShift === 'Ambos' ? null : effectiveShift,
    brand: scopeBrand,
    store: scopeStore,
  }), [metadata.catalogCube, effectiveFrom, effectiveTo, effectiveShift, scopeBrand, scopeStore]);
  const snapshotDates = useMemo(() => metadata.catalogCube?.dates?.length
    ? [...metadata.catalogCube.dates].sort()
    : [...new Set(catalogHistory.map((row) => row.dia).filter(Boolean))].sort(), [metadata.catalogCube?.dates, catalogHistory]);
  const exactSnapshotDates = useMemo(
    () => snapshotDates.filter((date) => date >= effectiveFrom && date <= effectiveTo),
    [snapshotDates, effectiveFrom, effectiveTo],
  );
  const detailReferenceDate = useMemo(() => (
    metadata.catalogCube?.records?.length || exactSnapshotDates.length
      ? null
      : [...snapshotDates].sort((a, b) => Math.abs(new Date(a) - new Date(effectiveTo)) - Math.abs(new Date(b) - new Date(effectiveTo)))[0]
  ), [metadata.catalogCube?.records, exactSnapshotDates, snapshotDates, effectiveTo]);
  const detailDates = useMemo(
    () => exactSnapshotDates.length ? new Set(exactSnapshotDates) : new Set(detailReferenceDate ? [detailReferenceDate] : []),
    [exactSnapshotDates, detailReferenceDate],
  );
  const fallbackDetailRows = useMemo(() => catalogHistory.filter((row) => (
    detailDates.has(row.dia)
    && matchesShift(row.shift || metadata.dataShift)
    && matchesScope(row.loja)
  )).map((row) => detailReferenceDate ? { ...row, snapshotReference: true } : row), [catalogHistory, detailDates, matchesShift, matchesScope, metadata.dataShift, detailReferenceDate]);
  const detailRows = metadata.catalogCube?.records?.length ? cubeRows : fallbackDetailRows;
  const productRows = useMemo(() => productHistory.filter((row) => (
    row.dia >= effectiveFrom
    && row.dia <= effectiveTo
    && matchesShift(row.shift)
    && (scopeBrand === 'all' || row.brandId === scopeBrand || identifyBrand(row.loja) === scopeBrand)
  )), [productHistory, effectiveFrom, effectiveTo, matchesShift, scopeBrand]);
  const forneriaSummaries = useMemo(() => (metadata.forneriaSummaryHistory || []).filter((entry) => (
    entry.date >= effectiveFrom
    && entry.date <= effectiveTo
    && entry.shift === effectiveShift
    && (scopeBrand === 'all' || entry.brandId === scopeBrand)
  )), [metadata.forneriaSummaryHistory, effectiveFrom, effectiveTo, effectiveShift, scopeBrand]);
  const brandStores = useMemo(() => [...new Set(unitHistory.map((entry) => entry.label).filter(Boolean))], [unitHistory]);
  const isLatestSingle = effectiveFrom === lastDate && effectiveTo === lastDate;
  const pageRows = networkRows;
  // Com "Ambos" selecionado, um item pode aparecer 1x por turno no mesmo
  // dia — sem isso, contagens de pausados/ativos ficavam infladas (somando
  // turnos em vez de olhar itens distintos). Ver collapseShiftRows.
  const overriddenDetailRows = useMemo(() => applyPriceOverrides(detailRows, priceOverrides), [detailRows, priceOverrides]);
  const overriddenProductRows = useMemo(() => applyPriceOverrides(productRows, priceOverrides), [productRows, priceOverrides]);
  const shiftCollapsedDetailRows = useMemo(() => (
    effectiveShift === 'Ambos' ? collapseShiftRows(overriddenDetailRows) : overriddenDetailRows
  ), [overriddenDetailRows, effectiveShift]);
  const shiftCollapsedProductRows = useMemo(() => (
    effectiveShift === 'Ambos' ? collapseShiftRows(overriddenProductRows) : overriddenProductRows
  ), [overriddenProductRows, effectiveShift]);
  // Aplica os ajustes locais de preço por cima das linhas reais de item —
  // um único ponto central, então qualquer página que use draftedDetailRows
  // ou draftedProductRows já reflete o valor digitado, sem precisar mexer
  // em cada página separadamente.
  const draftedDetailRows = useMemo(() => applyPriceDrafts(shiftCollapsedDetailRows, priceDrafts), [shiftCollapsedDetailRows, priceDrafts]);
  const draftedProductRows = useMemo(() => applyPriceDrafts(shiftCollapsedProductRows, priceDrafts), [shiftCollapsedProductRows, priceDrafts]);
  // Potencial precisa preservar Almoço e Jantar separadamente quando o filtro
  // está em Ambos; as demais páginas podem colapsar turnos para contar itens.
  const potentialRows = useMemo(() => applyPriceDrafts(overriddenDetailRows, priceDrafts), [overriddenDetailRows, priceDrafts]);
  // Catálogo real (marcas/unidades/categorias/itens) pra o formulário de
  // "nova exclusão" centralizado em Gestão — deriva do mesmo
  // draftedDetailRows que as outras páginas admin usam, nunca de uma lista
  // fixa de marcas/unidades.
  const alertIgnoreCatalogOptions = useMemo(() => buildAlertCatalogOptions(draftedDetailRows), [draftedDetailRows]);
  const shiftHasNetworkData = effectiveShift === 'Ambos'
    || (metadata.networkHistory || []).some((entry) => entry.shift === effectiveShift)
    || unitHistory.some((entry) => entry.shift === effectiveShift);

  // Login individual concluído (ou troca de senha do 1º acesso): `me` vem de /api/v2/*.
  function authenticatedV2(me) {
    setV2Me(me);
    if (me.mustChangePassword) return;                // a tela de primeiro acesso assume
    setCsrfToken(me.csrfToken);
    authenticated({
      role: me.legacyRole, identified: true, v2: true,
      identity: { name: me.user.nome || me.user.username, email: me.user.email || '' },
    });
  }

  function authenticated(next) {
    setAuth(next);
    if (next.role === 'admin') {
      setContext({ role: 'admin' });
      setTab('network');
    } else {
      setContext(null);
      setTab('dash');
    }
  }

  async function logout() {
    if (auth?.v2 || v2Me) {
      await logoutV2().catch(() => {});
      setV2Me(null);
      setAuthScreen('login');
    }
    await fetch('/api/session', { method: 'DELETE', credentials: 'same-origin' }).catch(() => {});
    setAuth(null);
    setAll([]);
    setContext(null);
    setTab('network');
  }

  async function selectFranchiseContext(next) {
    await fetch('/api/access/context', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(next),
    }).catch(() => {});
    setContext({ ...next, role: 'franchise' });
    setTab('dash');
  }

  if (splash || !sessionReady) return <Splash onDone={() => setSplash(false)} />;

  // Link individual de redefinição de senha (/redefinir-senha?token=…): tela própria, antes de qualquer login.
  if (resetToken !== null && v2Config.enabled) {
    return <ResetPassword token={resetToken} onFinished={() => { setResetToken(null); setAuthScreen('login'); }} />;
  }

  // Primeiro acesso do login individual: exclusivo — nenhuma outra funcionalidade antes de trocar a senha.
  if (v2Me?.mustChangePassword) {
    return <FirstAccess me={v2Me} onDone={authenticatedV2} onCancel={logout} />;
  }

  if (!auth?.role) {
    if (v2Config.enabled && authScreen !== 'legacy') {
      return authScreen === 'forgot'
        ? <ForgotPassword onBack={() => setAuthScreen('login')} />
        : <PortalLoginV2 onAuthenticated={authenticatedV2} onForgot={() => setAuthScreen('forgot')}
            onUseLegacy={v2Config.legacyLogin ? () => setAuthScreen('legacy') : null} />;
    }
    return <PortalLogin onAuthenticated={authenticated} />;
  }

  // Conta sem lojas liberadas (ainda não vinculada ou com identidade de loja não confirmada): nada é carregado.
  if (auth.v2 && auth.role === 'franchise' && v2Me && !v2Me.networkWide && v2Me.units.length === 0) {
    return (
      <main className="identity-shell"><section className="identity-card">
        <div className="identity-mark">IH</div>
        <span className="eyebrow">ACESSO</span>
        <h1>Nenhuma loja liberada</h1>
        <p>Sua conta ainda não está vinculada a uma loja liberada para consulta. Peça ao seu gestor ou ao administrador do portal.</p>
        <button className="identity-back" type="button" onClick={logout}>Sair</button>
      </section></main>
    );
  }

  if (auth.role === 'franchise' && !auth.identified) {
    return <FranchiseIdentityGate onCancel={logout}
      onIdentified={(identity) => setAuth((current) => ({ ...current, identified: true, identity }))} />;
  }

  if (auth.role === 'franchise' && !context) {
    return <BrandSelector rows={all} onSelect={selectFranchiseContext} />;
  }

  const activeBrand = context?.brandId ? brandById(context.brandId) : null;
  const themeBrand = activeBrand || (isAdmin && scopeBrand !== 'all' ? brandById(scopeBrand) : null);
  // "Dados até" (rodapé da sidebar) tem que mostrar a última carga REAL
  // (data+turno), não o filtro que o usuário tem selecionado na tela — senão
  // clicar em "Almoço" faz o indicador dizer "Dados até Almoço" mesmo já
  // existindo uma carga de Jantar mais recente. Ver latestFullLoad acima.
  // Distinto de "Sincronizado às" (dataUploadedAt), que é só a hora em que o
  // dashboard buscou este snapshot — não o período real dos dados.
  const lastLoadDate = latestFullLoad?.date || lastDate;
  const lastLoadShift = latestFullLoad?.shift || defaultShift;

  return (
    <div className="app-shell has-sidebar" style={brandThemeVars(themeBrand)}>
      <PortalHeader tab={tab} onTabChange={setTab} all={pageRows} lastDate={lastLoadDate} brand={activeBrand}
        shift={lastLoadShift} syncing={syncing} context={context} role={auth.role}
        roleLabel={auth.v2 ? ROLE_LABELS[v2Me?.user?.role] : undefined}
        extraTabs={auth.v2 && v2Me?.canManageUsers ? [{ id: 'users', label: 'Usuários e Acessos', icon: 'access' }] : []}
        syncedAt={dataUploadedAt} syncTrigger={syncTrigger} onTriggerSync={handleTriggerSync}
        onChangeContext={isAdmin ? null : () => { setContext(null); setTab('dash'); }} onLogout={logout} />

      <div className="app-content">
        {all.length > 0 && !NON_ANALYSIS_TABS.includes(tab) && (
          <AnalysisFilters
            dates={sortedDates}
            value={{
              preset: filters.preset,
              customFrom: filters.customFrom,
              customTo: filters.customTo,
              shift: filters.shift,
            }}
            onChange={(next) => setFilters((current) => ({ ...current, ...next }))}
            dataShift={metadata.dataShift}
            loading={catalogLoading}
          />
        )}
        {all.length > 0 && isAdmin && !NON_ANALYSIS_TABS.includes(tab) && (
          <BrandScopeBar
            value={scopeBrand}
            stores={brandStores}
            onChange={(brandId) => setFilters((current) => ({ ...current, brandId }))}
          />
        )}
        {all.length > 0 && !NON_ANALYSIS_TABS.includes(tab) && !shiftHasNetworkData && (
          <div className="shift-data-notice">
            A carga geral deste XLSX foi exportada para {metadata.dataShift || 'outro turno'}.
            Para {effectiveShift}, este arquivo possui consolidado específico somente de Cannoli, Crostini e Palha na Forneria.
          </div>
        )}

        <ChunkErrorBoundary>
        <Suspense fallback={<main className="app-main"><PageSkeleton /></main>}>
        <main className="app-main">
          {tab === 'network' && isAdmin && <NetworkPage all={networkRows} financialRows={exactSnapshotDates.length ? draftedDetailRows : draftedProductRows} summary={networkSnapshot} />}
          {tab === 'dash' && !isAdmin && (
            <DashPage all={draftedDetailRows} today={pageRows} systemicRows={draftedDetailRows}
              lastDate={selectedDate} periodFrom={effectiveFrom} periodTo={effectiveTo}
              historical={!isLatestSingle || Boolean(detailReferenceDate)} />
          )}
          {tab === 'franch' && isAdmin && <FranchPage today={pageRows} detailRows={draftedDetailRows} historical={!isLatestSingle} />}
          {tab === 'items' && (isAdmin
            ? <ItemsOverviewPage rows={exactSnapshotDates.length ? draftedDetailRows : draftedProductRows} onSetDraft={setPriceDraft} onSavePrice={persistPrice}
                alertIgnores={alertIgnores.rules} ignoresLoading={alertIgnores.loading} ignoresError={alertIgnores.error} onCreateIgnore={alertIgnores.create} />
            : <FranchiseCatalogPage rows={draftedDetailRows} onSetDraft={setPriceDraft} onSavePrice={persistPrice}
                alertIgnores={alertIgnores.rules} ignoresError={alertIgnores.error} />)}
          {tab === 'cats' && <CatPage today={isAdmin && productRows.length ? draftedProductRows : draftedDetailRows} showFinancials={isAdmin}
            canManageIgnores={isAdmin} alertIgnores={alertIgnores.rules} ignoresLoading={alertIgnores.loading} ignoresError={alertIgnores.error}
            onCreateIgnore={isAdmin ? alertIgnores.create : undefined} />}
          {tab === 'rank' && <RankPage today={isAdmin ? networkRows : rankingRows} periodFrom={effectiveFrom} periodTo={effectiveTo}
            showFinancials={isAdmin} selectedStore={isAdmin ? '' : context?.store} />}
          {tab === 'forneria' && tabEnabled('forneria') && <ForneriaPage rows={exactSnapshotDates.length ? draftedDetailRows : draftedProductRows}
            summaryRows={!metadata.catalogCube?.records?.length && effectiveShift === 'Almoço' ? forneriaSummaries : []}
            showFinancials={isAdmin} />}
          {tab === 'revenue' && (isAdmin
            ? <PotentialPageV2 rows={potentialRows} shift={effectiveShift} isAdmin onSetDraft={setPriceDraft} />
            : <PotentialAccessGate><PotentialPageV2 rows={potentialRows} shift={effectiveShift} onSetDraft={setPriceDraft} /></PotentialAccessGate>)}
          {tab === 'alerts' && isAdmin && (
            <AlertsPage today={exactSnapshotDates.length ? draftedDetailRows : draftedProductRows}
              alertIgnores={alertIgnores.rules} ignoresLoading={alertIgnores.loading} ignoresError={alertIgnores.error}
              onCreateIgnore={alertIgnores.create} />
          )}
          {tab === 'alerts' && !isAdmin && (
            <FranchiseAlertsPage all={draftedDetailRows}
              alertIgnores={alertIgnores.rules} ignoresLoading={alertIgnores.loading} ignoresError={alertIgnores.error} />
          )}
          {tab === 'notify' && isAdmin && <AutomatedNotificationPage />}
          {tab === 'access' && isAdmin && (
            <ManagementPage alertIgnores={{
              rules: alertIgnores.rules, loading: alertIgnores.loading, error: alertIgnores.error,
              catalogOptions: alertIgnoreCatalogOptions, create: alertIgnores.create, restore: alertIgnores.restore,
            }} />
          )}
          {isIfoodTab(tab) && isAdmin && <IFoodWorkspace page={tab} onNavigate={setTab} canSeeTechnical />}
          {tab === 'users' && auth.v2 && v2Me?.canManageUsers && <UserManagementPage me={v2Me} />}
          {tab === 'feedback' && !isAdmin && <FranchiseFeedbackPage />}
          {tab === 'update' && isAdmin && (
            <AdminPage all={all} initialAuth
              onUpdate={(rows) => {
                setAll(rows);
                setFilters({ from: null, to: null, shift: null, brandId: 'all' });
              }}
              onClear={() => setAll([])} />
          )}
        </main>
        </Suspense>
        </ChunkErrorBoundary>
      </div>
    </div>
  );
}
