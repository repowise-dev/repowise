"use client";

import React, { useCallback, useEffect, useMemo, useRef } from "react";
import useSWR from "swr";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ChatInterface as ChatInterfaceShell } from "@repowise-dev/ui/chat/chat-interface";
import { getArtifactSourceTarget, useChatDraft } from "@repowise-dev/ui/chat";
import { pageHref } from "@/lib/utils/page-href";
import { getProviders } from "@/lib/api/providers";
import { forkConversation, setConversationArtifactPinned } from "@/lib/api/chat";
import type { ChatArtifact, ChatUIMessage } from "@repowise-dev/types/chat";
import { ModelSelector } from "./model-selector";
import { ConversationHistory } from "./conversation-history";
import { useRepositoryChat } from "./repository-chat-provider";
import { useTranslations } from "next-intl";
import { NoProviderReason } from "./no-provider-reason";
import { useModelUpgrade } from "@/components/model-upgrade/model-upgrade";
import { useModelReady } from "@/components/setup/use-setup-actions";

interface ChatInterfaceProps {
  repoId: string;
  repoName?: string;
  /** Questions about this repository's own files, ahead of the general ones on an empty chat. */
  starters?: readonly string[];
  /** Question to send immediately on mount (quick-ask deep links, `?q=`). */
  initialQuestion?: string;
}

const NO_STARTERS: readonly string[] = [];

export function ChatInterface({
  repoId,
  repoName,
  starters = NO_STARTERS,
  initialQuestion,
}: ChatInterfaceProps) {
  const t = useTranslations("chat");
  const {
    messages,
    conversationId,
    isStreaming,
    error,
    sendMessage,
    loadConversation,
    cancel,
    reset,
    pageContext,
    selectedProvider,
    selectedModel,
    selectModel,
    artifactOverrides,
    replaceArtifact,
    suggestions,
  } = useRepositoryChat();
  // The ui package ships these in English; the empty chat page shows them translated.
  const emptyChatSuggestions = useMemo(
    () =>
      [
        ...starters.map((text) => ({ text, source: "page" as const })),
        ...[
          t("emptySuggestions.treemap"),
          t("emptySuggestions.riskiest"),
          t("emptySuggestions.weeklyChanges"),
          t("emptySuggestions.healthSlide"),
          t("emptySuggestions.coverageGaps"),
          t("emptySuggestions.deadCode"),
        ].map((text) => ({ text, source: "static" as const })),
      ],
    [starters, t],
  );
  const visibleSuggestions =
    suggestions ?? (pageContext.kind === "chat" ? emptyChatSuggestions : undefined);
  const pathname = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();
  const searchParamsRef = useRef(searchParams);
  searchParamsRef.current = searchParams;
  const urlConversationId = searchParams.get("conversation");
  const activeArtifactId = searchParams.get("artifact");
  const compareArtifactId = searchParams.get("compare");
  const [draft, setDraft] = useChatDraft(
    `repowise:chat-draft:${repoId}:${urlConversationId ?? conversationId ?? "new"}`,
  );

  // Provider guard: surface "no chat provider configured" BEFORE the first
  // send instead of erroring after.
  const { data: providers } = useSWR(
    `providers:${repoId}`,
    () => getProviders(repoId),
    { revalidateOnFocus: false },
  );
  // Mounted here, not in the composer's reason: the reason unmounts as soon
  // as a provider is set, and the run's confirm and progress must outlive it.
  const upgrade = useModelUpgrade(repoId);
  const anyConfigured =
    providers === undefined || providers.providers.some((p) => p.configured);
  // Read only while chat has no model, to name a key or local model found here.
  const modelReady = useModelReady(anyConfigured ? null : repoId);

  // A plain /chat URL is an explicit fresh workspace. Only an addressable
  // conversation URL restores history, which keeps returning users from being
  // dropped at the bottom of an old answer they did not choose to reopen.
  const lifecycleRef = useRef("");
  // The id the fresh workspace was requested over, or true when there was none.
  // `reset()` has not applied when the sync effect below runs in the same
  // commit, so it would otherwise read the id being closed and write it back.
  const awaitingFreshIdRef = useRef<string | boolean>(false);
  useEffect(() => {
    const identity = `${repoId}:${urlConversationId ?? "new"}:${initialQuestion ?? ""}`;
    if (lifecycleRef.current === identity) return;
    lifecycleRef.current = identity;
    if (urlConversationId) {
      awaitingFreshIdRef.current = false;
      if (urlConversationId !== conversationId) {
        void loadConversation(urlConversationId);
      }
      return;
    }
    awaitingFreshIdRef.current = conversationId || true;
    reset();
    if (initialQuestion) void sendMessage(initialQuestion, {
      context: pageContext,
      ...(selectedProvider ? { provider: selectedProvider } : {}),
      ...(selectedModel ? { model: selectedModel } : {}),
    });
  }, [conversationId, initialQuestion, loadConversation, pageContext, repoId, reset, selectedModel, selectedProvider, sendMessage, urlConversationId]);

  useEffect(() => {
    if (!awaitingFreshIdRef.current || !conversationId) return;
    // Never re-sync the id the fresh workspace was requested over.
    if (awaitingFreshIdRef.current === conversationId) return;
    awaitingFreshIdRef.current = false;
    const next = new URLSearchParams(searchParams.toString());
    next.delete("q");
    next.set("conversation", conversationId);
    router.replace(`${pathname}?${next.toString()}`);
  }, [conversationId, pathname, router, searchParams]);

  const selectConversation = useCallback(
    (id: string) => router.push(`${pathname}?conversation=${encodeURIComponent(id)}`),
    [pathname, router],
  );
  const newConversation = useCallback(() => router.push(pathname), [pathname, router]);
  const buildCitationHref = useCallback(
    (source: { pageId: string }) => pageHref(repoId, source.pageId),
    [repoId],
  );
  const sendWithConversationModel = useCallback((text: string) => sendMessage(text, {
    context: pageContext,
    ...(selectedProvider ? { provider: selectedProvider } : {}),
    ...(selectedModel ? { model: selectedModel } : {}),
  }), [pageContext, selectedModel, selectedProvider, sendMessage]);
  // Read through a ref so the callback keeps its identity while tokens stream;
  // otherwise every memoised turn re-renders on each token.
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const retryMessage = useCallback((message: ChatUIMessage) => {
    if (message.role === "user") return sendWithConversationModel(message.text);
    const all = messagesRef.current;
    const index = all.findIndex((candidate) => candidate.id === message.id);
    const previousUser = all.slice(0, index).reverse().find((candidate) => candidate.role === "user");
    if (previousUser) return sendWithConversationModel(previousUser.text);
  }, [sendWithConversationModel]);
  const editAndResend = useCallback(async (message: ChatUIMessage, text: string) => {
    if (!conversationId || !message.serverId) return;
    const fork = await forkConversation(repoId, conversationId, { beforeMessageId: message.serverId });
    await loadConversation(fork.id);
    router.push(`${pathname}?conversation=${encodeURIComponent(fork.id)}`);
    await sendWithConversationModel(text);
  }, [conversationId, loadConversation, pathname, repoId, router, sendWithConversationModel]);
  const updateArtifactUrl = useCallback((key: "artifact" | "compare", artifactId: string | null) => {
    const next = new URLSearchParams(searchParamsRef.current.toString());
    if (artifactId) next.set(key, artifactId);
    else {
      next.delete(key);
      if (key === "artifact") next.delete("compare");
    }
    const query = next.toString();
    router.replace(query ? `${pathname}?${query}` : pathname);
  }, [pathname, router]);
  const pinArtifact = useCallback(async (artifact: ChatArtifact, pinned: boolean) => {
    if (!conversationId) return;
    replaceArtifact(await setConversationArtifactPinned(repoId, conversationId, artifact.id, pinned));
  }, [conversationId, repoId, replaceArtifact]);
  const navigateArtifact = useCallback((artifactId: string | null) => updateArtifactUrl("artifact", artifactId), [updateArtifactUrl]);
  const compareArtifact = useCallback((artifactId: string | null) => updateArtifactUrl("compare", artifactId), [updateArtifactUrl]);
  const openArtifactSource = useCallback((artifact: ChatArtifact) => {
    const target = getArtifactSourceTarget(artifact);
    if (target?.pageId) router.push(pageHref(repoId, target.pageId));
    else if (target?.path) router.push(pageHref(repoId, `file_page:${target.path}`));
  }, [repoId, router]);

  return (
    <div className="flex h-full min-h-0 overflow-hidden">
      <ConversationHistory
        repoId={repoId}
        activeConversationId={conversationId}
        onSelect={selectConversation}
        onNew={newConversation}
        variant="rail"
        collapsible
        railPreferenceKey={`repowise:chat-history-rail:${repoId}`}
        className="hidden h-full shrink-0 overflow-hidden transition-[width] duration-150 lg:block lg:data-[collapsed=true]:w-12 lg:data-[collapsed=false]:w-64 2xl:data-[collapsed=false]:w-72 motion-reduce:transition-none"
      />
      <div className="h-full min-h-0 min-w-0 flex-1">
      <ChatInterfaceShell
      repoId={repoId}
      {...(repoName !== undefined ? { repoName } : {})}
      context={pageContext}
      messages={messages}
      isStreaming={isStreaming}
      error={error}
      onSend={sendWithConversationModel}
      onCancel={cancel}
      {...(visibleSuggestions ? { suggestions: visibleSuggestions } : {})}
      autoFocus
      draft={draft}
      onDraftChange={setDraft}
      buildCitationHref={buildCitationHref}
      modelSelectorSlot={<ModelSelector repoId={repoId} activeProvider={selectedProvider} activeModel={selectedModel} onSelect={selectModel} />}
      onRetry={retryMessage}
      onEditAndResend={editAndResend}
      activeArtifactId={activeArtifactId}
      compareArtifactId={compareArtifactId}
      onArtifactNavigate={navigateArtifact}
      onArtifactCompare={compareArtifact}
      onArtifactPin={pinArtifact}
      onOpenArtifactSource={openArtifactSource}
      artifactOverrides={artifactOverrides}
      unverifiedFigureCopy={{ flag: t("unverifiedFigure"), note: t("unverifiedFiguresNote") }}
      sendDisabled={!anyConfigured}
      sendDisabledReason={<NoProviderReason message="noProvider" onAddModel={upgrade.openSheet} ready={modelReady} />}
      historySlot={
        <div className="lg:hidden">
          <ConversationHistory
            repoId={repoId}
            activeConversationId={conversationId}
            onSelect={selectConversation}
            onNew={newConversation}
          />
        </div>
      }
    />
      </div>
      {upgrade.sheet}
    </div>
  );
}
