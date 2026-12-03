import { MerchantPanel } from '../IFoodOfficialPage.jsx';
import { IFoodHomologationPanel } from '../IFoodHomologationPanel.jsx';
import { useIFood } from './IFoodContext.js';

// Gestão da Loja: situação operacional (leitura) e, na mesma página, horários de funcionamento e interrupções (escrita travada para a
// loja de teste, com confirmação a cada operação — as mesmas rotas e travas do módulo Merchant da homologação).

export function IFoodStorePage() {
  const ws = useIFood();
  if (!ws.merchantId) return <p className="ifo-muted">Selecione uma unidade para ver a situação da loja.</p>;
  return (
    <>
      <div className="ifo-store-section-label">Situação operacional atual</div>
      {ws.overview ? <MerchantPanel overview={ws.overview} /> : <p className="ifo-muted">{ws.errors.overview ? '' : 'Consultando a situação da loja…'}</p>}
      {ws.status?.configured && ws.catalogs && (
        <>
          <div className="ifo-store-section-label">Configurações de horários e interrupções</div>
          <IFoodHomologationPanel embedded sections={['merchant']} title="Horários de funcionamento e interrupções" merchantId={ws.merchantId} merchantName={ws.selected?.name}
            catalogs={ws.catalogs} catalogId={ws.catalogId} snapshot={ws.snapshot} onReloadCatalog={() => ws.loadCatalog(ws.catalogId, true)} />
        </>
      )}
    </>
  );
}
