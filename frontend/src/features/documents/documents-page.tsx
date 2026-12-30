"use client";

import { BookOpen, Bot, File, FilePlus2, History, MessageSquare, LoaderCircle, RefreshCw, Scissors, Search, Send, SlidersHorizontal, Trash2, UploadCloud } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { PageHeading } from "@/components/ui/page-heading";
import { SearchField } from "@/components/ui/search-field";
import { Notice } from "@/components/ui/notice";
import { Skeleton } from "@/components/ui/skeleton";
import { ReplyStylePicker } from "@/features/chat/chat-settings";
import { ModelPicker } from "@/features/chat/model-picker";
import { CollectionsPanel } from "@/features/documents/collections-panel";
import { DocumentAnswer } from "@/features/documents/document-answer";
import { DocumentHistory } from "@/features/documents/document-history";
import { IngestionProgress } from "@/features/documents/ingestion-progress";
import { SearchPanel, SplittingPanel } from "@/features/documents/retrieval-panels";
import { UploadReport } from "@/features/documents/upload-report";
import { UploadTarget } from "@/features/documents/upload-target";
import { useChatModels } from "@/hooks/use-chat-models";
import { useCollections } from "@/hooks/use-collections";
import { useJobs } from "@/hooks/use-jobs";
import { ApiError, apiRequest, authenticatedFetch } from "@/lib/api";
import { uploadChoices } from "@/lib/collections";
import { type DocumentTurn, conversationUsage, focusDocuments, focusSummary, titleFrom, turnFromAnswer, turnsFromMessages } from "@/lib/document-chat";
import { formatBytes } from "@/lib/format";
import { INGEST_JOB_TYPE } from "@/lib/jobs";
import { formatTokens } from "@/lib/org-usage";
import { type Cut, type SearchChoice, isOptions, parseCut, parseSearch, searchFields, searchSummary, splitChipLabel, splittingFields } from "@/lib/retrieval-settings";
import { MAX_FILES_PER_BATCH, outcomeOfFailure, outcomeOfResponse, skipped, sortFiles, stopsBatch, toneOf, tooManyFiles, UNSUPPORTED_FILE, type UploadOutcome } from "@/lib/upload-batch";
import { type AgentStyleChoice, DEFAULT_DOCUMENT_CHOICE, DOCUMENT_STANDARD, documentRequestFields, parseDocumentChoice, styleLabel } from "@/lib/reply-style";
import type { Conversation, ConversationDetail, DocumentRecord, Job, RagAnswer, RetrievalOptions } from "@/lib/types";

/** Everyone uploads into a workspace's collection they choose here; an administrator picks the workspace first. `isAdmin`
 *  (features.access_admin) also lets a person move a legacy collection (not in a workspace) into one. */
const NEED_COLLECTION = "Choose a folder to upload into first.";
const REPLY_STYLE_KEY = "documents-reply-style";
const SPLITTING_KEY = "documents-splitting";
const SEARCH_KEY = "documents-search-settings";

export default function DocumentsPage({ canReplayJobs = false, isAdmin = false }: { canReplayJobs?: boolean; isAdmin?: boolean }) {
  const [documents, setDocuments] = useState<DocumentRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [loaded, setLoaded] = useState(false);
  const [uploading, setUploading] = useState(false);
  // Which file of a batch is being sent, and what each file of the last batch came to (a single file is told in the notice).
  const [progress, setProgress] = useState<{ index: number; total: number; name: string } | null>(null);
  const [report, setReport] = useState<UploadOutcome[] | null>(null);
  const [asking, setAsking] = useState(false);
  const [question, setQuestion] = useState("");
  // The questions asked in this conversation, oldest first (shown newest first, under the form). Each is answered on its own: an
  // earlier question is kept for the reader and is not sent to the model as memory.
  const [turns, setTurns] = useState<DocumentTurn[]>([]);
  // The saved conversation they belong to. Null until the first answer is saved, then every question joins it.
  const [conversation, setConversation] = useState<{ id: string; title: string } | null>(null);
  const [view, setView] = useState<"ask" | "history">("ask");
  const [opening, setOpening] = useState<string | null>(null);
  // Deleting a file takes it out of search for everyone, so it asks first. Only what the server says may be deleted offers it.
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const turnCount = useRef(0);
  const models = useChatModels({ storageKey: "documents-model", auto: false });
  // How the answer reads and how long it may be: Standard (as documents always answered), a preset, or Custom. Remembered in this
  // browser (a convenience: it forgets in a private window). The answer is drawn from the documents whatever is chosen.
  const [replyStyle, setReplyStyle] = useState<AgentStyleChoice>(DEFAULT_DOCUMENT_CHOICE);
  const [styleOpen, setStyleOpen] = useState(false);
  // A follow-up is searched first in the files this chat has been using. True: search every file the person may read instead
  // (for as long as they leave it on, in this chat). It only widens the search to what they could already ask about.
  const [searchAll, setSearchAll] = useState(false);
  useEffect(() => {
    queueMicrotask(() => { try { setReplyStyle(parseDocumentChoice(window.localStorage.getItem(REPLY_STYLE_KEY))); } catch { /* blocked storage */ } });
  }, []);
  function chooseStyle(next: AgentStyleChoice) {
    setReplyStyle(next);
    try { window.localStorage.setItem(REPLY_STYLE_KEY, JSON.stringify(next)); } catch { /* a convenience only */ }
  }
  // What the server accepts for splitting and searching (null until it answers, or from a server that does not say: the screen then
  // offers neither and sends nothing, so the server's own splitting and search apply). Both choices are remembered in this browser;
  // null means "standard": nothing is sent. Splitting applies to the files uploaded next, search to the next question.
  const [options, setOptions] = useState<RetrievalOptions | null>(null);
  const [cut, setCut] = useState<Cut | null>(null);
  const [search, setSearch] = useState<SearchChoice | null>(null);
  const [splitOpen, setSplitOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  useEffect(() => {
    let cancelled = false;
    void apiRequest<unknown>("/rag/retrieval-options").then((found) => {
      if (cancelled || !isOptions(found)) return;
      setOptions(found);
      try {
        setCut(parseCut(window.localStorage.getItem(SPLITTING_KEY), found));
        setSearch(parseSearch(window.localStorage.getItem(SEARCH_KEY), found));
      } catch { /* blocked storage */ }
    }).catch(() => { /* the controls are an extra: without them the server's own settings apply */ });
    return () => { cancelled = true; };
  }, []);
  const remember = (key: string, value: unknown) => { try { if (value === null) window.localStorage.removeItem(key); else window.localStorage.setItem(key, JSON.stringify(value)); } catch { /* a convenience only */ } };
  function chooseCut(next: Cut | null) { setCut(next); remember(SPLITTING_KEY, next); }
  function chooseSearch(next: SearchChoice | null) { setSearch(next); remember(SEARCH_KEY, next); }
  const [notice, setNotice] = useState<{ tone: "success" | "error" | "info"; text: string } | null>(null);
  const [busyJob, setBusyJob] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [dragging, setDragging] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const targetRef = useRef<HTMLSelectElement>(null);
  const library = useCollections();
  const [chosen, setChosen] = useState("");
  // Choosing a destination answers the "choose a collection" warning, so it goes away.
  const chooseTarget = (id: string) => { setChosen(id); if (id) setNotice((current) => (current?.tone === "error" && current.text === NEED_COLLECTION ? null : current)); };
  const choices = useMemo(() => uploadChoices(library.collections), [library.collections]);
  // What was chosen counts only while it can still be uploaded into (it may have been moved or taken away since).
  const target = choices.find((collection) => collection.id === chosen) ?? null;
  const collectionName = useMemo(() => new Map(library.collections.map((collection) => [collection.id, collection.name])), [library.collections]);

  const totals = useMemo(() => ({
    chunks: documents.reduce((sum, item) => sum + item.chunk_count, 0),
    bytes: documents.reduce((sum, item) => sum + item.size_bytes, 0)
  }), [documents]);
  const shown = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    return needle ? documents.filter((item) => item.filename.toLowerCase().includes(needle)) : documents;
  }, [documents, filter]);

  const load = useCallback(async () => {
    setLoading(true);
    try { setDocuments(await apiRequest<DocumentRecord[]>("/rag/documents")); setLoaded(true); }
    catch (caught) { setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "Documents could not be loaded." }); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { queueMicrotask(() => void load()); }, [load]);

  const { jobs, track, dismiss, clearFinished } = useJobs({
    type: INGEST_JOB_TYPE,
    onFinished: (job) => { if (job.state === "COMPLETED") void load(); }
  });

  /** Nothing is sent until a collection is chosen: a document always goes into one. */
  function needTarget(): boolean {
    if (target) return false;
    setNotice({ tone: "error", text: NEED_COLLECTION });
    targetRef.current?.focus();
    return true;
  }

  function browse() {
    if (!uploading && !needTarget()) fileRef.current?.click();
  }

  /** Send one file. Never throws: what happened comes back as the file's outcome, and `stop` says that every file after it would
   *  meet the same refusal (the folder is closed to the person, or their upload allowance is used up). */
  async function uploadOne(file: File, collectionId: string): Promise<{ outcome: UploadOutcome; stop: boolean }> {
    const body = new FormData();
    body.set("file", file);
    body.set("collection_id", collectionId);
    // How this file is cut into passages, when the person chose something other than the standard (both fields, or neither).
    for (const [field, value] of Object.entries(splittingFields(cut, options))) body.set(field, String(value));
    try {
      // Ask for background processing; a deployment without jobs answers 201 and indexes inline.
      const response = await authenticatedFetch("/rag/documents", { method: "POST", body, headers: { Prefer: "respond-async" } });
      const payload = await response.json() as DocumentRecord | Job;
      const { outcome, job, document } = outcomeOfResponse(file.name, response.headers, payload);
      // A job (202 for a new one, 200 when the same file is already being indexed) is followed in the progress list.
      if (job) track(job);
      if (document) {
        setLoaded(true);
        setDocuments((current) => [document, ...current.filter((item) => item.document_id !== document.document_id)]);
      }
      return { outcome, stop: false };
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 404) void library.reload();
      return { outcome: outcomeOfFailure(file.name, caught), stop: stopsBatch(caught) };
    }
  }

  /** Upload what was chosen or dropped: one file, or up to MAX_FILES_PER_BATCH. The server takes one file per request, so they
   *  go one after another (each is its own job, and a refusal of one, such as a duplicate, does not affect the next). One file is
   *  told in the notice; several in a list with a row each, so the person sees which one failed and why. */
  async function upload(list: FileList | null) {
    const chosenFiles = list ? Array.from(list) : [];
    if (chosenFiles.length === 0 || uploading) return;
    if (chosenFiles.length > MAX_FILES_PER_BATCH) { setNotice({ tone: "error", text: tooManyFiles(chosenFiles.length) }); setReport(null); if (fileRef.current) fileRef.current.value = ""; return; }
    const { send, skip } = sortFiles(chosenFiles);
    if (send.length === 0) { setReport(null); setNotice({ tone: "error", text: UNSUPPORTED_FILE }); return; }
    if (needTarget()) { if (fileRef.current) fileRef.current.value = ""; return; }
    setUploading(true);
    setNotice(null);
    setReport(null);
    const outcomes: UploadOutcome[] = [];
    let stopped: string | null = null;
    try {
      for (const [index, file] of send.entries()) {
        if (stopped) { outcomes.push(skipped(file.name, stopped)); continue; }
        setProgress({ index: index + 1, total: send.length, name: file.name });
        const { outcome, stop } = await uploadOne(file, target!.id);
        outcomes.push(outcome);
        if (stop) stopped = `Not sent, because an earlier file was refused: ${outcome.detail}`;
      }
    } finally { setUploading(false); setProgress(null); if (fileRef.current) fileRef.current.value = ""; }
    if (chosenFiles.length === 1) setNotice({ tone: toneOf(outcomes[0].kind), text: outcomes[0].notice });
    else setReport([...outcomes, ...skip]);
  }

  async function jobAction(job: Job, action: "cancel" | "replay") {
    if (busyJob) return;
    setBusyJob(job.job_id); setNotice(null);
    try {
      const updated = await apiRequest<Job>(`/jobs/${encodeURIComponent(job.job_id)}/${action}`, { method: "POST" });
      track(updated);
      setNotice({ tone: "success", text: action === "replay" ? "Document queued for another indexing attempt." : "Cancellation requested." });
    } catch (caught) { setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The job could not be updated." }); }
    finally { setBusyJob(null); }
  }

  async function ask(event: React.FormEvent) {
    event.preventDefault();
    const text = question.trim();
    if (!text || asking) return;
    setAsking(true);
    setNotice(null);
    try {
      // Every question is saved as a conversation about documents (the server keeps those apart from chats), joining the one
      // already open. `model` is left out when the person has not chosen one, so the server's own default answers.
      const answer = await apiRequest<RagAnswer>("/rag/query", { method: "POST", body: JSON.stringify({
        question: text,
        save_history: true,
        ...(conversation ? { conversation_id: conversation.id } : {}),
        ...(models.model ? { model: models.model } : {}),
        ...(conversation && searchAll ? { search_all: true } : {}),
        ...documentRequestFields(replyStyle),
        ...searchFields(search, options)
      }) });
      turnCount.current += 1;
      setTurns((current) => [...current, turnFromAnswer(`live-${turnCount.current}`, text, answer)]);
      setQuestion("");
      if (answer.history_saved && answer.conversation_id) {
        setConversation((current) => current?.id === answer.conversation_id ? current : { id: answer.conversation_id as string, title: titleFrom(text) });
      } else if (answer.history_saved === false && answer.incomplete !== "empty") {
        setNotice({ tone: "error", text: "This answer was not saved to your history. It is shown here, and it will be gone when you leave the page." });
      }
    }
    catch (caught) { setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "Your documents could not be queried." }); }
    finally { setAsking(false); }
  }

  /** Take a file out of search. The server decides who may (administrators); this only asks it. */
  async function deleteDocument(document: DocumentRecord) {
    if (deleting) return;
    setDeleting(document.document_id); setNotice(null);
    try {
      await apiRequest<void>(`/rag/documents/${encodeURIComponent(document.document_id)}`, { method: "DELETE" });
      setDocuments((current) => current.filter((item) => item.document_id !== document.document_id));
      setNotice({ tone: "success", text: `${document.filename} was deleted. Questions no longer search it.` });
    } catch (caught) {
      setNotice({ tone: "error", text: caught instanceof Error ? caught.message : "The document could not be deleted." });
      // 404: it is already gone (someone else deleted it); show the list as it is now.
      if (caught instanceof ApiError && caught.status === 404) void load();
    } finally { setDeleting(null); setConfirmDelete(null); }
  }

  /** Leave the open conversation: the next question starts a new one. */
  function startNewChat() {
    setTurns([]); setConversation(null); setQuestion(""); setNotice(null); setSearchAll(false); setView("ask");
  }

  /** Read a past conversation back and continue it on the question tab. */
  async function openConversation(item: Conversation) {
    if (opening) return;
    setOpening(item.id); setNotice(null);
    try {
      // The whole conversation (400 messages is the most one can hold), so no earlier questions are left behind.
      const detail = await apiRequest<ConversationDetail>(`/conversations/${encodeURIComponent(item.id)}?limit=400`);
      setTurns(turnsFromMessages(detail.messages));
      setConversation({ id: detail.conversation.id, title: detail.conversation.title || item.title });
      setQuestion("");
      setSearchAll(false);
      setView("ask");
    } catch (caught) {
      setNotice({ tone: "error", text: caught instanceof ApiError && caught.status === 404 ? "That conversation is no longer there." : caught instanceof Error ? caught.message : "The conversation could not be opened." });
    } finally { setOpening(null); }
  }

  const newestFirst = useMemo(() => [...turns].reverse(), [turns]);
  const usage = useMemo(() => conversationUsage(turns), [turns]);
  // Where the next follow-up is searched first. Only a saved chat has a thread: the server reads it from what it saved.
  const focus = useMemo(() => (conversation ? focusDocuments(turns) : []), [conversation, turns]);

  return <div className="page-stack documents-page">
    <PageHeading title="Documents" description="Upload files into a workspace folder, then ask questions grounded in them." actions={<div className="upload-actions"><div className="upload-actions__buttons">
      <Button variant="secondary" onClick={() => void load()} disabled={loading} icon={<RefreshCw className={loading ? "spin" : ""} size={16} />}>Refresh</Button>
      <Button onClick={browse} disabled={uploading || (isAdmin && !target)} icon={uploading ? <LoaderCircle className="spin" size={17} /> : <FilePlus2 size={17} />}>{uploading ? (progress && progress.total > 1 ? `Uploading ${progress.index} of ${progress.total}…` : "Uploading…") : "Upload documents"}</Button>
    </div><p className="upload-hint">PDF, Word, Excel or PowerPoint, up to 20 files. Or drop them on the panel below.</p></div>} />
    <input ref={fileRef} className="sr-only" aria-label="Choose documents" type="file" multiple accept=".pdf,.docx,.xlsx,.pptx" disabled={uploading} onChange={(event) => void upload(event.target.files)} />
    {notice && <Notice tone={notice.tone} onDismiss={() => setNotice(null)}>{notice.text}</Notice>}
    {report && <UploadReport outcomes={report} onDismiss={() => setReport(null)} />}
    <section className="library-summary" aria-label="Library totals" aria-busy={loading}>
      {loading ? <span>Loading library totals…</span> : !loaded ? <span>Library totals unavailable.</span> : <><span><strong>{documents.length}</strong> documents</span><span><strong>{totals.chunks}</strong> chunks indexed</span><span><strong>{documents.length ? formatBytes(totals.bytes) : "0 KB"}</strong> storage</span></>}
    </section>
    <IngestionProgress busyId={busyJob} onCancel={(job) => void jobAction(job, "cancel")} onRetry={canReplayJobs ? (job) => void jobAction(job, "replay") : undefined} jobs={jobs} onDismiss={dismiss} onClearFinished={clearFinished} />
    <div className="documents-layout documents-layout--questions">
      <section className="rag-card">
        <div className="rag-heading"><span className="quick-icon"><BookOpen size={22} /></span><div><h2>Ask your documents</h2><p>Answers are grounded in your documents, with citations.</p></div></div>
        <nav className="chat-modes document-modes" aria-label="Questions">
          <button className={view === "ask" ? "chat-mode chat-mode--active" : "chat-mode"} aria-pressed={view === "ask"} onClick={() => setView("ask")}><Bot size={16} /><span>New chat</span></button>
          <button className={view === "history" ? "chat-mode chat-mode--active" : "chat-mode"} aria-pressed={view === "history"} onClick={() => setView("history")}><History size={16} /><span>History</span></button>
        </nav>
        {view === "history" ? <DocumentHistory openId={conversation?.id ?? null} opening={opening} onOpen={(item) => void openConversation(item)} onDeleted={(id) => { if (conversation?.id === id) startNewChat(); setView("history"); }} /> : <>
        {conversation && <div className="document-conversation" role="status"><span><strong>{conversation.title || "Untitled conversation"}</strong><small>Saved to History. A follow-up is searched first in the documents this chat has used.</small></span><Button variant="secondary" onClick={startNewChat} icon={<Bot size={15} />}>Start a new chat</Button></div>}
        <form onSubmit={(event) => void ask(event)}>
          <label className="field"><span>Your question</span><textarea rows={4} maxLength={4000} value={question} onChange={(event) => setQuestion(event.target.value)} placeholder="What does our documentation say about…" /></label>
          <div className="question-actions"><ModelPicker models={models.models} choice={models.choice} onChoice={models.choose} labelOf={models.labelOf} disabled={asking} />{options && <button type="button" className="chat-chip document-style-chip" data-changed={search !== null} aria-expanded={searchOpen} aria-controls="document-search-panel" onClick={() => setSearchOpen((open) => !open)} title={searchOpen ? "Hide the search settings" : "Choose how many passages a question uses and how closely they must match"}><Search size={15} aria-hidden="true" /><span>Search settings</span><span className="chat-chip__style">{searchSummary(search, options)}</span></button>}<button type="button" className="chat-chip document-style-chip" data-changed={replyStyle.style !== "own"} aria-expanded={styleOpen} aria-controls="document-style-panel" onClick={() => setStyleOpen((open) => !open)} title={styleOpen ? "Hide the reply style" : "Choose how the answer reads and how long it may be"}><SlidersHorizontal size={15} aria-hidden="true" /><span>Reply style</span><span className="chat-chip__style">{replyStyle.style === "own" ? DOCUMENT_STANDARD.label : styleLabel(replyStyle.style)}</span></button><Button type="submit" disabled={!question.trim() || asking || !documents.length} icon={asking ? <LoaderCircle className="spin" size={17} /> : <Send size={17} />}>{asking ? "Retrieving…" : "Ask documents"}</Button></div>
        </form>
        {focus.length > 0 && (
          <p className="document-focus" aria-label="Where follow-up questions search">
            {searchAll
              ? <span>Follow-up questions search all your documents.</span>
              : <span>Follow-up questions search first in <strong title={focus.map((item) => item.filename).join(", ")}>{focusSummary(focus)}</strong>. Other documents join when they match too, or take over when nothing there fits.</span>}
            <button type="button" className="link-button" aria-pressed={searchAll} onClick={() => setSearchAll((on) => !on)}>{searchAll ? "Focus on this chat's documents" : "Search all documents"}</button>
          </p>
        )}
        {searchOpen && options && <SearchPanel id="document-search-panel" options={options} value={search} onChange={chooseSearch} onClose={() => setSearchOpen(false)} />}
        {styleOpen && (
          <section id="document-style-panel" className="document-style" aria-label="Reply style" onKeyDown={(event) => { if (event.key === "Escape") setStyleOpen(false); }}>
            <p className="document-style__lead">How the answer reads and how long it may be. It is still drawn from your documents only, with its sources. Applies to the next question.</p>
            <ReplyStylePicker value={replyStyle} onChange={chooseStyle} own={DOCUMENT_STANDARD} />
          </section>
        )}
        {usage.answers > 0 && <p className="document-usage" aria-label="Tokens used in this chat">This chat: {usage.answers} {usage.answers === 1 ? "answer" : "answers"} · {formatTokens(usage.tokens)} tokens</p>}
        <div className="answer-region" aria-live="polite" aria-busy={asking}>
          {asking && <p className="answer-idle answer-idle--compact"><LoaderCircle className="spin" size={22} /> Searching your documents…</p>}
          {newestFirst.map((turn) => <DocumentAnswer key={turn.key} turn={turn} labelOf={models.labelOf} />)}
          {!asking && turns.length === 0 && <div className="answer-idle"><MessageSquare size={22} /><p>Your answer appears here, with citations to the files it came from.</p></div>}
        </div>
        </>}
      </section>
      <section className={`document-list-card${dragging ? " document-list-card--drop" : ""}`} data-testid="upload-card" onDragOver={(event) => { event.preventDefault(); if (!uploading) setDragging(true); }} onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false); }} onDrop={(event) => { event.preventDefault(); setDragging(false); void upload(event.dataTransfer.files); }}>
        <UploadTarget choices={choices} workspaces={library.workspaces} isAdmin={isAdmin} loading={library.loading} value={target?.id ?? ""} onChange={chooseTarget} selectRef={targetRef} busy={library.busy === "new"} onCreate={library.create}
          onCreated={(collection, workspace) => { setChosen(collection.id); setNotice({ tone: "success", text: `The folder ${collection.name} was created in ${workspace}.` }); }} onFailed={(text) => setNotice({ tone: "error", text })} />
        {options && <button type="button" className="chat-chip document-splitting-chip" data-changed={cut !== null} aria-expanded={splitOpen} aria-controls="document-splitting-panel" onClick={() => setSplitOpen((open) => !open)} title={splitOpen ? "Hide the splitting settings" : "Choose how the files you upload next are cut into passages"}><Scissors size={15} aria-hidden="true" /><span>Document splitting</span><span className="chat-chip__style">{splitChipLabel(cut, options)}</span></button>}
        {splitOpen && options && <SplittingPanel id="document-splitting-panel" options={options} value={cut} onChange={chooseCut} onClose={() => setSplitOpen(false)} />}
        <div className="section-heading"><div><h2>Indexed files</h2><p>{loaded ? `${documents.length} ${documents.length === 1 ? "document" : "documents"} you can read` : "Your documents"}</p></div></div>
        {documents.length > 0 && <SearchField label="Filter files" value={filter} onChange={setFilter} />}
        {loading ? <div className="document-skeletons">{[0, 1, 2].map((item) => <div className="document-skeleton" key={item}><Skeleton className="skeleton--square" /><span><Skeleton /><Skeleton className="skeleton--short" /></span></div>)}</div> : documents.length ? <div className="document-list">
          {shown.length === 0 && <p className="activity-empty">No file matches &ldquo;{filter}&rdquo;.</p>}
          {shown.map((document) => confirmDelete === document.document_id ? <article className="document-row document-row--confirm" key={document.document_id}>
            <div className="saved-confirm" role="alertdialog" aria-label={`Delete ${document.filename}`}>
              <div><strong>Delete “{document.filename}”?</strong><p>It stops being searched straight away, for everyone, so no question can use it. Its version history is kept for the record.</p></div>
              <div className="saved-confirm__actions">
                <Button variant="danger" disabled={deleting === document.document_id} onClick={() => void deleteDocument(document)} icon={deleting === document.document_id ? <LoaderCircle className="spin" size={15} /> : <Trash2 size={15} />}>{deleting === document.document_id ? "Deleting…" : "Delete file"}</Button>
                <Button variant="secondary" autoFocus disabled={deleting === document.document_id} onClick={() => setConfirmDelete(null)}>Keep it</Button>
              </div>
            </div>
          </article> : <article className={document.can?.delete ? "document-row document-row--deletable" : "document-row"} key={document.document_id}>
            <span className="file-icon"><File size={19} /></span><div><strong title={document.filename}>{document.filename}</strong><span>{document.chunk_count} chunks · {formatBytes(document.size_bytes)} · v{document.latest_version}{document.collection_id && collectionName.has(document.collection_id) ? ` · ${collectionName.get(document.collection_id)}` : ""}</span></div>
            <span className={document.published_version ? "document-state" : "document-state document-state--draft"}>{document.published_version ? "Published" : "Draft"}</span>
            <Link className="button button--ghost" href={`/app/documents/${encodeURIComponent(document.document_id)}`} aria-label={`Version history of ${document.filename}`} title="Version history"><History size={16} aria-hidden="true" /></Link>
            {document.can?.delete && <Button variant="ghost" className="document-row__delete" onClick={() => setConfirmDelete(document.document_id)} disabled={deleting !== null} icon={<Trash2 size={16} aria-hidden="true" />} aria-label={`Delete ${document.filename}`} title="Delete this file" />}
          </article>)}
        </div> : !loaded ? <p className="muted">The document list could not be loaded. Use Refresh to try again.</p> : <div className="empty-state empty-state--small"><span><UploadCloud size={27} /></span><h3>No documents yet</h3><p>Upload your first document to ask questions about it.</p></div>}
      </section>
    </div>
    {library.error && <Notice tone="error">{library.error}</Notice>}
    <CollectionsPanel collections={library.collections} workspaces={library.workspaces} isAdmin={isAdmin} busyId={library.busy} documents={loaded ? documents : null} onMove={library.move} onMoveDocument={library.moveDocument}
      onMoved={(collection, workspace) => setNotice({ tone: "success", text: `The folder ${collection.name} was moved to ${workspace}.` })}
      onDocumentsMoved={(moved, collection, workspace) => { if (moved > 0) setNotice({ tone: "success", text: `${moved} ${moved === 1 ? "document was" : "documents were"} moved into ${collection} in ${workspace}.` }); void load(); void library.reload(); }}
      onFailed={(text) => setNotice({ tone: "error", text })} />
  </div>;
}
