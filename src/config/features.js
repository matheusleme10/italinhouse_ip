// Chaves de funcionalidade (feature flags) do portal. Ligar/desligar NÃO apaga dados nem código: apenas esconde a entrada no menu e a
// rota. Padrão: tudo ligado (nenhuma mudança de comportamento). Configuração por variável de ambiente de build, portátil para AWS:
//   VITE_FEATURE_FORNERIA=false   → oculta a página Forneria (os dados continuam sendo coletados e processados normalmente)

const OFF = /^(0|false|no|off|nao|não|desligado)$/i;
const ON = /^(1|true|yes|on|sim|ligado)$/i;

export function parseFlag(value, fallback = true) {
  if (value === undefined || value === null || String(value).trim() === '') return fallback;
  const text = String(value).trim();
  if (OFF.test(text)) return false;
  if (ON.test(text)) return true;
  return fallback;                                            // valor irreconhecível nunca desliga nada por engano
}

export function readFeatures(env = {}) {
  return Object.freeze({ forneria: parseFlag(env.VITE_FEATURE_FORNERIA, true) });
}

const buildEnv = (typeof import.meta !== 'undefined' && import.meta.env) || {};
export const FEATURES = readFeatures(buildEnv);

// Aba → funcionalidade que a controla. Abas fora da tabela estão sempre disponíveis.
export const TAB_FEATURE = Object.freeze({ forneria: 'forneria' });

export function featureEnabled(name, features = FEATURES) {
  return features[name] !== false;
}

export function tabEnabled(tabId, features = FEATURES) {
  const feature = TAB_FEATURE[tabId];
  return !feature || featureEnabled(feature, features);
}
