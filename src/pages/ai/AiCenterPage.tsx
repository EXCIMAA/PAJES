import { useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { Bot, RefreshCw, Send, Sparkles } from "lucide-react";
import { aiApi, type AiProviderStatus } from "../../api/ai";
import { useAuth } from "../../contexts/AuthContext";

export function AiCenterPage() {
  const { user } = useAuth();
  const [providers, setProviders] = useState<AiProviderStatus[]>([]);
  const [enabled, setEnabled] = useState(false);
  const [defaultProvider, setDefaultProvider] = useState("");
  const [provider, setProvider] = useState("");
  const [prompt, setPrompt] = useState("");
  const [response, setResponse] = useState("");
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadProviders = async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await aiApi.providers();
      setEnabled(result.enabled);
      setDefaultProvider(result.default_provider);
      setProviders(result.providers);
      setProvider(
        result.providers.find((item) => item.id === result.default_provider)?.id ??
          result.providers.find((item) => item.available)?.id ??
          "",
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "AI Center unavailable.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (user?.role === "super_admin") void loadProviders();
  }, [user?.role]);

  const generate = async () => {
    if (!prompt.trim() || !provider) return;
    setGenerating(true);
    setError(null);
    setResponse("");
    try {
      const result = await aiApi.generate({ prompt, provider });
      setResponse(result.content);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "AI generation failed.");
    } finally {
      setGenerating(false);
    }
  };

  if (!user || user.role !== "super_admin") return <Navigate to="/" replace />;

  const selectedProvider = providers.find((item) => item.id === provider);

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-primary-500/15 text-primary-500">
              <Sparkles className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-2xl font-bold text-app-primary">PAJES AI Center</h1>
              <p className="text-sm text-app-secondary">Assistant IA sécurisé — super administrateur</p>
            </div>
          </div>
        </div>
        <button
          type="button"
          onClick={() => void loadProviders()}
          className="rounded-lg border border-app px-3 py-2 text-sm text-app-secondary hover:bg-app-tertiary"
        >
          <RefreshCw className="mr-2 inline h-4 w-4" />
          Actualiser
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-error-500/30 bg-error-500/10 px-4 py-3 text-sm text-error-500">
          {error}
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-4">
        <div className="rounded-2xl border border-app bg-card p-4 lg:col-span-1">
          <h2 className="mb-4 text-sm font-semibold text-app-primary">Fournisseurs IA</h2>
          {loading ? (
            <p className="text-sm text-app-tertiary">Chargement…</p>
          ) : (
            <div className="space-y-2">
              {providers.map((item) => (
                <button
                  type="button"
                  key={item.id}
                  onClick={() => setProvider(item.id)}
                  disabled={!item.available}
                  className={`w-full rounded-xl border px-3 py-3 text-left ${
                    provider === item.id
                      ? "border-primary-500/60 bg-primary-500/10"
                      : "border-app"
                  } disabled:cursor-not-allowed disabled:opacity-50`}
                >
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium capitalize text-app-primary">{item.id}</span>
                    <span className={`h-2 w-2 rounded-full ${item.available ? "bg-emerald-400" : "bg-slate-500"}`} />
                  </div>
                  <p className="mt-1 text-xs text-app-tertiary">{item.default_model}</p>
                  {item.reason && (
                    <p className="mt-1 text-xs text-error-500">{item.reason}</p>
                  )}
                </button>
              ))}
            </div>
          )}
          <p className="mt-4 text-xs text-app-tertiary">
            Fournisseur par défaut: <span className="font-medium text-app-secondary">{defaultProvider || "—"}</span>
          </p>
        </div>

        <div className="rounded-2xl border border-app bg-card p-4 lg:col-span-3">
          <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-app-primary">
            <Bot className="h-4 w-4" />
            Assistant général
          </div>
          <textarea
            value={prompt}
            onChange={(event) => setPrompt(event.target.value)}
            placeholder="Posez une question sur PAJES…"
            className="min-h-28 w-full resize-y rounded-xl border border-app bg-app px-4 py-3 text-sm text-app-primary outline-none focus:border-primary-500"
          />
          <div className="mt-3 flex items-center justify-between gap-3">
            <p className="text-xs text-app-tertiary">
              {!enabled
                ? "IA désactivée côté serveur"
                : selectedProvider?.available
                  ? `Provider actif: ${selectedProvider.id}`
                  : "Le fournisseur sélectionné n’est pas disponible"}
            </p>
            <button
              type="button"
              onClick={() => void generate()}
              disabled={!enabled || generating || !prompt.trim() || !selectedProvider?.available}
              className="inline-flex items-center gap-2 rounded-xl bg-primary-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-primary-500 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Send className="h-4 w-4" />
              {generating ? "Génération…" : "Envoyer"}
            </button>
          </div>

          {response && (
            <div className="mt-5 rounded-xl border border-app bg-app px-4 py-4">
              <p className="whitespace-pre-wrap text-sm leading-6 text-app-primary">{response}</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
