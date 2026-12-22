import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  AlertCircle,
  Bot,
  BrainCircuit,
  CheckCircle2,
  Loader2,
  RefreshCw,
  Send,
  Sparkles,
  UserRound,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { usePermission } from "../../hooks/usePermission";
import { ApiError } from "../../lib/api";
import {
  aiCenterApi,
  type AIAgent,
  type AIConversation,
  type AIModel,
  type AIProvider,
} from "../../api/aiCenter";

interface AICenterData {
  providers: AIProvider[];
  models: AIModel[];
  agents: AIAgent[];
}

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  provider?: string;
  model?: string;
}

const ACTIVE_CONVERSATION_KEY = "pajes_ai_active_conversation";

function getErrorMessage(error: unknown, notFoundMessage: string): string {
  if (error instanceof ApiError && error.status === 404) return notFoundMessage;
  return error instanceof Error ? error.message : String(error);
}

export default function AICenterPage() {
  const { t } = useTranslation();
  const { can } = usePermission();
  const canViewAICenter = can("ai_center", "view");
  const [data, setData] = useState<AICenterData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selectedAgent, setSelectedAgent] = useState("general");
  const [selectedProviderId, setSelectedProviderId] = useState("");
  const [selectedModel, setSelectedModel] = useState("");
  const [availableModels, setAvailableModels] = useState<string[]>([]);
  const [providerStatus, setProviderStatus] = useState("");
  const [checkingProvider, setCheckingProvider] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversations, setConversations] = useState<AIConversation[]>([]);
  const [conversationId, setConversationId] = useState("");
  const [loadingConversation, setLoadingConversation] = useState(false);
  const [chatLoading, setChatLoading] = useState(false);
  const [chatError, setChatError] = useState("");
  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ block: "end" });
  }, [messages, chatLoading]);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError("");

    try {
      const [providers, models, agents] = await Promise.all([
        aiCenterApi.getProviders(),
        aiCenterApi.getModels(),
        aiCenterApi.getAgents(),
      ]);
      setData({ providers, models, agents });
      setError("");
      const activeProviders = providers.filter((provider) => provider.is_active);
      setSelectedProviderId(
        activeProviders.find((provider) => provider.provider_type === "ollama")?.id ??
          activeProviders.find((provider) => provider.is_default)?.id ??
          activeProviders[0]?.id ??
          "",
      );
      setSelectedAgent((current) =>
        agents.some((agent) => agent.code === current && agent.is_active)
          ? current
          : agents.find((agent) => agent.is_active)?.code ?? "general",
      );
    } catch (loadFailure) {
      setError(getErrorMessage(loadFailure, t("aiCenter.backendNotFound")));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (canViewAICenter) {
      void loadData();
      void aiCenterApi
        .getConversations()
        .then(async (items) => {
          setConversations(items);
          const savedId = localStorage.getItem(ACTIVE_CONVERSATION_KEY);
          const selected =
            items.find((item) => item.id === savedId) ??
            items[0];
          if (!selected) return;
          const conversation = await aiCenterApi.getConversation(selected.id);
          setConversationId(conversation.id);
          localStorage.setItem(ACTIVE_CONVERSATION_KEY, conversation.id);
          setMessages(
            conversation.messages.map((message) => ({
              id: message.id,
              role: message.role,
              content: message.content,
              provider: message.provider ?? undefined,
              model: message.model_key ?? undefined,
            })),
          );
        })
        .catch(() => setConversations([]));
    }
  }, [canViewAICenter, loadData]);

  const openConversation = async (id: string) => {
    if (!id) {
      setConversationId("");
      setMessages([]);
      localStorage.removeItem(ACTIVE_CONVERSATION_KEY);
      return;
    }
    setLoadingConversation(true);
    setChatError("");
    try {
      const conversation = await aiCenterApi.getConversation(id);
      setConversationId(conversation.id);
      localStorage.setItem(ACTIVE_CONVERSATION_KEY, conversation.id);
      setMessages(
        conversation.messages.map((message) => ({
          id: message.id,
          role: message.role,
          content: message.content,
          provider: message.provider ?? undefined,
          model: message.model_key ?? undefined,
        })),
      );
    } catch (loadFailure) {
      if (loadFailure instanceof ApiError && loadFailure.status === 404) {
        localStorage.removeItem(ACTIVE_CONVERSATION_KEY);
      }
      setChatError(getErrorMessage(loadFailure, t("aiCenter.backendNotFound")));
    } finally {
      setLoadingConversation(false);
    }
  };

  useEffect(() => {
    const provider = data?.providers.find(
      (item) => item.id === selectedProviderId && item.is_active,
    );
    if (!data || !provider) {
      setAvailableModels([]);
      setSelectedModel("");
      setProviderStatus("");
      return;
    }

    let cancelled = false;
    const savedModels = data.models
      .filter((model) => model.provider_id === provider.id && model.is_active)
      .map((model) => model.model_key);

    setAvailableModels(savedModels);
    setSelectedModel(savedModels[0] ?? "");
    setProviderStatus("");
    setCheckingProvider(true);

    void aiCenterApi
      .testProvider(provider.id)
      .then((result) => {
        if (cancelled) return;
        setProviderStatus(result.detail);
        if (result.ok && result.models.length) {
          setAvailableModels(result.models);
          setSelectedModel((current) =>
            current && result.models.includes(current)
              ? current
              : result.models[0],
          );
        }
      })
      .catch((providerFailure: unknown) => {
        if (!cancelled) {
          setProviderStatus(
            getErrorMessage(providerFailure, t("aiCenter.backendNotFound")),
          );
        }
      })
      .finally(() => {
        if (!cancelled) setCheckingProvider(false);
      });

    return () => {
      cancelled = true;
    };
  }, [data, selectedProviderId, t]);

  const submitPrompt = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const text = prompt.trim();
    if (!text || chatLoading) return;
    if (!selectedProviderId || !selectedModel.trim()) {
      setChatError(t("aiCenter.chooseProviderAndModel"));
      return;
    }

    const provider = data?.providers.find(
      (item) => item.id === selectedProviderId,
    );
    setChatError("");
    setPrompt("");
    setMessages((current) => [
      ...current,
      { id: crypto.randomUUID(), role: "user", content: text },
    ]);
    setChatLoading(true);

    try {
      const history = messages
        .filter((message) => message.content.trim())
        .slice(-20)
        .map((message) => ({
          role: message.role,
          content: message.content,
        }));
      const response = await aiCenterApi.chat(
        selectedAgent,
        text,
        selectedProviderId,
        selectedModel.trim(),
        history,
        conversationId || undefined,
      );
      setConversationId(response.conversation_id);
      localStorage.setItem(ACTIVE_CONVERSATION_KEY, response.conversation_id);
      void aiCenterApi.getConversations().then(setConversations).catch(() => {});
      setMessages((current) => [
        ...current,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: response.text,
          provider: provider?.display_name ?? response.provider,
          model: response.model_key,
        },
      ]);
    } catch (chatFailure) {
      setChatError(getErrorMessage(chatFailure, t("aiCenter.backendNotFound")));
      void aiCenterApi
        .getConversations()
        .then(async (items) => {
          setConversations(items);
          const latest = items[0];
          if (!latest) return;
          const conversation = await aiCenterApi.getConversation(latest.id);
          setConversationId(conversation.id);
          setMessages(
            conversation.messages.map((message) => ({
              id: message.id,
              role: message.role,
              content: message.content,
              provider: message.provider ?? undefined,
              model: message.model_key ?? undefined,
            })),
          );
        })
        .catch(() => {});
    } finally {
      setChatLoading(false);
    }
  };

  if (!canViewAICenter) {
    return (
      <div className="page-container">
        <section className="rounded-2xl border border-app bg-app-secondary p-6">
          <div className="flex items-center gap-3 text-app-primary">
            <AlertCircle className="h-5 w-5 text-amber-500" />
            <h1 className="text-lg font-semibold">{t("aiCenter.noPermission")}</h1>
          </div>
        </section>
      </div>
    );
  }

  const activeAgents =
    data?.agents.filter((agent) => agent.is_active) ?? [];
  const activeProviders =
    data?.providers.filter((provider) => provider.is_active) ?? [];
  const providerOptions =
    (data?.providers ?? []).sort((a, b) => {
      const priority = (provider: AIProvider) =>
        provider.provider_type === "ollama" ? 0 : provider.is_default ? 1 : 2;
      return priority(a) - priority(b);
    });
  const currentProvider = activeProviders.find(
    (provider) => provider.id === selectedProviderId,
  );

  return (
    <div className="page-container">
      <header className="mb-5 flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="mb-2 flex items-center gap-2 text-sm font-medium text-primary-500">
            <BrainCircuit className="h-4 w-4" />
            {t("aiCenter.eyebrow")}
          </div>
          <h1 className="text-2xl font-bold text-app-primary">
            {t("aiCenter.title")}
          </h1>
          <p className="mt-1 text-sm text-app-secondary">
            {t("aiCenter.subtitle")}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={conversationId}
            onChange={(event) => void openConversation(event.target.value)}
            disabled={loadingConversation}
            aria-label="Past conversations"
            className="max-w-64 rounded-xl border border-app bg-app-secondary px-3 py-2 text-sm text-app-primary"
          >
            <option value="">New conversation</option>
            {conversations.map((conversation) => (
              <option key={conversation.id} value={conversation.id}>
                {conversation.title}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={() => {
              setConversationId("");
              setMessages([]);
              localStorage.removeItem(ACTIVE_CONVERSATION_KEY);
            }}
            className="rounded-xl border border-app bg-app-secondary px-3 py-2 text-sm font-medium text-app-primary"
          >
            New
          </button>
          {conversationId && (
            <button
              type="button"
              onClick={async () => {
                if (!window.confirm("Delete this conversation and all its messages?")) return;
                try {
                  await aiCenterApi.deleteConversation(conversationId);
                  localStorage.removeItem(ACTIVE_CONVERSATION_KEY);
                  setConversationId("");
                  setMessages([]);
                  const items = await aiCenterApi.getConversations();
                  setConversations(items);
                } catch (deleteFailure) {
                  setChatError(getErrorMessage(deleteFailure, t("aiCenter.backendNotFound")));
                }
              }}
              className="rounded-xl border border-rose-500/40 bg-app-secondary px-3 py-2 text-sm font-medium text-rose-600"
            >
              Delete
            </button>
          )}
          <button
            type="button"
            onClick={() => void loadData()}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-xl border border-app bg-app-secondary px-4 py-2 text-sm font-medium text-app-primary hover:bg-app-tertiary disabled:opacity-60"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
            {t("aiCenter.refresh")}
          </button>
        </div>
      </header>

      {error && (
        <div
          role="alert"
          className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-700 dark:text-rose-300"
        >
          <span>{error}</span>
          <button
            type="button"
            onClick={() => void loadData()}
            className="font-semibold underline"
          >
            {t("aiCenter.retry")}
          </button>
        </div>
      )}

      <section className="overflow-hidden rounded-2xl border border-app bg-app-secondary shadow-xl">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-app px-5 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-primary-500/10 text-primary-500">
              <Bot className="h-5 w-5" />
            </div>
            <div>
              <h2 className="font-semibold text-app-primary">
                {t("aiCenter.conversation")}
              </h2>
              <p className="text-xs text-app-secondary">
                {currentProvider?.display_name ?? t("aiCenter.selectProvider")}
                {selectedModel ? ` · ${selectedModel}` : ""}
              </p>
            </div>
          </div>
          {checkingProvider ? (
            <span className="inline-flex items-center gap-2 text-xs text-app-secondary">
              <Loader2 className="h-4 w-4 animate-spin" />
              {t("aiCenter.checkingProvider")}
            </span>
          ) : providerStatus ? (
            <span className="inline-flex items-center gap-1.5 text-xs text-app-secondary">
              {providerStatus === "connected" ? (
                <CheckCircle2 className="h-4 w-4 text-emerald-500" />
              ) : (
                <AlertCircle className="h-4 w-4 text-amber-500" />
              )}
              {providerStatus}
            </span>
          ) : null}
        </div>

        <div
          className="min-h-[320px] max-h-[55vh] space-y-5 overflow-y-auto bg-app-tertiary px-4 py-6 sm:px-6"
          aria-label={t("aiCenter.conversation")}
          aria-live="polite"
        >
          {messages.length === 0 && !chatLoading ? (
            <div className="flex min-h-[260px] flex-col items-center justify-center text-center">
              <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-primary-500/10 text-primary-500">
                <Sparkles className="h-7 w-7" />
              </div>
              <h3 className="font-semibold text-app-primary">
                {t("aiCenter.welcome")}
              </h3>
              <p className="mt-2 max-w-md text-sm text-app-secondary">
                {t("aiCenter.welcomeHint")}
              </p>
            </div>
          ) : (
            messages.map((message) => {
              const isUser = message.role === "user";
              return (
                <div
                  key={message.id}
                  className={`flex ${isUser ? "justify-end" : "justify-start"}`}
                >
                  <div
                    className={`flex max-w-[92%] items-end gap-2 sm:max-w-[78%] ${
                      isUser ? "flex-row-reverse" : ""
                    }`}
                  >
                    <div
                      className={`mb-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-full ${
                        isUser
                          ? "bg-primary-600 text-white"
                          : "bg-app-tertiary text-primary-500"
                      }`}
                    >
                      {isUser ? (
                        <UserRound className="h-4 w-4" />
                      ) : (
                        <Bot className="h-4 w-4" />
                      )}
                    </div>
                    <div
                      className={`rounded-2xl px-4 py-3 ${
                        isUser
                          ? "rounded-br-md bg-primary-600 text-white"
                          : "rounded-bl-md border border-app bg-app-secondary text-app-primary"
                      }`}
                    >
                      <p className="whitespace-pre-wrap break-words text-sm leading-6">
                        {message.content}
                      </p>
                      {!isUser && message.provider && (
                        <p className="mt-2 border-t border-app pt-2 text-xs text-app-tertiary">
                          {message.provider}
                          {message.model ? ` · ${message.model}` : ""}
                        </p>
                      )}
                    </div>
                  </div>
                </div>
              );
            })
          )}
          {chatLoading && (
            <div className="flex justify-start">
              <div className="flex items-center gap-2 rounded-2xl rounded-bl-md border border-app bg-app-secondary px-4 py-3 text-sm text-app-secondary">
                <Loader2 className="h-4 w-4 animate-spin" />
                {t("aiCenter.generating")}
              </div>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        <form onSubmit={submitPrompt} className="border-t border-app p-4 sm:p-5">
          <label htmlFor="ai-center-prompt" className="sr-only">
            {t("aiCenter.prompt")}
          </label>
          <textarea
            id="ai-center-prompt"
            value={prompt}
            onChange={(event) => setPrompt(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
            maxLength={32000}
            rows={3}
            required
            placeholder={t("aiCenter.promptPlaceholder")}
            className="w-full resize-y rounded-xl border border-app bg-app-tertiary px-4 py-3 text-sm text-app-primary placeholder:text-app-tertiary focus:border-primary-500 focus:outline-none focus:ring-2 focus:ring-primary-500/20"
          />

          <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(150px,0.8fr)_minmax(180px,1fr)_minmax(180px,1fr)_auto] lg:items-end">
            <label className="block">
              <span className="mb-1 block text-xs font-medium text-app-secondary">
                {t("aiCenter.agent")}
              </span>
              <select
                value={selectedAgent}
                onChange={(event) => setSelectedAgent(event.target.value)}
                disabled={!activeAgents.length}
                className="w-full rounded-lg border border-app bg-app-tertiary px-3 py-2.5 text-sm text-app-primary disabled:opacity-60"
              >
                {activeAgents.map((agent) => (
                  <option key={agent.code} value={agent.code}>
                    {agent.name}
                  </option>
                ))}
                {!activeAgents.length && (
                  <option value="">{t("aiCenter.noActiveAgents")}</option>
                )}
              </select>
            </label>

            <label className="block">
              <span className="mb-1 block text-xs font-medium text-app-secondary">
                {t("aiCenter.provider")}
              </span>
              <select
                value={selectedProviderId}
                onChange={(event) => setSelectedProviderId(event.target.value)}
                disabled={!providerOptions.length}
                className="w-full rounded-lg border border-app bg-app-tertiary px-3 py-2.5 text-sm text-app-primary disabled:opacity-60"
              >
                {providerOptions.map((provider) => (
                  <option
                    key={provider.id}
                    value={provider.id}
                    disabled={!provider.is_active}
                  >
                    {provider.display_name}
                    {!provider.is_active ? " — non configuré/inactif" : ""}
                  </option>
                ))}
                {!providerOptions.length && (
                  <option value="">{t("aiCenter.noActiveProviders")}</option>
                )}
              </select>
            </label>

            <label className="block">
              <span className="mb-1 block text-xs font-medium text-app-secondary">
                {t("aiCenter.model")}
              </span>
              <input
                value={selectedModel}
                onChange={(event) => setSelectedModel(event.target.value)}
                list="ai-center-model-options"
                placeholder={t("aiCenter.modelPlaceholder")}
                className="w-full rounded-lg border border-app bg-app-tertiary px-3 py-2.5 text-sm text-app-primary placeholder:text-app-tertiary"
              />
              <datalist id="ai-center-model-options">
                {availableModels.map((model) => (
                  <option key={model} value={model} />
                ))}
              </datalist>
            </label>

            <button
              type="submit"
              disabled={
                !prompt.trim() ||
                chatLoading ||
                !activeAgents.length ||
                !selectedProviderId ||
                !selectedModel.trim()
              }
              className="inline-flex min-h-[42px] items-center justify-center gap-2 rounded-xl bg-primary-600 px-5 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-primary-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {chatLoading ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Send className="h-4 w-4" />
              )}
              {t("aiCenter.send")}
            </button>
          </div>
          {providerStatus && !checkingProvider && (
            <p className="mt-2 text-xs text-app-tertiary">
              {t("aiCenter.providerStatus")}: {providerStatus}
            </p>
          )}
          {chatError && (
            <p role="alert" className="mt-3 text-sm text-rose-600 dark:text-rose-300">
              {chatError}
            </p>
          )}
          <p className="mt-2 text-right text-xs text-app-tertiary">
            {t("aiCenter.secureKeys")}
          </p>
        </form>
      </section>
    </div>
  );
}
