// Páginas da "Gestão iFood (API)". Uma fonte só para o menu lateral, o roteamento do App e os títulos das páginas.
export const IFOOD_PAGES = [
  { id: 'ifood-menu', label: 'Cardápio', icon: 'cat', title: 'Cardápio',
    blurb: 'Categorias, produtos, adicionais e preços como estão no iFood agora. Consulta; criação e edição só onde autorizadas.' },
  { id: 'ifood-avail', label: 'Disponibilidade', icon: 'item', title: 'Disponibilidade',
    blurb: 'Produtos disponíveis e indisponíveis. Pause e reative direto na lista; o portal confere no iFood e informa o resultado real.' },
  { id: 'ifood-store', label: 'Gestão da Loja', icon: 'store', title: 'Gestão da Loja',
    blurb: 'Situação operacional, horários de funcionamento e interrupções da loja.' },
  { id: 'ifood-integ', label: 'Integrações', icon: 'network', title: 'Integrações',
    blurb: 'Conexão, autenticação, travas de segurança e diagnósticos técnicos da API oficial do iFood.' },
  { id: 'ifood-homolog', label: 'Homologação iFood', icon: 'access', title: 'Homologação iFood',
    blurb: 'Cenários obrigatórios, formulários de teste, evidências, auditoria e detalhes técnicos. Exclusivo de administradores autorizados.' },
];

export const IFOOD_TAB_IDS = IFOOD_PAGES.map((page) => page.id);
export const isIfoodTab = (tab) => IFOOD_TAB_IDS.includes(tab);
export const ifoodPage = (tab) => IFOOD_PAGES.find((page) => page.id === tab) || IFOOD_PAGES[0];
