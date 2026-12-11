import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Navigate } from "react-router-dom";
import {
  Bot,
  RefreshCw,
  RotateCcw,
  Send,
  Sparkles,
  Square,
} from "lucide-react";
import { aiApi, type AiProviderStatus } from "../../api/ai";
import { useAuth } from "../../contexts/AuthContext";

type MessageRole = "user" | "assistant";
type MessageStatus =
  | "draft"
  | "sending"
  | "processing"
  | "completed"
  | "failed"
  | "cancelled";

interface ChatMessage {
  id: string;
  role: MessageRole;
  content: string;
  status: MessageStatus;
  error?: string;
  provider?: string;
  model?: string;
  requestPrompt?: string;
}

interface StreamCompletion {
  provider: string;
  model: string;
}

const STATUS_LABELS: Record<MessageStatus, string> = {
  draft: "Brouillon",
  sending: "Envoi…",
  processing: "Traitement…",
  completed: "Terminé",
  failed: "Échec",
  cancelled: "Annulé",
};

function createId(): string {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
}

function transcriptPrompt(messages: ChatMessage[], currentPrompt: string): string {
  const completedMessages = messages.filter(
    (message) => message.status === "completed" && message.content.trim(),
  );
  if (completedMessages.length === 0) return currentPrompt;

  const transcript = completedMessages
    .map(
      (message) =>
        `${message.role === "user" ? "User" : "Assistant"}: ${message.content}`,
    )
    .join("\n\n");
  return `${transcript}\n\nUser: ${currentPrompt}`;
}

function parseFrame(frame: string): { event: string; data: string } | null {
  let event = "message";
  const data: string[] = [];
  for (const line of frame.split(/\r?\n/)) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  return data.length ? { event, data: data.join("\n") } : null;
}

async function consumeStream(
  response: Response,
  onDelta: (text: string) => void,
): Promise<StreamCompletion> {
  if (!response.body) throw new Error("Le flux de réponse est indisponible.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let completion: StreamCompletion | null = null;

  const handleFrame = (frame: string) => {
    const parsed = parseFrame(frame);
    if (!parsed) return;
    const data = JSON.parse(parsed.data) as Record<string, unknown>;
    if (parsed.event === "delta") {
      if (typeof data.text === "string") onDelta(data.text);
    } else if (parsed.event === "error") {
      throw new Error(
        typeof data.message === "string"
          ? data.message
          : "Le fournisseur IA a interrompu la réponse.",
      );
    } else if (parsed.event === "done") {
      completion = {
        provider: typeof data.provider === "string" ? data.provider : "",
        model: typeof data.model === "string" ? data.model : "",
      };
    }
  };

  try {
    while (!completion) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let separator = buffer.search(/\r?\n\r?\n/);
      while (separator >= 0) {
        const frame = buffer.slice(0, separator);
        const match = buffer.slice(separator).match(/^\r?\n\r?\n/);
        buffer = buffer.slice(separator + (match?.[0].length ?? 2));
        handleFrame(frame);
        if (completion) break;
        separator = buffer.search(/\r?\n\r?\n/);
      }
      if (done) {
        if (buffer.trim()) handleFrame(buffer);
        break;
      }
    }
  } finally {
    try {
      await reader.cancel();
    } catch {
      // The fetch may already have been aborted by the user.
    }
    reader.releaseLock();
  }

  if (!completion) {
    throw new Error("Le flux s’est terminé avant la fin de la réponse. Réessayez.");
  }
  return completion;
}

function statusStyle(status: MessageStatus): string {
  if (status === "failed") return "text-error-500";
  if (status === "completed") return "text-emerald-500";
  if (status === "cancelled") return "text-app-tertiary";
  return "text-primary-500";
}

export function AiCenterPage() {
  const { user } = useAuth();
  const [providers, setProviders] = useState<AiProviderStatus[]>([]);
  const [enabled, setEnabled] = useState(false);
  const [defaultProvider, setDefaultProvider] = useState("");
  const [provider, setProvider] = useState("");
  const [prompt, setPrompt] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortController = useRef<AbortController | null>(null);

  const loadProviders = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await aiApi.providers();
      setEnabled(result.enabled);
      setDefaultProvider(result.default_provider);
      setProviders(result.providers);
      setProvider((selected) => {
        if (selected) return selected;
        return result.providers.find((item) => item.id === result.default_provider)?.id ?? "";
      });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "AI Hub indisponible.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (user?.role === "super_admin") void loadProviders();
  }, [loadProviders, user?.role]);

  const updatePair = (
    userId: string,
    assistantId: string,
    update: (message: ChatMessage) => ChatMessage,
  ) => {
    setMessages((current) =>
      current.map((message) =>
        message.id === userId || message.id === assistantId
          ? update(message)
          : message,
      ),
    );
  };

  const runRequest = async (
    userId: string,
    assistantId: string,
    requestPrompt: string,
  ) => {
    const controller = new AbortController();
    abortController.current = controller;
    setGenerating(true);
    setError(null);

    updatePair(userId, assistantId, (message) => ({
      ...message,
      status: "sending",
      error: undefined,
      ...(message.role === "assistant" ? { content: "" } : {}),
    }));

    try {
      const response = await aiApi.stream(
        { prompt: requestPrompt, provider },
        controller.signal,
      );
      updatePair(userId, assistantId, (message) => ({
        ...message,
        status: message.role === "user" ? "completed" : "processing",
      }));

      let content = "";
      const completion = await consumeStream(response, (text) => {
        content += text;
        updatePair(userId, assistantId, (message) =>
          message.role === "assistant"
            ? { ...message, content, status: "processing" }
            : message,
        );
      });
      updatePair(userId, assistantId, (message) => ({
        ...message,
        status: "completed",
        ...(message.role === "assistant"
          ? { provider: completion.provider, model: completion.model }
          : {}),
      }));
    } catch (cause) {
      if (controller.signal.aborted) {
        updatePair(userId, assistantId, (message) => ({
          ...message,
          status: message.role === "assistant" ? "cancelled" : "completed",
        }));
      } else {
        const message =
          cause instanceof Error ? cause.message : "La génération IA a échoué.";
        updatePair(userId, assistantId, (item) => ({
          ...item,
          status: item.role === "assistant" ? "failed" : "completed",
          ...(item.role === "assistant" ? { error: message } : {}),
        }));
      }
    } finally {
      if (abortController.current === controller) {
        abortController.current = null;
        setGenerating(false);
      }
    }
  };

  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const currentPrompt = prompt.trim();
    if (!currentPrompt || !provider || generating) return;

    const userId = createId();
    const assistantId = createId();
    const requestPrompt = transcriptPrompt(messages, currentPrompt);
    setMessages((current) => [
      ...current,
      { id: userId, role: "user", content: currentPrompt, status: "sending" },
      {
        id: assistantId,
        role: "assistant",
        content: "",
        status: "sending",
        requestPrompt,
      },
    ]);
    setPrompt("");
    void runRequest(userId, assistantId, requestPrompt);
  };

  const cancel = () => abortController.current?.abort();

  const retry = (assistant: ChatMessage) => {
    const index = messages.findIndex((message) => message.id === assistant.id);
    const userMessage = messages[index - 1];
    if (
      userMessage?.role === "user" &&
      assistant.requestPrompt &&
      !generating
    ) {
      void runRequest(userMessage.id, assistant.id, assistant.requestPrompt);
    }
  };

  if (!user || user.role !== "super_admin") return <Navigate to="/" replace />;

  const selectedProvider = providers.find((item) => item.id === provider);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-primary-500/15 text-primary-500">
            <Sparkles className="h-5 w-5" aria-hidden="true" />
          </div>
          <div>
            <h1 className="text-2xl font-bold text-app-primary">PAJES AI Hub</h1>
            <p className="text-sm text-app-secondary">
              Assistant IA sécurisé — super administrateur
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => void loadProviders()}
          disabled={loading || generating}
          className="rounded-lg border border-app px-3 py-2 text-sm text-app-secondary hover:bg-app-tertiary disabled:opacity-50"
        >
          <RefreshCw className="mr-2 inline h-4 w-4" aria-hidden="true" />
          Actualiser les fournisseurs
        </button>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-xl border border-error-500/30 bg-error-500/10 px-4 py-3 text-sm text-error-500"
        >
          <p>{error}</p>
          <button
            type="button"
            onClick={() => void loadProviders()}
            className="mt-2 font-medium underline"
          >
            Réessayer
          </button>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-4">
        <section
          aria-labelledby="providers-heading"
          className="rounded-2xl border border-app bg-card p-4 lg:col-span-1"
        >
          <h2 id="providers-heading" className="mb-4 text-sm font-semibold text-app-primary">
            Fournisseurs IA
          </h2>
          {loading ? (
            <p className="text-sm text-app-tertiary" role="status">Chargement…</p>
          ) : (
            <div className="space-y-2">
              {providers.map((item) => (
                <button
                  type="button"
                  key={item.id}
                  onClick={() => setProvider(item.id)}
                  disabled={!item.available || generating}
                  aria-pressed={provider === item.id}
                  className={`w-full rounded-xl border px-3 py-3 text-left ${
                    provider === item.id
                      ? "border-primary-500/60 bg-primary-500/10"
                      : "border-app"
                  } disabled:cursor-not-allowed disabled:opacity-50`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium capitalize text-app-primary">
                      {item.id}
                    </span>
                    <span
                      className={`h-2 w-2 rounded-full ${
                        item.available ? "bg-emerald-400" : "bg-slate-500"
                      }`}
                      aria-label={item.available ? "Disponible" : "Indisponible"}
                    />
                  </div>
                  <p className="mt-1 text-xs text-app-tertiary">{item.default_model}</p>
                  {item.reason && <p className="mt-1 text-xs text-error-500">{item.reason}</p>}
                </button>
              ))}
            </div>
          )}
          <p className="mt-4 text-xs text-app-tertiary">
            Fournisseur par défaut:{" "}
            <span className="font-medium text-app-secondary">{defaultProvider || "—"}</span>
          </p>
          <p className="mt-2 text-xs text-app-tertiary">
            Le fournisseur choisi reste sélectionné. Aucun basculement automatique n’est effectué.
          </p>
        </section>

        <section
          aria-labelledby="assistant-heading"
          className="min-w-0 rounded-2xl border border-app bg-card p-4 lg:col-span-3"
        >
          <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-app-primary">
            <Bot className="h-4 w-4" aria-hidden="true" />
            <h2 id="assistant-heading">Assistant général</h2>
          </div>

          <div
            className="mb-4 flex min-h-40 max-h-[55vh] flex-col gap-3 overflow-y-auto rounded-xl border border-app bg-app p-3 sm:p-4"
            role="log"
            aria-label="Conversation avec PAJES AI Hub"
            aria-live="polite"
            aria-relevant="additions text"
          >
            {messages.length === 0 ? (
              <p className="m-auto max-w-md text-center text-sm text-app-tertiary">
                Vos messages et réponses apparaîtront ici. La conversation reste dans cette page
                et n’est pas enregistrée par le serveur.
              </p>
            ) : (
              messages.map((message) => (
                <article
                  key={message.id}
                  className={`max-w-[95%] rounded-xl px-3 py-3 sm:max-w-[85%] ${
                    message.role === "user"
                      ? "self-end bg-primary-600 text-white"
                      : "self-start border border-app bg-card text-app-primary"
                  }`}
                >
                  <div className="mb-1 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                    <span className="text-xs font-semibold">
                      {message.role === "user" ? "Vous" : "PAJES AI"}
                    </span>
                    <span className={`text-xs ${message.role === "user" ? "text-white/80" : statusStyle(message.status)}`}>
                      {STATUS_LABELS[message.status]}
                    </span>
                  </div>
                  {message.content && (
                    <p className="whitespace-pre-wrap break-words text-sm leading-6">
                      {message.content}
                    </p>
                  )}
                  {message.provider && (
                    <p className="mt-2 text-xs text-app-tertiary">
                      {message.provider} · {message.model}
                    </p>
                  )}
                  {message.error && (
                    <div className="mt-2 text-sm text-error-500">
                      <p role="alert">{message.error}</p>
                      <button
                        type="button"
                        onClick={() => retry(message)}
                        disabled={generating}
                        className="mt-2 inline-flex items-center gap-1 font-medium underline disabled:opacity-50"
                      >
                        <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                        Réessayer
                      </button>
                    </div>
                  )}
                  {message.role === "assistant" &&
                    message.status === "cancelled" &&
                    message.requestPrompt && (
                      <button
                        type="button"
                        onClick={() => retry(message)}
                        disabled={generating}
                        className="mt-2 inline-flex items-center gap-1 text-sm font-medium underline disabled:opacity-50"
                      >
                        <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                        Relancer la réponse
                      </button>
                    )}
                </article>
              ))
            )}
          </div>

          <form onSubmit={send} className="space-y-3">
            <label htmlFor="ai-prompt" className="sr-only">
              Votre question
            </label>
            <textarea
              id="ai-prompt"
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              placeholder="Posez une question sur PAJES…"
              maxLength={20000}
              disabled={!enabled || !selectedProvider?.available}
              className="min-h-28 w-full resize-y rounded-xl border border-app bg-app px-4 py-3 text-sm text-app-primary outline-none focus:border-primary-500 disabled:opacity-60"
            />
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="text-xs text-app-tertiary" aria-live="polite">
                {!enabled
                  ? "IA désactivée côté serveur"
                  : selectedProvider?.available
                    ? `Fournisseur sélectionné: ${selectedProvider.id}`
                    : "Choisissez manuellement un fournisseur disponible"}
                {prompt.trim() && (
                  <span className="ml-2 text-primary-500">
                    · Brouillon ({prompt.trim().length} caractères)
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                {generating && (
                  <button
                    type="button"
                    onClick={cancel}
                    className="inline-flex items-center gap-2 rounded-xl border border-app px-4 py-2.5 text-sm font-medium text-app-primary hover:bg-app-tertiary"
                  >
                    <Square className="h-4 w-4" aria-hidden="true" />
                    Annuler
                  </button>
                )}
                <button
                  type="submit"
                  disabled={
                    !enabled ||
                    generating ||
                    !prompt.trim() ||
                    !selectedProvider?.available
                  }
                  className="inline-flex items-center gap-2 rounded-xl bg-primary-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-primary-500 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Send className="h-4 w-4" aria-hidden="true" />
                  {generating ? "Envoi…" : "Envoyer"}
                </button>
              </div>
            </div>
          </form>
        </section>
      </div>
    </div>
  );
}
