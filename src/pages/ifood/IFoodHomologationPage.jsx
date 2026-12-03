import { IFoodHomologationPanel } from '../IFoodHomologationPanel.jsx';
import { useIFood } from './IFoodContext.js';

// Homologação iFood: todos os cenários obrigatórios, formulários de teste, relógio, evidências, auditoria e respostas da API.
// Exclusivo de administradores (o App já restringe a rota; aqui a página também não renderiza nada sem a permissão técnica).

export function IFoodHomologationPage() {
  const ws = useIFood();
  if (!ws.canSeeTechnical) return <div className="identity-error" role="alert">A homologação do iFood é exclusiva de administradores autorizados.</div>;
  if (!ws.status?.configured) return <p className="ifo-muted">Configure as credenciais do iFood (página Integrações) para usar a homologação.</p>;
  if (!ws.merchantId || !ws.catalogs) return <p className="ifo-muted">{ws.errors.catalogs || 'Carregando a unidade e os catálogos…'}</p>;
  return (
    <IFoodHomologationPanel merchantId={ws.merchantId} merchantName={ws.selected?.name} catalogs={ws.catalogs} catalogId={ws.catalogId} snapshot={ws.snapshot}
      onReloadCatalog={() => ws.loadCatalog(ws.catalogId, true)} />
  );
}
