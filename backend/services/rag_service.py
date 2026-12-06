import math
import re
from dataclasses import dataclass
from typing import Any

CHUNK_SIZE_CHARS = 800
CHUNK_OVERLAP_CHARS = 150
MAX_CHUNKS_PER_DOC = 120
DEFAULT_TOP_K = 5
MIN_RELEVANCE_SCORE = 0.15
MAX_CONTEXT_CHARS = 4500

_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "had",
        "has", "have", "he", "her", "his", "how", "i", "in", "is", "it", "its", "of",
        "on", "or", "our", "she", "that", "the", "their", "them", "there", "these",
        "they", "this", "to", "was", "we", "were", "what", "when", "where", "which",
        "who", "will", "with", "you", "your",
    }
)
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


@dataclass(frozen=True)
class ChunkRecord:
    chunk_index: int
    page_number: int
    char_start: int
    char_end: int
    token_estimate: int
    content: str
    filename: str = "uploaded_document"
    document_id: str | None = None


def tokenize_for_retrieval(text: str) -> list[str]:
    """Lowercase alphanumeric tokenizer stripping common English stopwords."""
    tokens = _TOKEN_RE.findall((text or "").lower())
    filtered = [t for t in tokens if t not in _STOPWORDS]
    return filtered or tokens


def chunk_pages(
    pages: list[dict[str, Any]],
    filename: str = "uploaded_document",
    chunk_size: int = CHUNK_SIZE_CHARS,
    chunk_overlap: int = CHUNK_OVERLAP_CHARS,
    max_chunks: int = MAX_CHUNKS_PER_DOC,
) -> list[ChunkRecord]:
    """
    Split extracted pages into overlapping character windows aligned on whitespace/sentence boundaries.
    """
    chunks: list[ChunkRecord] = []
    step_base = max(100, chunk_size - chunk_overlap)
    global_offset = 0

    for page in pages:
        page_num = int(page.get("page_number", 1))
        text = (page.get("text") or "").strip()
        if not text:
            continue

        start = 0
        n = len(text)
        while start < n and len(chunks) < max_chunks:
            end = min(n, start + chunk_size)
            if end < n:
                # Prefer breaking at newline or space inside trailing 160 chars
                window = text[start:end]
                break_pos = max(window.rfind("\n"), window.rfind(". "), window.rfind(" "))
                if break_pos > chunk_size // 2:
                    end = start + break_pos + 1

            piece = text[start:end].strip()
            if piece:
                chunks.append(
                    ChunkRecord(
                        chunk_index=len(chunks),
                        page_number=page_num,
                        char_start=global_offset + start,
                        char_end=global_offset + end,
                        token_estimate=max(1, len(piece) // 4 + 1),
                        content=piece,
                        filename=filename,
                    )
                )

            if end >= n:
                break
            next_start = max(start + 1, end - chunk_overlap)
            if next_start <= start:
                next_start = start + step_base
            start = next_start

        global_offset += n + 2
        if len(chunks) >= max_chunks:
            break

    return chunks


def retrieve_relevant_chunks(
    query: str,
    chunks: list[ChunkRecord],
    top_k: int = DEFAULT_TOP_K,
    min_score: float = MIN_RELEVANCE_SCORE,
    max_context_chars: int = MAX_CONTEXT_CHARS,
) -> list[dict[str, Any]]:
    """
    Zero-cost local hybrid BM25 + query term coverage retriever.
    Returns scored citations ordered by relevance above `min_score`, bounded by `max_context_chars`.
    """
    if not chunks or not query or not query.strip():
        return []

    query_terms = tokenize_for_retrieval(query)
    if not query_terms:
        return []

    unique_q_terms = list(dict.fromkeys(query_terms))
    doc_tokens_list = [tokenize_for_retrieval(c.content) for c in chunks]
    num_docs = len(chunks)
    avg_dl = sum(len(t) for t in doc_tokens_list) / max(1, num_docs)

    # Document frequencies for IDF
    df: dict[str, int] = {}
    for q_term in unique_q_terms:
        df[q_term] = sum(1 for dt in doc_tokens_list if q_term in dt)

    k1 = 1.5
    b = 0.75
    raw_scored: list[tuple[float, float, ChunkRecord]] = []

    for chunk, d_tokens in zip(chunks, doc_tokens_list, strict=True):
        if not d_tokens:
            continue
        tf_counts: dict[str, int] = {}
        for tok in d_tokens:
            tf_counts[tok] = tf_counts.get(tok, 0) + 1

        dl = len(d_tokens)
        bm25 = 0.0
        matched = 0
        for q_term in unique_q_terms:
            freq = tf_counts.get(q_term, 0)
            if freq == 0:
                continue
            matched += 1
            idf = math.log(1.0 + (num_docs - df[q_term] + 0.5) / (df[q_term] + 0.5))
            denom = freq + k1 * (1.0 - b + b * (dl / max(1.0, avg_dl)))
            bm25 += idf * ((freq * (k1 + 1.0)) / denom)

        if matched == 0:
            continue

        coverage = matched / len(unique_q_terms)
        # Normalized blend into [0, 1+] so threshold is interpretable regardless of corpus size
        norm_score = round(0.55 * coverage + 0.45 * min(1.0, bm25 / max(1.0, len(unique_q_terms) * 1.4)), 4)
        if norm_score >= min_score:
            raw_scored.append((norm_score, coverage, chunk))

    raw_scored.sort(key=lambda item: (item[0], item[1], -item[2].chunk_index), reverse=True)

    selected: list[dict[str, Any]] = []
    used_chars = 0
    for score, _cov, chunk in raw_scored[:top_k]:
        if used_chars + len(chunk.content) > max_context_chars and selected:
            break
        used_chars += len(chunk.content)
        excerpt = chunk.content[:240] + ("..." if len(chunk.content) > 240 else "")
        selected.append(
            {
                "document_id": chunk.document_id,
                "filename": chunk.filename,
                "page_number": chunk.page_number,
                "chunk_index": chunk.chunk_index,
                "score": score,
                "content": chunk.content,
                "excerpt": excerpt,
            }
        )

    return selected
