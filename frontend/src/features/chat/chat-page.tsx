"use client";

import { ArrowDown, Bot, CircleStop, Eraser, Globe, History, Send, Sparkles, UserRound } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { CopyButton } from "@/components/ui/copy-button";
import { Button } from "@/components/ui/button";
import { BookmarkButton, BookmarksPanel, BookmarksToggle } from "@/features/bookmarks/bookmarks-panel";
import { ElapsedWait, StreamingAnswer } from "@/features/chat/streaming-answer";
import { ChatSettingsPanel, SettingsToggle } from "@/features/chat/chat-settings";
import { ChatReviewNotice } from "@/features/chat/review-notice";
import { SourcesButton, SourcesPanel } from "@/features/chat/sources";
import { OpenConversation, SavedConversations, type OpenedConversation } from "@/features/chat/saved-conversations";
import { useBookmarks } from "@/hooks/use-bookmarks";
import { useChatModels } from "@/hooks/use-chat-models";
import { authenticatedFetch } from "@/lib/api";
import { incompleteNotice, incompleteReason } from "@/lib/answer-notice";
import { bookmarksEmptyText, excerptOf, questionSeqFromDone } from "@/lib/bookmarks";
import { historyFor } from "@/lib/chat-history";
import { isTerminalEvent } from "@/lib/sse";
import { isNearBottom } from "@/lib/stick-to-bottom";
import { searchFrom, sourcesFrom } from "@/lib/sources";
import { formatTokens } from "@/lib/org-usage";
import { DEFAULT_CHOICE, parseChoice, requestFields, styleLabel, type ReplyStyleChoice, type StyleName } from "@/lib/reply-style";
import type { ChatMessage } from "@/lib/types";

type ChatMode = "chat" | "saved";
const STYLE_KEY = "chat-reply-style";
const SETTINGS_KEY = "chat-settings-open";
const WEB_SEARCH_KEY = "chat-web-search";

/** "Haiku_model · Precise · 123 tokens (80 sent, 43 written) · 2.1s": what the answer used, under it. */
function answerLine(meta: NonNullable<ChatMessage["meta"]>, labelOf: (name: string) => string): string {
  const total = meta.total_tokens ?? 0;
  const split = meta.input_tokens != null && meta.output_tokens != null ? ` (${formatTokens(meta.input_tokens)} sent, ${formatTokens(meta.output_tokens)} written)` : "";
  const style = meta.style ? ` · ${styleLabel(meta.style as StyleName)}` : "";
  return `${meta.model ? labelOf(meta.model) : ""}${style} · ${formatTokens(total)} tokens${split} · ${meta.latency_s ?? 0}s${meta.cached ? " · cached" : ""}`;
}

export default function ChatPage() {
  const [openId, setOpenId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [question, setQuestion] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [mode, setMode] = useState<ChatMode>("chat");
  const abortRef = useRef<AbortController | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  // Follow a growing answer down the list, unless the person has scrolled up to read something earlier.
  const listRef = useRef<HTMLDivElement | null>(null);
  const followRef = useRef(true);
  // The person is away from the bottom (scrolled up to read, or taken to a bookmark): offer a way back, the "Jump to latest" button.
  // Also set when text grows below while they are not following, in case no scroll event said so.
  const [behind, setBehind] = useState(false);
  const scrollToEnd = useCallback((behavior: "instant" | "smooth") => {
    const list = listRef.current;
    if (!list) return;
    if (typeof list.scrollTo === "function") list.scrollTo({ top: list.scrollHeight, behavior });
    else list.scrollTop = list.scrollHeight;
  }, []);
  const followStream = useCallback(() => {
    if (!listRef.current) return;
    if (!followRef.current) { setBehind(true); return; }
    // "instant": the list has scroll-behavior: smooth, which would lag behind text that grows every frame.
    scrollToEnd("instant");
  }, [scrollToEnd]);
  useEffect(() => { followStream(); }, [messages, followStream]);
  function followAgain() { followRef.current = true; setBehind(false); }
  function jumpToLatest() { followAgain(); scrollToEnd("smooth"); }
  // The answer has finished being paced onto the screen: it is a plain message from now on.
  function markRevealed(id: string) {
    setMessages((current) => current.some((message) => message.id === id && message.live) ? current.map((message) => message.id === id ? { ...message, live: false } : message) : current);
  }
  // The saved conversation this chat continues, if any, and whether a new chat is saved to the user's history.
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [conversationTitle, setConversationTitle] = useState("");
  const [save, setSave] = useState(true);
  // Which model answers. Plain chat has no routing, so the choice is a model; the server default sends none.
  const models = useChatModels({ storageKey: "chat-model", auto: false });
  // How it answers: a preset or Custom, remembered in this browser (a convenience: it forgets in a private window).
  const [replyStyle, setReplyStyle] = useState<ReplyStyleChoice>(DEFAULT_CHOICE);
  useEffect(() => {
    queueMicrotask(() => { try { setReplyStyle(parseChoice(window.localStorage.getItem(STYLE_KEY))); } catch { /* blocked storage */ } });
  }, []);
  function chooseStyle(next: ReplyStyleChoice) {
    setReplyStyle(next);
    try { window.localStorage.setItem(STYLE_KEY, JSON.stringify(next)); } catch { /* a convenience only */ }
  }
  // Answer with the web: a switch beside the box, shown only for a model that may search, remembered in this browser (a convenience).
  const [webSearch, setWebSearch] = useState(false);
  useEffect(() => {
    queueMicrotask(() => { try { setWebSearch(window.localStorage.getItem(WEB_SEARCH_KEY) === "1"); } catch { /* blocked storage */ } });
  }, []);
  function chooseWebSearch(next: boolean) {
    setWebSearch(next);
    try { window.localStorage.setItem(WEB_SEARCH_KEY, next ? "1" : "0"); } catch { /* a convenience only */ }
  }
  const canSearch = models.choice !== null && models.searchable.includes(models.choice);
  // Which answer's sources are open in the panel at the right.
  const [sourcesFor, setSourcesFor] = useState<string | null>(null);
  const activeSources = messages.find((message) => message.id === sourcesFor)?.sources ?? [];
  function openSources(id: string) {
    setSourcesFor((current) => (current === id ? null : id));
    setBookmarksOpen(false); // one panel at a time: they share the same place
  }

  // The settings panel at the right: open on a wide screen, closed on a narrow one, and remembered once the person chooses.
  const [settingsOpen, setSettingsOpen] = useState(false);
  useEffect(() => {
    queueMicrotask(() => {
      let stored: string | null = null;
      try { stored = window.localStorage.getItem(SETTINGS_KEY); } catch { /* blocked storage */ }
      setSettingsOpen(stored !== null ? stored === "1" : (window.matchMedia?.("(min-width: 1100px)").matches ?? true));
    });
  }, []);
  function toggleSettings(next: boolean) {
    setSettingsOpen(next);
    try { window.localStorage.setItem(SETTINGS_KEY, next ? "1" : "0"); } catch { /* a convenience only */ }
  }

  // Bookmarks: the questions marked in this conversation. They are kept with the saved conversation, so a chat that is not saved has none.
  const bookmarks = useBookmarks(conversationId);
  const [bookmarksOpen, setBookmarksOpen] = useState(false);
  const [flashSeq, setFlashSeq] = useState<number | null>(null);
  const flashTimer = useRef<number | null>(null);
  useEffect(() => () => { if (flashTimer.current) window.clearTimeout(flashTimer.current); }, []);
  function toggleBookmark(seq: number, question: string) {
    if (bookmarks.has(seq)) void bookmarks.remove(seq);
    else void bookmarks.add(seq, excerptOf(question));
  }
  function jumpToQuestion(seq: number) {
    const target = document.getElementById(`question-${seq}`);
    if (!target) return;
    followRef.current = false; // the person chose where to read: a growing answer must not pull them away
    if (typeof target.scrollIntoView === "function") target.scrollIntoView({ block: "center", behavior: "smooth" });
    setFlashSeq(seq);
    if (flashTimer.current) window.clearTimeout(flashTimer.current);
    flashTimer.current = window.setTimeout(() => setFlashSeq(null), 1600);
    if (window.matchMedia?.("(max-width: 760px)").matches) setBookmarksOpen(false); // on a phone the panel covers the question
  }

  // What this chat has used so far, from the answers received in this session.
  const usage = messages.reduce((sum, message) => message.meta ? { answers: sum.answers + 1, tokens: sum.tokens + (message.meta.total_tokens ?? 0) } : sum, { answers: 0, tokens: 0 });

  // Keep short prompts compact, then grow with longer questions instead of making the whole page scroll.
  useEffect(() => {
    const composer = composerRef.current;
    if (!composer) return;
    composer.style.height = "auto";
    if (composer.scrollHeight) composer.style.height = `${Math.min(composer.scrollHeight, 180)}px`;
  }, [question]);

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("conversation");
    if (id) queueMicrotask(() => { setOpenId(id); setMode("saved"); });
    return () => { abortRef.current?.abort(); };
  }, []);

  function startNewChat() {
    followAgain();
    setOpenId(null);
    setMode("chat");
    sessionIdRef.current = null;
    setMessages([]);
    setSourcesFor(null);
    setConversationId(null);
    setConversationTitle("");
    setError(null);
  }

  function continueConversation({ conversation, messages: stored }: OpenedConversation) {
    followAgain();
    setOpenId(null);
    sessionIdRef.current = null;
    setMessages(stored.map((message) => ({ id: crypto.randomUUID(), role: message.role, content: message.content, seq: message.seq, ...(message.role === "assistant" ? { sources: sourcesFrom(message.metadata?.sources) } : {}) })));
    setSourcesFor(null);
    setConversationId(conversation.id);
    setConversationTitle(conversation.title);
    setError(null);
    setMode("chat");
  }

  async function send(event: React.FormEvent) {
    event.preventDefault();
    const value = question.trim();
    if (!value || streaming) return;
    const userMessage: ChatMessage = { id: crypto.randomUUID(), role: "user", content: value };
    const assistantId = crypto.randomUUID();
    const history = historyFor(messages);
    // A saved conversation loads its own history on the server; a new one is saved only if the user wants it.
    const chosen = { ...(models.model ? { model: models.model } : {}), ...requestFields(replyStyle), ...(webSearch && canSearch ? { web_search: true } : {}) };
    const payload = conversationId
      ? { question: value, use_cache: true, session_id: sessionIdRef.current ?? undefined, conversation_id: conversationId, ...chosen }
      : { question: value, history, use_cache: true, session_id: sessionIdRef.current ?? undefined, save_history: save, ...chosen };
    followAgain(); // sending is asking to see the answer
    setMessages((current) => [...current, userMessage, { id: assistantId, role: "assistant", content: "", pending: true, live: true }]);
    setQuestion("");
    setError(null);
    setStreaming(true);
    const controller = new AbortController();
    abortRef.current = controller;
    // What the stream has shown so far: whether we are reading a response body at all, whether any words arrived, and whether the server
    // said how the answer ended (`done`, `error` or `blocked`). An answer that stops with no final event is cut off, not finished.
    let streamed = false;
    let words = false;
    let ended = false;
    const take = (frame: string) => {
      const name = handleFrame(frame, assistantId, setMessages, setError, setConversationId);
      if (name === "token") words = true;
      if (name && isTerminalEvent(name)) ended = true;
    };
    const cutOff = () => {
      if (words) setMessages((current) => current.map((message) => message.id === assistantId ? { ...message, pending: false, status: undefined, cutOff: true } : message));
      else setError("The connection closed before the answer started. Try again.");
    };
    try {
      sessionIdRef.current ??= crypto.randomUUID();
      const response = await authenticatedFetch("/chat", { method: "POST", signal: controller.signal, body: JSON.stringify({ ...payload, session_id: sessionIdRef.current }) });
      if (!response.body) throw new Error("The model returned no response stream.");
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      streamed = true;
      while (true) {
        const { done, value: chunk } = await reader.read();
        buffer += decoder.decode(chunk, { stream: !done });
        const frames = buffer.split(/\r?\n\r?\n/);
        buffer = frames.pop() ?? "";
        for (const frame of frames) take(frame);
        if (done) break;
      }
      if (buffer.trim()) take(buffer);
      // The response closed cleanly but never said how it ended: a replica stopped, or a proxy closed the connection.
      if (!ended) cutOff();
    } catch (caught) {
      const stopped = caught instanceof DOMException && caught.name === "AbortError";
      if (stopped) return; // the person pressed Stop: what arrived stays, as before
      // The connection broke while the answer was being read. Before the stream began (a refusal, a network failure) the message stays as it was.
      if (streamed && !ended) cutOff();
      else if (!streamed) setError(caught instanceof Error ? caught.message : "The model could not answer.");
    } finally {
      // An answer that never got a word (the model failed, or it was stopped at once) leaves no empty bubble behind. The
      // exception is an answer the server finished but that came back empty: its bubble carries the note that says so.
      setMessages((current) => current.flatMap((message) => message.id !== assistantId ? [message] : message.content || message.meta?.incomplete === "empty" ? [{ ...message, pending: false }] : []));
      setStreaming(false);
      abortRef.current = null;
    }
  }

  const showSettings = mode === "chat" && !openId && settingsOpen;
  return <div className="chat-workspace"><div className="chat-layout">
    <header className="chat-header chat-header--compact">
      <h1>{mode === "chat" ? "Chat" : "Saved conversations"}</h1>
      <nav className="chat-modes" aria-label="Chat modes">
        <button disabled={streaming} className={mode === "chat" ? "chat-mode chat-mode--active" : "chat-mode"} onClick={() => { setOpenId(null); setMode("chat"); }}><Bot size={16} /><span>New chat</span></button>
        <button disabled={streaming} className={mode === "saved" ? "chat-mode chat-mode--active" : "chat-mode"} onClick={() => { setOpenId(null); setMode("saved"); }}><History size={16} /><span>History</span></button>
      </nav>
      {mode === "chat" && (
        <div className="chat-header__tools">
          <BookmarksToggle open={bookmarksOpen} count={bookmarks.items.length} onToggle={() => { setBookmarksOpen((open) => !open); setSourcesFor(null); }} controls="bookmarks-panel" />
          <SettingsToggle model={models.choice ? models.labelOf(models.choice) : null} style={replyStyle.style} open={settingsOpen} onToggle={() => toggleSettings(!settingsOpen)} controls="chat-settings-panel" />
          {messages.length > 0 && <Button variant="ghost" onClick={startNewChat} disabled={streaming} icon={<Eraser size={16} />}>{conversationId ? "Start a new chat" : "Clear chat"}</Button>}
        </div>
      )}
    </header>
    <div className={`chat-body${showSettings ? " chat-body--settings" : ""}`}>
    {showSettings && <ChatSettingsPanel id="chat-settings-panel" models={models.models} model={models.choice} labelOf={models.labelOf} onModel={models.choose} value={replyStyle} onChange={chooseStyle} onClose={() => toggleSettings(false)} />}
    {openId ? <OpenConversation key={openId} conversationId={openId} onBack={() => setOpenId(null)} onContinue={continueConversation}  /> : mode === "saved" ? <SavedConversations onContinue={continueConversation}  /> : <section className="chat-panel" aria-label="Conversation">
      <div className="chat-threadbar">
        <span><i aria-hidden="true" />{streaming ? "Assistant is responding" : "Ready"}</span>
        {usage.answers > 0 && <p className="chat-usage" aria-label="Tokens used in this chat">This chat: {usage.answers} {usage.answers === 1 ? "answer" : "answers"} · {formatTokens(usage.tokens)} tokens</p>}
      </div>
      {conversationId && <p className="chat-continuing" role="status">Continuing “{conversationTitle || "a saved conversation"}”. New messages are added to it.</p>}
      <div className="message-list" ref={listRef} onScroll={(event) => { const near = isNearBottom(event.currentTarget); followRef.current = near; setBehind(!near); }} aria-live="polite" aria-busy={streaming}>
        {!messages.length && <div className="chat-empty"><span><Sparkles size={26} /></span><h2>What can I help you work through?</h2><p>Ask a technical question, shape an idea, or start with one of these prompts.</p><div className="suggestions">{["Explain the architecture of this project", "Draft a test plan for a FastAPI route", "Compare vector and full-text retrieval"].map((prompt) => <button key={prompt} onClick={() => { setQuestion(prompt); requestAnimationFrame(() => composerRef.current?.focus()); }}>{prompt}<Send size={14} aria-hidden="true" /></button>)}</div></div>}
        {messages.map((message) => <article className={`message message--${message.role}${message.role === "user" && message.seq !== undefined && message.seq === flashSeq ? " message--flash" : ""}`} id={message.role === "user" && message.seq !== undefined ? `question-${message.seq}` : undefined} key={message.id} aria-label={`${message.role === "user" ? "Your" : "Assistant"} message`}>
          <span className="message-avatar">{message.role === "user" ? <UserRound size={17} /> : <Bot size={18} />}</span>
          <div className="message-card">
            <strong>{message.role === "user" ? "You" : "Assistant"}</strong>
            {message.role === "user" && message.seq !== undefined && conversationId && <BookmarkButton marked={bookmarks.has(message.seq)} onToggle={() => toggleBookmark(message.seq as number, message.content)} />}
            {message.role === "assistant" && message.content ? <StreamingAnswer text={message.content} live={Boolean(message.live)} settled={!message.pending} onGrow={followStream} onRevealed={() => markRevealed(message.id)} /> : <p>{message.content}{message.pending && !message.content && <><span className="typing"><i /><i /><i /></span>{message.status && <span className="typing-status">{message.status}</span>}<ElapsedWait /></>}</p>}
            {message.role === "assistant" && !message.pending && !message.live && message.sources && message.sources.length > 0 && <SourcesButton sources={message.sources} open={sourcesFor === message.id} onToggle={() => openSources(message.id)} controls="chat-sources-panel" />}
            {message.role === "assistant" && !message.pending && (message.meta?.input_redacted ?? 0) > 0 && <small className="message-meta message-meta--note" role="status">Personal details in your message were replaced before it was sent to the model.</small>}
            {message.role === "assistant" && !message.pending && message.meta?.web_search?.failed && <small className="message-meta message-meta--note" role="status">The web search did not work, so this answer is from the model&apos;s own knowledge.</small>}
            {message.role === "assistant" && !message.pending && message.content && <div className="message-footer"><CopyButton text={message.content} label="Copy assistant response" />{message.meta && <small className="message-meta">{answerLine(message.meta, models.labelOf)}</small>}</div>}
            {message.meta?.ignored?.includes("top_p") && <small className="message-meta message-meta--note">Variety of wording was not applied: this model accepts only one of creativity and variety.</small>}
            {message.role === "assistant" && !message.pending && incompleteNotice(message.meta?.incomplete, message.meta?.output_cap) && <small className="message-meta message-meta--note" role="status">{incompleteNotice(message.meta?.incomplete, message.meta?.output_cap)}</small>}
            {message.role === "assistant" && !message.pending && message.cutOff && <small className="message-meta message-meta--note" role="status">{incompleteNotice("interrupted")}</small>}
          </div>
        </article>)}
      </div>
      {/* Outside the list, which announces what is added to it: the button would be read out each time it appears. */}
      <div className="jump-latest-wrap">{behind && <button type="button" className="jump-latest" onClick={jumpToLatest}><ArrowDown size={15} aria-hidden="true" />Jump to latest</button>}</div>
      {error && <p className="chat-error" role="alert">{error}</p>}
      <div className="composer-dock"><form className="composer" noValidate onSubmit={(event) => void send(event)}><textarea ref={composerRef} value={question} onChange={(event) => setQuestion(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); } }} rows={1} maxLength={12000} aria-label="Message the assistant" placeholder="Message the assistant…" disabled={streaming} /><div><span>Enter to send · Shift + Enter for a new line</span>{canSearch && <button type="button" className={`composer-web${webSearch ? " composer-web--on" : ""}`} aria-pressed={webSearch} onClick={() => chooseWebSearch(!webSearch)} disabled={streaming} title="Let the model search the web for your questions. Each search is billed by the model's provider."><Globe size={15} aria-hidden="true" />Search the web</button>}{!conversationId && <label className="composer-save"><input type="checkbox" checked={save} onChange={(event) => setSave(event.target.checked)} disabled={streaming} /> Save to my history</label>}{streaming ? <Button type="button" variant="secondary" onClick={() => abortRef.current?.abort()} icon={<CircleStop size={17} />}>Stop</Button> : <Button type="submit" disabled={!question.trim()} icon={<Send size={17} />}>Send</Button>}</div></form></div>
      <ChatReviewNotice />
      {sourcesFor && activeSources.length > 0 && <SourcesPanel id="chat-sources-panel" sources={activeSources} onClose={() => setSourcesFor(null)} />}
      {bookmarksOpen && <BookmarksPanel id="bookmarks-panel" items={bookmarks.items} emptyText={bookmarksEmptyText(conversationId !== null, save)} error={bookmarks.error} onJump={jumpToQuestion} onRemove={(seq) => void bookmarks.remove(seq)} onClose={() => setBookmarksOpen(false)} />}
    </section>}
    </div>
  </div></div>;
}

/** Applies one frame to the screen and returns its event name (null for a keep-alive or a frame with no data), so the caller can tell
 *  whether the server said how the answer ended. */
function handleFrame(frame: string, assistantId: string, setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>, setError: React.Dispatch<React.SetStateAction<string | null>>, setConversationId: (id: string) => void): string | null {
  const event = frame.split(/\r?\n/).find((line) => line.startsWith("event:"))?.slice(6).trim() ?? "message";
  const raw = frame.split(/\r?\n/).filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trim()).join("\n");
  if (!raw) return null;
  try {
    const data = JSON.parse(raw) as Record<string, unknown>;
    if (event === "status" && typeof data.stage === "string") setMessages((current) => current.map((message) => message.id === assistantId ? { ...message, status: data.stage === "searching" ? "Searching the web…" : undefined } : message));
    if (event === "token" && typeof data.content === "string") setMessages((current) => current.map((message) => message.id === assistantId ? { ...message, content: message.content + data.content } : message));
    // A new saved chat tells us its id here, so the next message continues it instead of starting another.
    if (event === "done" && typeof data.conversation_id === "string" && data.history_saved !== false) setConversationId(data.conversation_id);
    // An answer that broke off after part of it was shown arrives as an `error` with `interrupted: true`; the server saved what was shown.
    const interrupted = event === "error" && data.interrupted === true;
    if (interrupted && typeof data.conversation_id === "string" && data.history_saved !== false) setConversationId(data.conversation_id);
    const questionSeq = event === "done" || interrupted ? questionSeqFromDone(data) : undefined; // where the server saved this turn
    if (event === "done") setMessages((current) => current.map((message, index) => message.id === assistantId ? { ...message, pending: false, status: undefined, sources: sourcesFrom(data.sources), seq: questionSeq === undefined ? message.seq : questionSeq + 1, meta: { model: String(data.model ?? ""), total_tokens: Number(data.total_tokens ?? 0), input_tokens: typeof data.input_tokens === "number" ? data.input_tokens : null, output_tokens: typeof data.output_tokens === "number" ? data.output_tokens : null, style: typeof data.style === "string" ? data.style : null, ignored: Array.isArray(data.ignored_settings) ? data.ignored_settings.map(String) : [], latency_s: Number(data.latency_s ?? 0), cached: Boolean(data.cached), incomplete: incompleteReason(data.incomplete), output_cap: typeof data.output_cap === "number" ? data.output_cap : null, web_search: searchFrom(data.web_search), input_redacted: typeof data.input_redactions === "number" ? data.input_redactions : null } } : questionSeq !== undefined && message.role === "user" && current[index + 1]?.id === assistantId ? { ...message, seq: questionSeq } : message));
    if (event === "blocked") {
      const refusal = [data.message, data.explanation].filter((part) => typeof part === "string" && part).join(" ");
      setMessages((current) => current.map((message) => message.id === assistantId ? { ...message, content: refusal || "This request was blocked by the configured guardrails.", pending: false } : message));
    }
    if (interrupted) {
      // What arrived stays, with a note under it, instead of an error banner over text that looks finished.
      setMessages((current) => current.map((message, index) => message.id === assistantId ? { ...message, pending: false, status: undefined, seq: questionSeq === undefined ? message.seq : questionSeq + 1, meta: { model: String(data.model ?? ""), total_tokens: Number(data.total_tokens ?? 0), input_tokens: typeof data.input_tokens === "number" ? data.input_tokens : null, output_tokens: typeof data.output_tokens === "number" ? data.output_tokens : null, latency_s: Number(data.latency_s ?? 0), cached: false, incomplete: "interrupted" as const } } : questionSeq !== undefined && message.role === "user" && current[index + 1]?.id === assistantId ? { ...message, seq: questionSeq } : message));
    } else if (event === "error") setError(String(data.message ?? "The model could not answer."));
  } catch { setError("The response stream was not valid."); }
  return event;
}
