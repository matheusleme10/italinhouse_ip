// Registro de operações da sessão (evidências de homologação): uma lista compartilhada entre o painel de Homologação e as telas
// operacionais (Disponibilidade), para que NENHUMA escrita deixe de entrar no arquivo de evidências. Fica só na memória da aba;
// a auditoria permanente é a do servidor (`ifood-audit/…`). Nunca guarda token nem credencial.
const MAX = 300;
const listeners = new Set();
let entries = [];

const emit = () => listeners.forEach((listener) => listener());

export const oplog = {
  list: () => entries,
  add(entry) {
    entries = [entry, ...entries].slice(0, MAX);
    emit();
    return entry;
  },
  clear() {
    entries = [];
    emit();
  },
  subscribe(listener) {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
};
