# Local Zero-Cost RAG Pipeline

Askio runs a lightweight, pure-Python RAG pipeline that requires **₹0 embedding APIs** and fits comfortably inside Render's `512 MB` RAM free tier without PyTorch/GPU binaries.

## Pipeline Architecture

```mermaid
flowchart LR
    UP["Upload (PDF/TXT/MD/CSV/JSON)"] --> VAL["Magic-Byte, Size & 50-Page Validation"]
    VAL --> EXT["Page-Attributed Text Extraction + SHA-256 Hash"]
    EXT --> DUP{"Duplicate Hash?"}
    DUP -->|Yes| REUSE["Reuse Existing Document ID"]
    DUP -->|No| CHK["Sliding-Window Chunker (800 chars, 150 overlap)"]
    CHK --> DB[("DocumentChunks Metadata")]
    Q["User Query"] --> BM25["Local BM25 + Term Coverage Scorer"]
    DB --> BM25
    BM25 --> THR{"Score >= 0.15?"}
    THR -->|Yes| TOP["Top-5 Chunks (<= 4,500 chars) + Page Citations"]
    THR -->|No| EMPTY["No Matching Excerpt Notice (Zero Fabrication)"]
```

## Retrieval Parameters (`backend/services/rag_service.py`)

- **Chunking:** `CHUNK_SIZE_CHARS = 800`, `CHUNK_OVERLAP_CHARS = 150`, `MAX_CHUNKS_PER_DOC = 120`, aligned on whitespace/sentence boundaries.
- **Metadata Saved:** `document_id`, `user_id`, `filename`, `sha256_hash`, `page_number`, `chunk_index`, `char_start`, `char_end`, `token_estimate`.
- **Ranking Formula:** Hybrid blend `0.55 * query_term_coverage + 0.45 * normalized_BM25` (`k1=1.5`, `b=0.75`).
- **Thresholds & Context Cap:** `DEFAULT_TOP_K = 5`, `MIN_RELEVANCE_SCORE = 0.15`, `MAX_CONTEXT_CHARS = 4500`.
- **Attribution:** Responses return `document_citations` arrays displaying document filename, page number, score, and excerpt in the UI.
