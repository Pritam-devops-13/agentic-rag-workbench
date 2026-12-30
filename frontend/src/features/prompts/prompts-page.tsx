"use client";

import { ArrowLeft, LayoutGrid, List, Plus, RefreshCw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Notice } from "@/components/ui/notice";
import { PageHeading } from "@/components/ui/page-heading";
import { SearchField } from "@/components/ui/search-field";
import { usePromptLibrary } from "@/hooks/use-prompt-library";
import { useWorkspaceUser } from "@/hooks/use-workspace-user";
import { emptyPromptDraft } from "@/lib/prompt-draft";
import {
  ALL_CHIP,
  filterByChip,
  matchPrompts,
  promptChips,
  readPrefs,
  sortPrompts,
  writePrefs,
  type PromptLayout,
  type PromptPrefs,
  type PromptSort
} from "@/lib/prompt-library";
import type { PromptDraft } from "@/lib/types";

import { PromptCard, type PromptAction } from "./prompt-card";
import { PromptDetail } from "./prompt-detail";
import { PromptForm, type PromptFormMode } from "./prompt-form";

/** The prompt templates of this organization, and of the platform: read them and their versions, and (administrators)
 *  write, version, promote, preview and delete the organization's own. Who may change what is the API's decision. */
export default function PromptsPage() {
  const user = useWorkspaceUser();
  const canManage = user.features?.prompt_admin === true;
  const library = usePromptLibrary();
  const [selected, setSelected] = useState<string | null>(null);
  const [mode, setMode] = useState<"view" | PromptFormMode>("view");
  const [search, setSearch] = useState("");
  const [shown, setShown] = useState<number | "staging" | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  // What this browser remembered is read when the page first renders and written back whenever it changes.
  const [prefs, setPrefs] = useState<PromptPrefs>(readPrefs);
  const { layout, sort, chip } = prefs;
  const setLayout = (value: PromptLayout) => setPrefs((current) => ({ ...current, layout: value }));
  const setSort = (value: PromptSort) => setPrefs((current) => ({ ...current, sort: value }));
  const setChip = (value: string) => setPrefs((current) => ({ ...current, chip: value }));
  useEffect(() => writePrefs(prefs), [prefs]);

  const chips = useMemo(() => promptChips(library.prompts), [library.prompts]);
  // A remembered chip whose group has no templates any more (or that is not loaded yet) shows everything.
  const activeChip = chips.some((item) => item.key === chip) ? chip : ALL_CHIP;
  const visible = useMemo(() => sortPrompts(filterByChip(matchPrompts(library.prompts, search), activeChip), sort), [library.prompts, search, activeChip, sort]);
  const filtered = search.trim() !== "" || activeChip !== ALL_CHIP;
  const clearFilters = () => { setSearch(""); setChip(ALL_CHIP); };

  function select(name: string, startDelete = false) {
    setDeleting(startDelete ? name : null);
    setSelected(name);
    setMode("view");
    setShown(null);
    void library.open(name);
  }

  function act(name: string, action: PromptAction) {
    select(name, action === "delete");
    if (action === "customize") setMode("override");
    if (action === "version") setMode("version");
  }

  function back() {
    setSelected(null);
    setMode("view");
    setDeleting(null);
  }

  async function submit(name: string, draft: PromptDraft): Promise<boolean> {
    const adding = mode === "version";
    const ok = adding ? await library.addVersion(name, draft) : await library.create(name, draft);
    if (ok) {
      setSelected(name);
      setMode("view");
      setShown(adding ? "staging" : null);
    }
    return ok;
  }

  async function remove(name: string) {
    if (await library.remove(name)) back();
  }

  const detail = library.detail && library.detail.name === selected ? library.detail : null;
  const limits = library.options?.limits;
  const browsing = selected === null && mode === "view";

  return (
    <div className="page-stack">
      <PageHeading
        title="Prompts"
        description="Templates your organization can run in the prompt lab, and their versions."
        actions={<Button variant="secondary" onClick={() => void library.refresh()} disabled={library.loading || library.busy !== null} icon={<RefreshCw className={library.loading ? "spin" : ""} size={16} />}>Refresh</Button>}
      />
      {library.notice && <Notice tone={library.notice.tone} onDismiss={library.dismissNotice}>{library.notice.text}</Notice>}
      {library.error && <Notice tone="error">{library.error}</Notice>}

      {browsing ? (
        <>
          {chips.length > 2 && (
            <div className="agent-chips" role="group" aria-label="Where the template comes from">
              {chips.map((item) => (
                <button key={item.key} type="button" className="agent-chip" aria-pressed={item.key === activeChip} onClick={() => setChip(item.key)}>
                  {item.label}<span className="agent-chip__count" aria-label={`${item.count} ${item.count === 1 ? "template" : "templates"}`}>{item.count}</span>
                </button>
              ))}
            </div>
          )}

          {library.prompts.length > 0 && (
            <div className="agent-filters">
              <SearchField label="Search templates" value={search} onChange={setSearch} />
              <select className="agent-select" aria-label="Sort" value={sort} onChange={(event) => setSort(event.target.value as PromptSort)}>
                <option value="name">Name (A-Z)</option>
                <option value="updated">Recently updated</option>
                <option value="variables">Most variables</option>
              </select>
              <div className="segmented agent-filters__layout" role="group" aria-label="Layout">
                <button type="button" aria-pressed={layout === "grid"} aria-label="Grid view" title="Grid view" onClick={() => setLayout("grid")}><LayoutGrid size={16} aria-hidden="true" /></button>
                <button type="button" aria-pressed={layout === "list"} aria-label="List view" title="List view" onClick={() => setLayout("list")}><List size={16} aria-hidden="true" /></button>
              </div>
              {canManage && <Button onClick={() => { setSelected(null); setMode("create"); }} disabled={library.busy !== null} icon={<Plus size={16} />}>New template</Button>}
            </div>
          )}

          {library.loading && !library.prompts.length ? (
            <p role="status">Loading templates…</p>
          ) : visible.length ? (
            <ul className={`agent-cards agent-cards--${layout}`} aria-label="Templates">
              {visible.map((item) => <PromptCard key={item.name} prompt={item} canManage={canManage} layout={layout} onAction={act} />)}
            </ul>
          ) : library.prompts.length ? (
            <div className="agent-empty" role="status">
              <p className="muted">No template matches.</p>
              {filtered && <Button variant="secondary" onClick={clearFilters}>Clear filters</Button>}
            </div>
          ) : library.error ? null : (
            <div className="agent-empty" role="status">
              <h2>No templates yet</h2>
              <p className="muted">{canManage ? "Write the first one to use it in the prompt lab." : "Administrators can create templates."}</p>
              {canManage && <Button onClick={() => setMode("create")} disabled={library.busy !== null} icon={<Plus size={16} />}>New template</Button>}
            </div>
          )}
        </>
      ) : (
        <div className="prompt-detail-page">
          <Button variant="ghost" onClick={back} icon={<ArrowLeft size={16} />}>Back to templates</Button>
          {mode === "create" ? (
            <section className="workflow-panel" aria-label="New template">
              <h2>New template</h2>
              <PromptForm key="create" mode="create" initial={emptyPromptDraft()} limits={limits} busy={library.busy === "new"} onSubmit={submit} onCancel={back} />
            </section>
          ) : (mode === "version" || mode === "override") && detail ? (
            <section className="workflow-panel" aria-label={mode === "version" ? `New version of ${detail.name}` : `Customize ${detail.name}`}>
              <h2>{mode === "version" ? `New version of ${detail.name}` : `Customize ${detail.name} for your organization`}</h2>
              <PromptForm key={`${mode}:${detail.name}`} mode={mode} name={detail.name} initial={{ template: detail.template, description: detail.description }} limits={limits} busy={library.busy === (mode === "version" ? detail.name : "new")} onSubmit={submit} onCancel={() => setMode("view")} />
            </section>
          ) : library.detailLoading ? (
            <p role="status">Opening template…</p>
          ) : library.detailError ? (
            <div className="workflow-panel"><Notice tone="error">{library.detailError}</Notice>{selected && <Button variant="secondary" onClick={() => void library.open(selected)}>Try again</Button>}</div>
          ) : detail ? (
            <section className="workflow-panel">
              <PromptDetail
                key={detail.name}
                detail={detail}
                canManage={canManage}
                busy={library.busy !== null}
                shown={shown}
                onShow={setShown}
                onNewVersion={() => setMode("version")}
                onCustomize={() => setMode("override")}
                startConfirming={deleting === detail.name}
                onDelete={() => void remove(detail.name)}
                onPromote={(version) => void library.promote(detail.name, version)}
              />
            </section>
          ) : null}
        </div>
      )}
      {!canManage && library.prompts.length > 0 && <p className="muted">Administrators can create and change templates.</p>}
    </div>
  );
}
