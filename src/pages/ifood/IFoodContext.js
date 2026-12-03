import { createContext, useContext } from 'react';

// Contexto compartilhado das páginas da Gestão iFood (separado do IFoodWorkspace para evitar importação circular).
export const IFoodContext = createContext(null);

export function useIFood() {
  const value = useContext(IFoodContext);
  if (!value) throw new Error('useIFood precisa estar dentro de <IFoodWorkspace>.');
  return value;
}
