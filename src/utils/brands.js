import { BRAND_THEMES, DEFAULT_BRAND_ID, getBrandTheme } from '../config/brand-themes.js';

// A lista de marcas (nome, cores, textos) vem da configuração central de temas: src/config/brand-themes.js.
export const BRANDS = BRAND_THEMES;

export function identifyBrand(storeName = '') {
  const name = String(storeName).toLocaleLowerCase('pt-BR');
  if (name.includes('city') || name.includes('burger')) return 'city';
  if (name.includes('green') || name.includes('salad') || name.includes('salada')) return 'green';
  if (name.includes('caipira') || name.includes('boiadeir')) return 'caipira';
  return DEFAULT_BRAND_ID;
}

export function brandById(id) {
  return getBrandTheme(id);
}
