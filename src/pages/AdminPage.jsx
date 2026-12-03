import { useState, useRef, useEffect, useCallback } from 'react';
import html2canvas from 'html2canvas';
import { C } from '../constants.js';
import { Card } from '../components/ui/Card.jsx';
import { Kpi } from '../components/ui/Kpi.jsx';
import { Ic } from '../components/ui/Icon.jsx';
import { PageHeader } from '../components/ui/PageHeader.jsx';
import { sha256 } from '../utils/security.js';
import { parseCSV, parseXLSX, priceKey } from '../utils/parser.js';
import { parsePivotCatalog } from '../utils/pivot-cache.js';
import { mergeRows } from '../utils/merge.js';
import { getLastDate } from '../utils/date.js';
import { brl } from '../utils/format.js';
import { saveDataRemote, clearDataRemote } from '../utils/remote-storage.js';

// Segurança: máximo de tentativas antes do bloqueio temporário
const MAX_ATTEMPTS = 5;
const LOCKOUT_MS = 30_000; // 30 segundos
// Segurança: timeout de sessão por inatividade (30 minutos)
const SESSION_TIMEOUT_MS = 30 * 60 * 1000;

function Empty() {
  return (
    <div style={{ textAlign: 'center', padding: '60px 20px', color: C.muted }}>
      <Ic n="upload" s={48} c={C.border} />
      <div style={{ marginTop: 14, fontWeight: 600, fontSize: 15 }}>
        Nenhum dado carregado
      </div>
      <div style={{ fontSize: 13, marginTop: 6 }}>
        Vá para Admin e importe seu arquivo CSV ou XLSX
      </div>
    </div>
  );
}

function FeedbackSheetLink() {
  const [url, setUrl] = useState('');
  const [envConfigured, setEnvConfigured] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState('');

  useEffect(() => {
    (async () => {
      try {
        const response = await fetch('/api/feedback/settings', { credentials: 'same-origin', cache: 'no-store' });
        if (!response.ok) return;
        const data = await response.json();
        setUrl(data.sheetCsvUrl || '');
        setEnvConfigured(Boolean(data.envConfigured));
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  async function save() {
    setSaving(true);
    setFeedback('');
    try {
      const response = await fetch('/api/feedback/settings', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sheetCsvUrl: url.trim() }),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.detail || 'Falha ao salvar o link.');
      setUrl(result.sheetCsvUrl || '');
      setFeedback('Link salvo! A aba de Feedbacks recebidos já vai usar ele.');
    } catch (error) {
      setFeedback(error.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card>
      <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 6, display: 'flex', alignItems: 'center', gap: 8 }}>
        <Ic n="alert" s={15} c={C.red} /> Planilha de Feedbacks
      </div>
      <p style={{ fontSize: 12, color: C.muted, marginTop: 0, marginBottom: 11 }}>
        Cole o link de exportação CSV da planilha de respostas do formulário (link com <code>/export?format=csv&amp;gid=...</code>
        {' '}ou publicado via Arquivo → Compartilhar → Publicar na web). Isso alimenta a aba "Feedbacks recebidos" em Gestão.
        {envConfigured && ' Uma variável de ambiente já está configurada na Vercel e tem prioridade sobre este campo.'}
      </p>
      {loading ? (
        <div style={{ fontSize: 12, color: C.muted }}>Carregando…</div>
      ) : (
        <div style={{ display: 'flex', gap: 9, flexWrap: 'wrap' }}>
          <input
            className="ui-input"
            value={url}
            onChange={(event) => setUrl(event.target.value)}
            placeholder="https://docs.google.com/spreadsheets/d/.../export?format=csv&gid=..."
            style={{ flex: 1, minWidth: 260 }}
          />
          <button
            type="button"
            className="ui-btn ui-btn-primary"
            onClick={save}
            disabled={saving}
          >
            {saving ? 'Salvando…' : 'Salvar link'}
          </button>
        </div>
      )}
      {feedback && (
        <div style={{ marginTop: 9, fontSize: 12, fontWeight: 600, color: feedback.startsWith('Link salvo') ? C.green : C.red }}>
          {feedback}
        </div>
      )}
    </Card>
  );
}

export function AdminPage({ all, onUpdate, correctHash, onClear, initialAuth = false }) {
  const [auth, setAuth] = useState(initialAuth);
  const [pwd, setPwd] = useState('');
  const [showPwd, setShowPwd] = useState(false);
  const [err, setErr] = useState('');
  const [drag, setDrag] = useState(false);
  const [prev, setPrev] = useState(null);
  const [fname, setFname] = useState('');
  const [loading, setLoading] = useState(false);
  const [saved, setSaved] = useState(false);
  const [parseErr, setParseErr] = useState('');
  const [confirmClear, setConfirmClear] = useState(false);
  const [replaceAll, setReplaceAll] = useState(false);
  // Upload remoto
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [uploadErr, setUploadErr] = useState('');
  // Rate limiting
  const [attempts, setAttempts] = useState(0);
  const [lockedUntil, setLockedUntil] = useState(0);
  const [lockCountdown, setLockCountdown] = useState(0);
  // Session timeout
  const sessionTimerRef = useRef(null);
  const fileRef = useRef();

  // Atualiza o contador de bloqueio a cada segundo
  useEffect(() => {
    if (lockedUntil <= 0) return;
    const interval = setInterval(() => {
      const remaining = Math.ceil((lockedUntil - Date.now()) / 1000);
      if (remaining <= 0) {
        setLockedUntil(0);
        setLockCountdown(0);
        setAttempts(0);
        clearInterval(interval);
      } else {
        setLockCountdown(remaining);
      }
    }, 500);
    return () => clearInterval(interval);
  }, [lockedUntil]);

  // Timeout de sessão: desloga após SESSION_TIMEOUT_MS de inatividade
  const resetSessionTimer = useCallback(() => {
    if (sessionTimerRef.current) clearTimeout(sessionTimerRef.current);
    sessionTimerRef.current = setTimeout(() => {
      setAuth(false);
      setPwd('');
      setErr('Sessão expirada por inatividade.');
    }, SESSION_TIMEOUT_MS);
  }, []);

  useEffect(() => {
    if (!auth) return;
    resetSessionTimer();
    const events = ['mousedown', 'keydown', 'touchstart', 'scroll'];
    events.forEach((e) => window.addEventListener(e, resetSessionTimer));
    return () => {
      if (sessionTimerRef.current) clearTimeout(sessionTimerRef.current);
      events.forEach((e) => window.removeEventListener(e, resetSessionTimer));
    };
  }, [auth, resetSessionTimer]);

  async function login() {
    // Verifica bloqueio por tentativas excessivas
    if (Date.now() < lockedUntil) return;

    if (!correctHash) {
      setErr('Acesso Admin não configurado no servidor.');
      return;
    }

    const h = await sha256(pwd.trim());
    if (h === correctHash) {
      setAuth(true);
      setErr('');
      setAttempts(0);
    } else {
      const newAttempts = attempts + 1;
      setAttempts(newAttempts);
      if (newAttempts >= MAX_ATTEMPTS) {
        const until = Date.now() + LOCKOUT_MS;
        setLockedUntil(until);
        setLockCountdown(Math.ceil(LOCKOUT_MS / 1000));
        setErr(`Muitas tentativas. Aguarde ${Math.ceil(LOCKOUT_MS / 1000)}s.`);
      } else {
        setErr(`Senha incorreta. Tentativas restantes: ${MAX_ATTEMPTS - newAttempts}`);
      }
    }
  }

  function handleFile(file) {
    if (!file) return;
    const ext = file.name.split('.').pop().toLowerCase();
    if (!['csv', 'xlsx', 'xls'].includes(ext)) {
      setParseErr('Formato inválido. Use CSV ou XLSX.');
      return;
    }
    if (file.size > 200 * 1024 * 1024) {
      setParseErr('Arquivo muito grande. Máximo 200MB.');
      return;
    }
    setLoading(true);
    setParseErr('');
    setPrev(null);
    setFname(file.name);

    if (ext === 'csv') {
      const rd = new FileReader();
      rd.onload = (e) => {
        try {
          const rows = parseCSV(e.target.result);
          if (!rows.length) throw new Error('Nenhuma linha válida');
          setPrev(rows);
          setLoading(false);
        } catch (ex) {
          setParseErr(ex.message);
          setLoading(false);
        }
      };
      rd.readAsText(file, 'UTF-8');
    } else {
      const rd = new FileReader();
      rd.onload = async (e) => {
        try {
          const rows = parseXLSX(e.target.result);
          if (!rows.length) throw new Error('Nenhuma linha válida');
          const metadata = rows.find((row) => row.networkHistory || row.catalogRows) || rows[0];
          const allowedDates = (metadata.networkHistory || []).map((entry) => entry.date);
          const pivot = await parsePivotCatalog(e.target.result, allowedDates);
          if (pivot?.totalRecords) {
            // O cache de PivotTable às vezes vem com preço zerado para itens
            // pausados (a tabela de origem do Excel parece só gravar o preço
            // enquanto o item está ativo). A aba "produtos pausados" tem o
            // preço correto desses itens — completamos aqui, sem sobrescrever
            // nenhum preço que o cache já trouxe preenchido.
            const priceLookup = metadata.catalogPriceLookup || {};
            if (Object.keys(priceLookup).length) {
              pivot.catalogCube.records = pivot.catalogCube.records.map((record) => {
                const [storeIndex, itemIndex, categoryIndex, dateIndex, shiftIndex, paused, price] = record;
                if (price > 0) return record;
                const itemName = pivot.catalogCube.items[itemIndex];
                const fallback = priceLookup[priceKey(itemName)];
                if (!(fallback > 0)) return record;
                return [storeIndex, itemIndex, categoryIndex, dateIndex, shiftIndex, paused, fallback];
              });
            }
            metadata.catalogCube = pivot.catalogCube;
            metadata.networkHistory = pivot.networkHistory;
            metadata.unitHistory = pivot.unitHistory;
          }
          delete metadata.catalogPriceLookup;
          setPrev(rows);
          setLoading(false);
        } catch (ex) {
          setParseErr(ex.message);
          setLoading(false);
        }
      };
      rd.readAsArrayBuffer(file);
    }
  }

  async function applyData() {
    if (!prev) return;
    // Mescla com o histórico existente (por padrão) em vez de substituí-lo,
    // para permitir acumular vários dias de importações ao longo do tempo.
    const merged = replaceAll ? prev : mergeRows(all, prev);
    // 1. Salva localmente (imediato)
    onUpdate(merged);
    // 2. Sobe para a nuvem com progress bar
    setUploading(true);
    setUploadProgress(0);
    setUploadErr('');
    try {
      const result = await saveDataRemote(merged, setUploadProgress);
      setSaved(true);
      if (result?.notification?.status === 'error') {
        setUploadErr(`Dados publicados, mas o aviso falhou: ${result.notification.error}`);
      } else if (result?.notification?.status === 'sent') {
        setUploadErr(`Aviso enviado automaticamente para ${result.notification.emailCount || 0} e-mail(s) e ${result.notification.whatsappCount || 0} WhatsApp(s).`);
      }
      setTimeout(() => setSaved(false), 3000);
    } catch (e) {
      setUploadErr(`Dados salvos localmente, mas falhou na nuvem: ${e.message}`);
    } finally {
      setUploading(false);
    }
  }

  function exportPNG() {
    html2canvas(document.getElementById('root'), { scale: 2, useCORS: true }).then((canvas) => {
      const a = document.createElement('a');
      a.download = `ital-${new Date().toISOString().slice(0, 10)}.png`;
      a.href = canvas.toDataURL('image/png');
      a.click();
    });
  }

  async function doClear() {
    onClear();
    setConfirmClear(false);
    try {
      await clearDataRemote();
    } catch (e) {
      console.warn('Falha ao limpar dados remotos:', e.message);
    }
  }

  if (!auth)
    return (
      <div style={{ display: 'flex', justifyContent: 'center', marginTop: 60 }}>
        <Card style={{ width: 380, maxWidth: '100%', animation: err ? 'shake 0.4s ease' : 'fadeInUp 0.5s ease' }}>
          <div style={{ textAlign: 'center', marginBottom: 24 }}>
            <div
              style={{
                width: 56,
                height: 56,
                borderRadius: 16,
                background: 'linear-gradient(135deg, #FFF0F2 0%, #FDDDE2 100%)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                margin: '0 auto 14px',
                boxShadow: '0 4px 12px rgba(200,16,46,.1)',
              }}
            >
              <Ic n="lock" s={24} c={C.red} />
            </div>
            <div style={{ fontWeight: 900, fontSize: 19, letterSpacing: -0.3 }}>Acesso Administrativo</div>
            <div style={{ fontSize: 13, color: C.muted, marginTop: 5 }}>
              Área restrita · Ital In House
            </div>
          </div>
          <div style={{ position: 'relative', marginBottom: 10 }}>
            <input
              type={showPwd ? 'text' : 'password'}
              value={pwd}
              onChange={(e) => setPwd(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && login()}
              placeholder="Senha de acesso"
              style={{
                width: '100%',
                padding: '12px 42px 12px 16px',
                borderRadius: 12,
                border: `1.5px solid ${err ? C.red : C.border}`,
                fontSize: 14,
                outline: 'none',
                fontFamily: 'inherit',
                transition: 'border-color .2s, box-shadow .2s',
              }}
            />
            <button
              onClick={() => setShowPwd((v) => !v)}
              style={{
                position: 'absolute',
                right: 12,
                top: '50%',
                transform: 'translateY(-50%)',
                border: 'none',
                background: 'none',
                cursor: 'pointer',
                padding: 4,
                borderRadius: 6,
              }}
            >
              <Ic n="eye" s={15} c={C.muted} />
            </button>
          </div>
          {err && (
            <div style={{
              color: C.red,
              fontSize: 12,
              marginBottom: 12,
              fontWeight: 600,
              padding: '8px 12px',
              background: C.redL,
              borderRadius: 8,
              border: `1px solid ${C.redM}`,
            }}>
              {err}
            </div>
          )}
          <button
            onClick={login}
            disabled={Date.now() < lockedUntil}
            style={{
              width: '100%',
              padding: 13,
              borderRadius: 12,
              background: Date.now() < lockedUntil ? C.muted : 'linear-gradient(135deg, #C8102E 0%, #A00C24 100%)',
              color: 'white',
              border: 'none',
              fontWeight: 700,
              fontSize: 14,
              cursor: Date.now() < lockedUntil ? 'not-allowed' : 'pointer',
              fontFamily: 'inherit',
              boxShadow: Date.now() < lockedUntil ? 'none' : '0 4px 14px rgba(200,16,46,.25)',
              transition: 'all .2s ease',
              letterSpacing: 0.2,
            }}
          >
            {lockCountdown > 0 ? `Bloqueado por ${lockCountdown}s` : 'Entrar'}
          </button>
        </Card>
      </div>
    );

  const lastDate = getLastDate(all);
  const risco = all
    .filter((r) => r.status === 'Pausado' && r.precoNum > 0)
    .reduce((s, r) => s + r.precoNum, 0);

  return (
    <div className="network-page">
      <PageHeader
        eyebrow="ADMINISTRAÇÃO DE DADOS"
        title="Atualizar Dados"
        description="Importe planilhas CSV ou XLSX para atualizar a base na nuvem, configure a planilha de feedbacks ou exporte o painel."
      />
      <Card>
        <div className="ui-card-header">
          <h2 className="ui-card-title">
            <Ic n="upload" s={15} c={C.red} /> Importar Dados
          </h2>
        </div>
        {/* label envolve o input — funciona em todos os browsers mobile sem .click() */}
        <label
          htmlFor="file-upload-input"
          className={`admin-dropzone${drag ? ' is-drag' : ''}`}
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDrag(false);
            handleFile(e.dataTransfer.files[0]);
          }}
        >
          <Ic n="upload" s={26} c={drag ? 'var(--portal-accent)' : C.muted} />
          <div style={{ fontWeight: 600, color: C.text, fontSize: 14 }}>
            {loading ? 'Processando...' : fname || 'Clique ou arraste um arquivo para selecionar'}
          </div>
          <div style={{ fontSize: 12, color: C.muted }}>
            CSV ou XLSX · máx. 200MB
          </div>
          {/* Input visível mas invisível — mais compatível com iOS/Android */}
          <input
            id="file-upload-input"
            ref={fileRef}
            type="file"
            accept=".csv,text/csv,.xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,.xls,application/vnd.ms-excel"
            style={{ position: 'absolute', opacity: 0, width: 0, height: 0 }}
            onChange={(e) => { handleFile(e.target.files[0]); e.target.value = ''; }}
          />
        </label>
        {parseErr && (
          <div
            style={{
              display: 'flex',
              gap: 7,
              alignItems: 'center',
              padding: '9px 13px',
              background: C.redL,
              borderRadius: 10,
              marginBottom: 10,
            }}
          >
            <Ic n="alert" s={14} c={C.red} />
            <span style={{ fontSize: 13, color: C.red, fontWeight: 600 }}>{parseErr}</span>
          </div>
        )}
        {prev && (
          <div>
            <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 9 }}>
              {prev.length} registros no arquivo · último dia: {getLastDate(prev) || '?'}
              {!replaceAll && all.length > 0 && (
                <span style={{ color: C.muted, fontWeight: 500 }}>
                  {' '}· histórico após aplicar: {mergeRows(all, prev).length} registros
                </span>
              )}
            </div>
            <label
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 7,
                fontSize: 12,
                color: C.muted,
                marginBottom: 10,
                cursor: 'pointer',
              }}
            >
              <input
                type="checkbox"
                checked={replaceAll}
                onChange={(e) => setReplaceAll(e.target.checked)}
              />
              Substituir todo o histórico em vez de mesclar (apaga os outros dias já salvos)
            </label>
            <div style={{ overflowX: 'auto', borderRadius: 10, border: `1px solid ${C.border}`, marginBottom: 11 }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                <thead>
                  <tr style={{ background: C.bg }}>
                    {['Loja', 'Categoria', 'Item', 'Data', 'Status', 'Preço'].map((h) => (
                      <th key={h} style={{ padding: '7px 11px', textAlign: 'left', color: C.muted, fontWeight: 600, whiteSpace: 'nowrap' }}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {prev.slice(0, 6).map((r, i) => (
                    <tr key={i} style={{ borderTop: `1px solid ${C.border}` }}>
                      {[r.loja, r.categoria, r.item, r.dia, r.status, r.preco].map((v, j) => (
                        <td
                          key={j}
                          style={{
                            padding: '6px 11px',
                            maxWidth: 140,
                            whiteSpace: 'nowrap',
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            color: j === 4 ? (v === 'Pausado' ? C.red : C.green) : C.text,
                            fontWeight: j === 4 ? 700 : 400,
                          }}
                        >
                          {v || '—'}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div style={{ display: 'flex', gap: 9 }}>
              <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 6 }}>
                <button
                  onClick={applyData}
                  disabled={uploading}
                  style={{
                    width: '100%',
                    padding: 11,
                    borderRadius: 10,
                    background: saved ? C.green : uploading ? C.blue : C.red,
                    color: 'white',
                    border: 'none',
                    fontWeight: 700,
                    fontSize: 14,
                    cursor: uploading ? 'not-allowed' : 'pointer',
                    fontFamily: 'inherit',
                    transition: 'background .3s',
                  }}
                >
                  {saved ? '✓ Salvo na nuvem!' : uploading ? `Enviando… ${uploadProgress}%` : 'Aplicar e Salvar na Nuvem'}
                </button>
                {/* Barra de progresso do upload */}
                {uploading && (
                  <div style={{ height: 5, background: C.border, borderRadius: 99, overflow: 'hidden' }}>
                    <div style={{ height: '100%', width: `${uploadProgress}%`, background: C.blue, borderRadius: 99, transition: 'width .3s' }} />
                  </div>
                )}
                {uploadErr && (
                  <div style={{ fontSize: 11, color: C.amber, fontWeight: 600 }}>{uploadErr}</div>
                )}
              </div>
              <button
                onClick={() => {
                  setPrev(null);
                  setFname('');
                }}
                style={{
                  padding: '11px 14px',
                  borderRadius: 10,
                  background: C.bg,
                  color: C.muted,
                  border: `1px solid ${C.border}`,
                  fontWeight: 700,
                  fontSize: 13,
                  cursor: 'pointer',
                  fontFamily: 'inherit',
                }}
              >
                Cancelar
              </button>
            </div>
          </div>
        )}
      </Card>

      <Card>
        <div className="ui-card-header">
          <h2 className="ui-card-title">
            <Ic n="dash" s={15} c={C.red} /> Base Atual
          </h2>
        </div>
        <div className="network-kpis">
          <Kpi label="Registros" value={all.length.toLocaleString('pt-BR')} icon="item" accent={C.blue} accentBg={C.blueL} />
          <Kpi label="Último Dia" value={lastDate || '—'} icon="calendar" accent={C.purple} accentBg={C.purpleL} small />
          <Kpi label="Franquias" value={[...new Set(all.map((r) => r.loja))].length} icon="store" accent={C.amber} accentBg={C.amberL} />
          <Kpi label="Pausados" value={all.filter((r) => r.status === 'Pausado').length.toLocaleString('pt-BR')} icon="pause" accent={C.red} accentBg={C.redL} />
          <Kpi label="Receita em Risco" value={brl(risco)} icon="money" accent={C.orange} accentBg={C.orangeL} small />
        </div>
      </Card>

      <FeedbackSheetLink />

      <Card>
        <div className="ui-card-header">
          <h2 className="ui-card-title">
            <Ic n="photo" s={15} c={C.red} /> Exportar
          </h2>
        </div>
        <button type="button" className="ui-btn ui-btn-primary" onClick={exportPNG}>
          <Ic n="dl" s={14} c="currentColor" /> Exportar Dashboard como PNG
        </button>
      </Card>

      <Card style={{ borderColor: confirmClear ? C.redM : undefined }}>
        <div className="ui-card-header" style={{ marginBottom: 6 }}>
          <h2 className="ui-card-title">
            <Ic n="close" s={15} c={C.red} /> Limpar Histórico
          </h2>
        </div>
        <div style={{ fontSize: 12.5, color: C.muted, marginBottom: 12 }}>
          Remove todos os dados carregados do armazenamento local. O dashboard voltará ao estado vazio.
        </div>
        {!confirmClear ? (
          <button
            type="button"
            className="ui-btn ui-btn-danger"
            onClick={() => setConfirmClear(true)}
            disabled={all.length === 0}
          >
            {all.length === 0 ? 'Sem dados para limpar' : 'Limpar Histórico'}
          </button>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div className="ui-alert ui-alert-danger">
              <Ic n="alert" s={15} c="currentColor" />
              <span>Tem certeza? Esta ação não pode ser desfeita. Todos os dados serão apagados.</span>
            </div>
            <div style={{ display: 'flex', gap: 9 }}>
              <button type="button" className="ui-btn ui-btn-primary" style={{ flex: 1 }} onClick={doClear}>
                Sim, apagar tudo
              </button>
              <button type="button" className="ui-btn ui-btn-secondary" onClick={() => setConfirmClear(false)}>
                Cancelar
              </button>
            </div>
          </div>
        )}
      </Card>

      <Card style={{ background: C.blueL, border: `1px solid ${C.blueM}` }}>
        <div style={{ fontWeight: 700, fontSize: 12, marginBottom: 9, color: C.blue }}>
          Colunas CSV/XLSX aceitas
        </div>
        <div style={{ fontFamily: 'monospace', fontSize: 11, color: C.muted, lineHeight: 2 }}>
          lojasSimpleName · categoriesName · rowsName · data · status · priceValue
          <br />
          <b>Delimitadores:</b> vírgula (,) ou ponto-e-ví
rgula (;)
        </div>
      </Card>
    </div>
  );
}
