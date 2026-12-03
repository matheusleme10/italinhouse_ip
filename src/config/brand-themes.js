// Fonte ÚNICA da identidade visual por marca: nome, cores, marca gráfica (logo) e descrição do contexto.
// Os componentes não comparam IDs de marca nem espalham cores: recebem um tema (getBrandTheme) e aplicam as variáveis CSS
// geradas por brandThemeVars (--portal-accent*, --brand-mark-*). Acrescentar uma marca = uma entrada em BRAND_THEMES.
//
// Logos: o repositório só tem a identidade do Ital in House (monograma "IH"). Para as demais marcas a marca gráfica é um monograma
// na cor oficial. Quando houver arquivo oficial, basta publicá-lo em public/brands/<id>.png (ou .svg) e preencher `mark.logo`.

export const DEFAULT_BRAND_ID = 'ital';

// Escurece/clareia um hex (#RRGGBB) misturando com preto (amount < 0) ou branco (amount > 0). Usado para derivar o tom "forte".
export function shade(hex, amount) {
  const match = /^#?([0-9a-f]{6})$/i.exec(String(hex || '').trim());
  if (!match) return hex;
  const value = parseInt(match[1], 16);
  const target = amount < 0 ? 0 : 255;
  const mix = (channel) => Math.round(channel + (target - channel) * Math.abs(amount));
  const [r, g, b] = [(value >> 16) & 255, (value >> 8) & 255, value & 255].map(mix);
  return `#${[r, g, b].map((c) => c.toString(16).padStart(2, '0')).join('').toUpperCase()}`;
}

const define = (theme) => Object.freeze({
  ...theme,
  strong: shade(theme.color, -0.22),
  contrast: '#FFFFFF',
  mark: Object.freeze({ logo: null, ...theme.mark }),
});

export const BRAND_THEMES = Object.freeze([
  define({
    id: 'ital', name: 'Ital in House', short: 'Ital', description: 'A maior rede da casa, agora em tempo real.',
    color: '#C8102E', soft: '#FFF0F2', match: ['italin house', 'ital in house'],
    mark: { text: 'IH', gradient: false },                    // identidade atual do portal: mantém o monograma vermelho existente
  }),
  define({
    id: 'caipira', name: 'Fast Food Caipira', short: 'Caipira', description: 'Sabor de casa, operação afiada.',
    color: '#E76F19', soft: '#FFF3E8', match: ['caipira', 'boiadeir'], mark: { text: 'FC', gradient: true },
  }),
  define({
    id: 'city', name: 'City Burger', short: 'City', description: 'Burgers urbanos, dados no ponto.',
    color: '#1769E0', soft: '#EAF2FF', match: ['city', 'burger'], mark: { text: 'CB', gradient: true },
  }),
  define({
    id: 'green', name: 'Green', short: 'Green', description: 'Leve, fresco e sempre disponível.',
    color: '#16845B', soft: '#E9F8F1', match: ['green', 'salad', 'salada'], mark: { text: 'G', gradient: true },
  }),
]);

export function getBrandTheme(id) {
  return BRAND_THEMES.find((theme) => theme.id === id) || BRAND_THEMES.find((theme) => theme.id === DEFAULT_BRAND_ID);
}

// Variáveis CSS do tema. Sem marca ativa devolve `undefined` (o portal mantém o visual padrão, sem nenhum estilo inline).
export function brandThemeVars(theme) {
  if (!theme) return undefined;
  const vars = {
    '--portal-accent': theme.color,
    '--portal-accent-soft': theme.soft,
    '--portal-accent-strong': theme.strong,
    '--portal-accent-contrast': theme.contrast,
  };
  if (theme.mark?.gradient) { vars['--brand-mark-from'] = theme.color; vars['--brand-mark-to'] = theme.strong; }
  return vars;
}

// Contexto exibido no topo do menu: nome da marca e a unidade selecionada (ou o nome do portal quando não há unidade).
export function brandLockup(theme, store = '') {
  if (!theme) return { title: 'Operação', subtitle: 'Portal de Itens Pausados x Ativos', mark: { text: 'IH', logo: null, gradient: false }, themed: false };
  return { title: theme.name, subtitle: store || 'Portal de Itens Pausados x Ativos', mark: theme.mark, themed: true };
}
