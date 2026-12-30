# Document conversations: questions to your documents, kept

A question asked on the Documents screen is saved, with its answer and the sources it used, as a **conversation about
documents**. It lives in the same PostgreSQL tables as chats and agent runs (`chat_conversations`, `chat_messages`), with the
same privacy and retention, but it is a separate kind and is listed apart. (`docs/` is gitignored; this file is local.)

## What the person sees

The Documents screen has two tabs, like the chat: **New chat** (ask, with a model picker) and **History** (past questions,
newest first, with search, load more and delete). History lists only questions about documents: the server filters by
`kind=documents`, and the screen drops anything else it is handed (a chat or agent run), so a chat can never be continued from here
as a document question. Opening a past conversation puts its questions on the first tab and the next
question joins it. Questions are shown newest first, under the form. "Start a new chat" leaves the open conversation.

## How the two kinds are kept apart

| Where | Rule |
|---|---|
| `chat_conversations.origin`, `chat_messages.source` | A third value, `documents`, next to `chat` and `agent` |
| `GET /conversations`, `/conversations/page` | `kind=chat` (default) lists chats and agent runs and **never** documents; `kind=documents` lists only those |
| `/chat`, the agent route | A documents conversation answers "not found", like one that does not exist |
| `/rag/query` | A chat or agent conversation answers "not found" |
| Sharing (`/members`, `/groups`) | Refused with 422: a documents conversation is private to its owner. `can.share` is false |

A conversation is born as `documents` (the id the first answer is saved under), so even if saving its first turn fails it is
never listed among the chats.

## The request

`POST /rag/query` takes `save_history` (default false) and `conversation_id` (32 hex characters; leave out for a new one), and
answers with `history_saved`, `conversation_id`, `message_seq`, `title_pending`. The Documents screen always sends
`save_history: true`. Channels answer through the same function and are unchanged: saving happens in `query_documents`, not in
`answer_question`.

- A conversation that cannot take the turn (not the caller's, not about documents, full at `chat_history_max_messages`) is
  refused **before** the model is asked: 404 or 409.
- A person who may not keep conversations, a database that is down, or a save that fails: the question is **still answered**,
  and `history_saved` is `false`. The screen says the answer was not saved.

## What an answer used

Under each answer the screen shows what it used, as the chat does: `model · 750 tokens (700 sent, 50 written) · 2.1s`. Above the
answers, once any answer has reported tokens, a line says what the conversation has used so far: `This chat: 2 answers · 1,070 tokens`.

`POST /rag/query` answers with `input_tokens`, `output_tokens`, `total_tokens`, `latency_s` and `cost_usd`. A provider that sends
no usage gives `null` tokens (not zero), and the screen then shows no tokens and does not count that answer. `cost_usd` is `null`
when the model has no price in `LLM_PRICING` (the screen does not show cost). With `save_history`, the same keys are stored in the
answer's metadata, so an answer opened from History shows its numbers; one saved before this change shows only its model.

## How the answer reads: the reply style

Next to the model picker is a **Reply style** button. It opens the chat's own cards and sliders: **Standard** (the default),
Precise, Balanced, Creative and Custom (creativity, variety of wording, reply length). The choice is remembered in the browser.

| Choice | What the model is asked |
|---|---|
| Standard | What documents always did: temperature 0, no length limit, no extra wording. The request carries no style. |
| Precise / Balanced / Creative | The server's preset (`core/reply_style.py`): its numbers, and for Precise and Creative a sentence on how to write. A model's `LLM_MIN_OUTPUT_TOKENS` raises a preset's length limit, never lowers it. |
| Custom | The person's three values, each within the server's ranges, the length held to `CHAT_MAX_OUTPUT_TOKENS`. |

A style changes how the answer is written, never what it may stand on: its wording is added **after** the grounding rules ("answer
only from the supplied context, cite with [n]"), which stay first. Which passages are retrieved does not depend on the style.

The call is made by `clients/style_call.py`, the same rules the chat's stream follows: a model that takes only one of temperature
and top p is asked again without top p; one that wants `max_completion_tokens` is asked that way; one that takes no length limit
is asked without it. What was left out comes back as `style_ignored`, and the screen says so.

**A cut-off or empty answer.** `incomplete` is `length` (it stopped at the limit, mid-sentence) or `empty` (no text came back: a model
that thinks first can spend its whole limit on that). The screen says which, with the limit. A cut-off answer is still saved; an
empty one is shown with its reason and **not** saved (it would only put a blank in the conversation). A short Custom length makes a
cut-off likely, which is why the slider says so.

Under each answer the style is named after the model: `claude-haiku-5-5 · Precise · 750 tokens (700 sent, 50 written) · 2.1s`.
It is stored with a saved answer, so History shows it. The style does not change how many tokens are *sent*: those come from the
passages retrieved (`top_k`), and the reply length limit only bounds what is written back.

## What is stored, and what is not

The question, the answer (redacted when `chat_history_redact_stored` is on), the model, the tokens, time and cost it used, the
MLflow trace and run ids, the corpus change number, and for each source: file name, location, page, version, document id and whether the answer cites it.
**Not the passage text** (as in a channel): a past answer's sources open the document, they do not reproduce it. A source
row from History says so when expanded.

## A follow-up is understood and searched where the conversation has been looking

The earlier questions are **not** sent to the model as memory (an answer is always drawn from the documents alone). But a follow-up
such as "Give me only the key facts", asked after a question about the Apple profile, has no subject of its own: searched across
every document the person may read, it matched an unrelated paper as well and the answer mixed the two. Two things fix that
(`rag/thread_focus.py`, wired in `api/document_routes.py`), and neither widens what anyone may read:

1. **The question is made to stand on its own.** One short model call (a couple of hundred tokens in, a sentence out, temperature 0)
   fills in what the follow-up leaves out: "key facts" becomes "Key facts about Apple Inc.". It is made only for a follow-up
   (a saved conversation with an answered question), never for a first question or a channel. The person's own words stay the
   question; the rewrite is what the search uses, and the prompt adds "In the context of this conversation, the question means: ...".
   The rewrite is screened like a question (a rewrite the guardrails would refuse is dropped) and its tokens are added to the
   answer's usage. If the call fails, the question is used as written.
2. **The conversation's documents are searched first, and are not the only place looked in.** They are the files the last 3
   answers cited (at most 5; a passage the answer did not cite does not count), read from what the server saved, never from the
   request. They are searched with `TenantPgVectorStore.focused_on`, which can only narrow inside the view the route already
   limited to what the person may read (a deleted, moved or restricted file simply is not found).
   * If their best passage covers at least `RAG_FOCUS_MIN_SCORE` (default 0.3) of the question's content words, the answer is
     drawn from them **and from any other document that matches too** (`merge_focus` in `rag/thread_focus.py`): everything the
     person may read is searched as well, a passage from outside the thread joins only if it clears the same bar itself, and all
     are ranked by relevance (the thread's passage first on a tie). So "compare Apple with Microsoft" after an Apple chat sees
     both, and a thread cannot hold a question that matches another file better.
   * If nothing in them clears the bar, the question has moved on and **everything the person may read is searched**, as for a
     first question, and the answer says so.

What the screen shows: under the question, "Understood as: ..." when it was rewritten; under the answer, "Searched only in this
chat's documents: a.pdf.", "Searched this chat's documents first (a.pdf) and added other documents that also matched." or "Nothing
relevant in this chat's documents, so all your documents were searched."; above the next
question, "Follow-up questions search first in a.pdf. Other documents join when they match too, or take over when nothing there
fits." with a **Search all documents**
button (the request then carries `search_all: true`, for as long as it is on, in this chat only). The files named on screen follow
the same rule as the server's, from the answers shown; the server decides from its own record.

Settings: `RAG_THREAD_FOCUS` (default true; false means no rewrite and no narrowing, every question searched on its own words) and
`RAG_FOCUS_MIN_SCORE` (0 to 1; lower stays in the thread longer and lets weaker matches in, higher leaves it sooner and is
stricter). The score is the local reranker's: the share of the question's content words found in the passage, so it is a word
match, not meaning. The default 0.3 has not been tuned on real conversations. Cost of a follow-up: one short rewrite call, and
two searches (the thread's documents, then everything); the query is embedded for each, free with the local hashing embedder but
a paid call per search if a hosted embedder is ever used for queries (cache the vector then).

Stored with the answer (`chat_messages.metadata`): `understood_as`, `searched_in`, `focus_missed`, `widened`; they are shown again when a
past conversation is opened. Tests: `tests/unit/test_thread_focus.py`, `tests/integration/test_tenant_focus.py`.

## Setting it up on an existing database

`ChatStore.setup()` widens the two CHECK constraints (`chat_conversations_origin_check`, `chat_messages_source_check`) when they
still list only `chat` and `agent`: drop and re-add as `NOT VALID` (no table scan, new rows are still checked), once, under the
setup advisory lock. Nothing to run by hand.

## Stop words and the hashing embedder

The local reranker and the hashing embedder leave out stop words (`rag/stopwords.py`), so "what about CampusMind?" is a query
about CampusMind. The embedder's model id became `HashingEmbedder-v2:128`: vectors already stored carry the old id and are
**not reused** when a changed version of a document is uploaded (it is embedded again). Documents that are not re-uploaded keep
their old vectors until they are; the full-text search and the reranker do not depend on those.
