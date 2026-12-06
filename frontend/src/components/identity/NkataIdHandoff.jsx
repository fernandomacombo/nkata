import { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Clock3,
  ExternalLink,
  LoaderCircle,
  MessageCircle,
  MonitorSmartphone,
  QrCode,
  ShieldCheck,
  Smartphone,
} from "lucide-react";
import {
  canOpenNkataIdOnPhone,
  createNkataIdSession,
  fetchNkataIdSession,
  fetchMemberNkataIdSession,
  nkataIdCaptureUrl,
  nkataIdQrUrl,
} from "../../services/api.js";
import { createNkataIdStatusPoller } from "../../services/nkataIdRuntime.js";

export default function NkataIdHandoff({ email, age, member = false, value, onChange, error }) {
  const [accepted, setAccepted] = useState(Boolean(value?.token));
  const [loading, setLoading] = useState(false);
  const [localError, setLocalError] = useState("");
  const onChangeRef = useRef(onChange);
  const token = value?.token || "";
  const captureUrl = useMemo(() => (token ? nkataIdCaptureUrl(token) : ""), [token]);

  useEffect(() => {
    onChangeRef.current = onChange;
  }, [onChange]);

  useEffect(() => {
    if (!member) return undefined;
    const controller = new AbortController();
    fetchMemberNkataIdSession({ signal: controller.signal }).then((result) => {
      if (result && !controller.signal.aborted) {
        setAccepted(true);
        onChangeRef.current?.(result);
      }
    }).catch((requestError) => {
      if (!controller.signal.aborted) setLocalError(
        requestError.status === 429 ? "Aguarde alguns minutos e tente novamente." : requestError.message,
      );
    });
    return () => controller.abort();
  }, [member]);

  useEffect(() => {
    if (!token || value?.can_submit || value?.expired || value?.needs_capture_restart) return undefined;
    return createNkataIdStatusPoller({
      load: ({ signal }) => fetchNkataIdSession(token, { signal }),
      onStatus: (result) => {
        setLocalError("");
        onChangeRef.current?.(result);
      },
      onError: (requestError) => {
        setLocalError(
          Number(requestError?.status) === 429
            ? "A sincronização está a aguardar alguns segundos para continuar."
            : requestError.message || "Não foi possível atualizar o NKATA ID.",
        );
      },
    });
  }, [token, value?.can_submit, value?.expired, value?.needs_capture_restart]);

  const begin = async () => {
    if (!accepted || loading) return;
    if (!canOpenNkataIdOnPhone()) {
      setLocalError(
        "Este endereço ainda não está pronto para usar a câmara do telemóvel. "
        + "No desenvolvimento, execute o modo HTTPS e abra o endereço Network apresentado pelo Vite.",
      );
      return;
    }
    setLoading(true);
    setLocalError("");
    try {
      const result = await createNkataIdSession({ email, age, member });
      onChange?.(result);
    } catch (requestError) {
      setLocalError(requestError.status === 429
        ? "Aguarde alguns minutos antes de preparar outra sessão NKATA ID."
        : requestError.message || "Não foi possível iniciar o NKATA ID.");
    } finally {
      setLoading(false);
    }
  };

  if (!token) {
    return (
      <section className="nk-id-start">
        <span className="nk-id-mark"><ShieldCheck size={28} /></span>
        <small>NKATA ID</small>
        <h3>Mostra-nos que és tu!</h3>
        <p>
          Verifica o teu perfil gratuitamente com uma única selfie. Não precisas de apresentar documentos.
        </p>
        <div className="nk-id-start__checks">
          <span><CheckCircle2 size={17} /> Sem documentos de identificação</span>
          <span><CheckCircle2 size={17} /> Uma única selfie privada</span>
          <span><CheckCircle2 size={17} /> Análise pela equipa NKATA</span>
        </div>
        <label className="nk-id-consent">
          <input
            type="checkbox"
            checked={accepted}
            onChange={(event) => setAccepted(event.target.checked)}
          />
          <span>
            <strong>Autorizo a utilização privada da selfie para verificar o meu perfil.</strong>
            <small>A selfie é confidencial e não será publicada no perfil.</small>
          </span>
        </label>
        {(localError || error) && <div className="nk-id-error">{localError || error}</div>}
        <button
          type="button"
          className="nk-button nk-button--wine"
          onClick={begin}
          disabled={!accepted || loading}
        >
          {loading ? <LoaderCircle className="is-spinning" size={18} /> : <Smartphone size={18} />}
          {loading ? "A preparar…" : "Preparar NKATA ID"}
        </button>
      </section>
    );
  }

  if (value?.expired || value?.needs_capture_restart) {
    return (
      <section className="nk-id-start">
        <p>{value.needs_capture_restart ? "Faltam capturas obrigatórias. Continue para enviar as imagens em falta." : "A sessão expirou. Prepare uma nova ligação para continuar."}</p>
        <button type="button" className="nk-button nk-button--wine" onClick={begin} disabled={loading}>
          {loading ? "A preparar…" : "Continuar verificação"}
        </button>
        {localError && <div className="nk-id-error">{localError}</div>}
      </section>
    );
  }

  if (value?.can_submit || value?.status === "REJEITADA") {
    return (
      <section className="nk-id-complete">
        <span><CheckCircle2 size={34} /></span>
        <small>NKATA ID</small>
        <h3>{value.status === "REJEITADA" ? "Verificação recusada." : "Selfie enviada."}</h3>
        <p>
          {member
            ? (value.status === "REJEITADA"
              ? "Contacte a equipa NKATA para esclarecer a decisão."
              : "A equipa vai analisar a selfie. O chat ficará disponível após a aprovação, conforme o plano.")
            : value.automatically_approved
            ? "O perfil foi aprovado."
            : "A selfie foi enviada para análise pela equipa."}
        </p>
        <div>
          <strong>{value.status_label}</strong>
        </div>
      </section>
    );
  }

  const whatsappText = encodeURIComponent(
    `Continue a verificação NKATA ID neste endereço seguro: ${captureUrl}`,
  );
  const smsText = encodeURIComponent(`NKATA ID: ${captureUrl}`);

  return (
    <section className="nk-id-handoff">
      <header>
        <span><MonitorSmartphone size={25} /></span>
        <div>
          <small>NKATA ID</small>
          <h3>Continue no seu telemóvel.</h3>
          <p>{value?.status === "REPETIR"
            ? "A equipa solicitou uma nova selfie."
            : "Use a câmara frontal para capturar uma selfie."}</p>
        </div>
      </header>

      <div className="nk-id-handoff__grid">
        <div className="nk-id-qr">
          <img src={nkataIdQrUrl(token)} alt="Código QR seguro do NKATA ID" />
          <strong><QrCode size={16} /> Leia este código QR</strong>
          <small><Clock3 size={14} /> Sessão temporária e privada</small>
        </div>

        <div className="nk-id-handoff__instructions">
          <ol>
            <li><span>1</span> Abra a câmara do telemóvel.</li>
            <li><span>2</span> Leia o código QR.</li>
            <li><span>3</span> Capture uma selfie.</li>
          </ol>
          <div className="nk-id-share">
            <a href={`sms:?&body=${smsText}`}><MessageCircle size={16} /> Enviar por SMS</a>
            <a href={`https://wa.me/?text=${whatsappText}`} target="_blank" rel="noreferrer">
              <MessageCircle size={16} /> Enviar por WhatsApp
            </a>
          </div>
          <button type="button" onClick={() => window.open(captureUrl, "_blank", "noopener,noreferrer")}>
            <Smartphone size={17} /> Continuar neste dispositivo <ExternalLink size={14} />
          </button>
        </div>
      </div>

      <footer>
        <LoaderCircle size={17} className="is-spinning" />
        <span>
          <strong>{value.completed_captures?.length || 0} de 1 selfie recebida</strong>
          {value.current_label && <small>Próxima captura: {value.current_label}</small>}
          <small>Esta página será atualizada automaticamente.</small>
        </span>
      </footer>
      {localError && <div className="nk-id-error">{localError}</div>}
    </section>
  );
}
