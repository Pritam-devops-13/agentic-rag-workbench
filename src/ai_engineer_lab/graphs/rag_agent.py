"""Checkpointed LangGraph RAG workflow: retrieve, answer, cite, and evaluate."""

from __future__ import annotations

import argparse
import re
from collections.abc import Sequence
from typing import Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from ai_engineer_lab.clients.llm import get_llm_client, get_llm_model
from ai_engineer_lab.core.config import get_settings
from ai_engineer_lab.persistence import postgres_checkpointer
from ai_engineer_lab.rag import (
    HashingEmbedder,
    HybridSearch,
    HybridSearchResult,
    postgres_vector_store,
)

CITATION_PATTERN = re.compile(r"\[(\d+)]")
_TERM_PATTERN = re.compile(r"[a-z0-9]+")


class RagState(TypedDict, total=False):
    """Serializable state persisted by LangGraph for one RAG turn."""

    query: str
    retrieved: list[dict[str, Any]]
    draft_answer: str
    answer: str
    citations: list[dict[str, Any]]
    evaluation: dict[str, Any]


class Retriever(Protocol):
    def search(self, query: str, *, limit: int = 5) -> Sequence[HybridSearchResult]: ...


class AnswerGenerator(Protocol):
    def generate(self, query: str, context: str) -> str: ...


class OllamaAnswerGenerator:
    """Generate a grounded answer through the project's OpenAI-compatible client."""

    def generate(self, query: str, context: str) -> str:
        settings = get_settings()
        response = get_llm_client().chat.completions.create(
            model=get_llm_model(settings),
            temperature=0,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Answer only from the supplied context. Cite supporting passages inline "
                        "as [1], [2], and so on. If the context is insufficient, say so."
                    ),
                },
                {"role": "user", "content": f"Question: {query}\n\nContext:\n{context}"},
            ],
        )
        choices = getattr(response, "choices", None) or ()
        return (choices[0].message.content or "").strip() if choices else ""


def _serialize_result(result: HybridSearchResult, citation_number: int) -> dict[str, Any]:
    return {
        "citation_number": citation_number,
        "chunk_id": result.chunk_id,
        "text": result.text,
        "source": result.source,
        "chunk_index": result.chunk_index,
        "metadata": result.metadata,
        "fused_score": result.fused_score,
        "rerank_score": result.rerank_score,
    }


def build_graph(
    retriever: Retriever,
    *,
    generator: AnswerGenerator | None = None,
    checkpointer: Any | None = None,
    retrieval_limit: int = 5,
) -> Any:
    """Compile the RAG workflow with replaceable retrieval and generation boundaries."""
    answer_generator = generator or OllamaAnswerGenerator()

    def retrieve(state: RagState) -> dict[str, Any]:
        results = retriever.search(state["query"], limit=retrieval_limit)
        return {
            "retrieved": [
                _serialize_result(result, number) for number, result in enumerate(results, start=1)
            ]
        }

    def answer(state: RagState) -> dict[str, str]:
        retrieved = state.get("retrieved", [])
        if not retrieved:
            return {"draft_answer": "I could not find enough information in the knowledge base."}
        context = "\n\n".join(
            f"[{item['citation_number']}] {item['text']}\nSource: {item['source']}"
            for item in retrieved
        )
        return {"draft_answer": answer_generator.generate(state["query"], context)}

    def cite(state: RagState) -> dict[str, Any]:
        draft = state.get("draft_answer", "").strip()
        retrieved = state.get("retrieved", [])
        by_number = {item["citation_number"]: item for item in retrieved}
        referenced = list(dict.fromkeys(int(value) for value in CITATION_PATTERN.findall(draft)))
        valid_numbers = [number for number in referenced if number in by_number]
        citations = [
            {
                "number": number,
                "chunk_id": by_number[number]["chunk_id"],
                "source": by_number[number]["source"],
                "chunk_index": by_number[number]["chunk_index"],
            }
            for number in valid_numbers
        ]
        return {"answer": draft, "citations": citations}

    def evaluate(state: RagState) -> dict[str, dict[str, Any]]:
        retrieved = state.get("retrieved", [])
        answer_text = state.get("answer", "")
        referenced = [int(value) for value in CITATION_PATTERN.findall(answer_text)]
        available = {item["citation_number"] for item in retrieved}
        citation_validity = (
            sum(number in available for number in referenced) / len(referenced)
            if referenced
            else 0.0
        )
        query_terms = set(_TERM_PATTERN.findall(state["query"].lower()))
        answer_terms = set(_TERM_PATTERN.findall(answer_text.lower()))
        query_coverage = len(query_terms & answer_terms) / len(query_terms) if query_terms else 0.0
        return {
            "evaluation": {
                "retrieved_count": len(retrieved),
                "has_answer": bool(answer_text),
                "has_citations": bool(referenced),
                "citation_validity": round(citation_validity, 3),
                "query_term_coverage": round(query_coverage, 3),
            }
        }

    builder = StateGraph(RagState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("answer", answer)
    builder.add_node("cite", cite)
    builder.add_node("evaluate", evaluate)
    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "answer")
    builder.add_edge("answer", "cite")
    builder.add_edge("cite", "evaluate")
    builder.add_edge("evaluate", END)
    return builder.compile(checkpointer=checkpointer)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the checkpointed RAG workflow")
    parser.add_argument("query", help="Question to answer from documents in rag_chunks")
    parser.add_argument("--thread-id", default="rag-cli", help="Checkpoint conversation ID")
    parser.add_argument("--limit", type=int, default=5, help="Number of retrieved candidates")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be at least 1")

    with (
        postgres_vector_store(HashingEmbedder()) as store,
        postgres_checkpointer() as checkpointer,
    ):
        graph = build_graph(
            HybridSearch(store),
            checkpointer=checkpointer,
            retrieval_limit=args.limit,
        )
        state: RagState = graph.invoke(
            {"query": args.query},
            config={"configurable": {"thread_id": args.thread_id}},
        )

    print(state.get("answer", ""))
    if state.get("citations"):
        print("\nSources:")
        for citation in state["citations"]:
            print(f"[{citation['number']}] {citation['source']} (chunk {citation['chunk_index']})")
    print(f"\nEvaluation: {state.get('evaluation', {})}")


if __name__ == "__main__":
    main()
