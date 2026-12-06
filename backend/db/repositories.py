import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from db.models import (
    Conversation,
    Document,
    DocumentChunk,
    Message,
    ProviderUsage,
    User,
    UserSession,
    UserSetting,
)
from services.rag_service import ChunkRecord


def _parse_iso_dt(raw: str | None) -> datetime:
    if not raw or not isinstance(raw, str):
        return datetime.now(UTC)
    try:
        cleaned = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt
    except ValueError:
        return datetime.now(UTC)


def serialize_message(msg: Message) -> dict[str, Any]:
    return {
        "id": msg.id,
        "role": msg.role,
        "content": msg.content,
        "toolsUsed": json.loads(msg.tools_used_json or "[]"),
        "sources": json.loads(msg.sources_json or "[]"),
        "documentCitations": json.loads(msg.document_citations_json or "[]"),
        "model": msg.model_used,
        "status": msg.status,
        "timestamp": msg.created_at.isoformat(),
        "editedAt": msg.edited_at.isoformat() if msg.edited_at else None,
    }


def serialize_conversation(conv: Conversation, include_messages: bool = True) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": conv.id,
        "clientMigrationId": conv.client_migration_id,
        "title": conv.title,
        "createdAt": conv.created_at.isoformat(),
        "updatedAt": conv.updated_at.isoformat(),
    }
    if include_messages:
        payload["messages"] = [
            serialize_message(m) for m in conv.messages if m.status == "complete"
        ]
    return payload


def create_user(session: Session, email: str, name: str, password_hash: str) -> User:
    user = User(email=email.strip().lower(), name=name.strip(), password_hash=password_hash)
    session.add(user)
    session.flush()
    setting = UserSetting(user_id=user.id)
    session.add(setting)
    session.flush()
    return user


def get_user_by_email(session: Session, email: str) -> User | None:
    stmt = select(User).where(User.email == email.strip().lower())
    return session.scalar(stmt)


def create_user_session(
    session: Session,
    user_id: str,
    token_hash: str,
    csrf_token: str,
    expires_at: datetime,
) -> UserSession:
    rec = UserSession(
        user_id=user_id,
        token_hash=token_hash,
        csrf_token=csrf_token,
        expires_at=expires_at,
    )
    session.add(rec)
    session.flush()
    return rec


def get_active_session(session: Session, token_hash: str) -> UserSession | None:
    now = datetime.now(UTC)
    stmt = (
        select(UserSession)
        .options(selectinload(UserSession.user))
        .where(
            UserSession.token_hash == token_hash,
            UserSession.revoked_at.is_(None),
        )
    )
    rec = session.scalar(stmt)
    if not rec:
        return None
    expires = rec.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if expires <= now:
        return None
    return rec


def revoke_session(session: Session, token_hash: str) -> None:
    stmt = select(UserSession).where(UserSession.token_hash == token_hash)
    rec = session.scalar(stmt)
    if rec and rec.revoked_at is None:
        rec.revoked_at = datetime.now(UTC)
        session.flush()


def list_conversations_for_user(session: Session, user_id: str) -> list[Conversation]:
    stmt = (
        select(Conversation)
        .options(selectinload(Conversation.messages))
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.updated_at.desc())
    )
    return list(session.scalars(stmt).all())


def get_conversation_for_user(session: Session, user_id: str, conv_id: str) -> Conversation | None:
    stmt = (
        select(Conversation)
        .options(selectinload(Conversation.messages))
        .where(Conversation.id == conv_id, Conversation.user_id == user_id)
    )
    return session.scalar(stmt)


def create_conversation(
    session: Session,
    user_id: str,
    title: str = "New Conversation",
    client_migration_id: str | None = None,
) -> Conversation:
    conv = Conversation(
        user_id=user_id,
        title=(title or "New Conversation").strip()[:200] or "New Conversation",
        client_migration_id=client_migration_id,
    )
    session.add(conv)
    session.flush()
    return conv


def rename_conversation_for_user(
    session: Session, user_id: str, conv_id: str, new_title: str
) -> Conversation | None:
    conv = get_conversation_for_user(session, user_id, conv_id)
    if not conv:
        return None
    conv.title = new_title.strip()[:200]
    conv.updated_at = datetime.now(UTC)
    session.flush()
    return conv


def delete_conversation_for_user(session: Session, user_id: str, conv_id: str) -> bool:
    conv = get_conversation_for_user(session, user_id, conv_id)
    if not conv:
        return False
    session.delete(conv)
    session.flush()
    return True


def add_message_to_conversation(
    session: Session,
    conversation: Conversation,
    role: str,
    content: str,
    tools_used: list[str] | None = None,
    sources: list[dict[str, str]] | None = None,
    document_citations: list[dict[str, Any]] | None = None,
    model_used: str | None = None,
    status: str = "complete",
) -> Message:
    msg = Message(
        conversation_id=conversation.id,
        role=role,
        content=content,
        tools_used_json=json.dumps(tools_used or []),
        sources_json=json.dumps(sources or []),
        document_citations_json=json.dumps(document_citations or []),
        model_used=model_used,
        status=status,
    )
    session.add(msg)
    conversation.updated_at = datetime.now(UTC)
    session.flush()
    return msg


def import_conversations_idempotent(
    session: Session,
    user_id: str,
    raw_conversations: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Atomically import client LocalStorage conversations with duplicate prevention.
    Deduplicates on (user_id, client_migration_id).
    """
    existing_ids = set(
        session.scalars(
            select(Conversation.client_migration_id).where(
                Conversation.user_id == user_id,
                Conversation.client_migration_id.is_not(None),
            )
        ).all()
    )

    imported = 0
    skipped = 0

    for item in raw_conversations:
        if not isinstance(item, dict):
            continue
        client_id = str(item.get("id") or item.get("clientMigrationId") or "").strip()[:120]
        if not client_id:
            continue
        if client_id in existing_ids:
            skipped += 1
            continue

        raw_msgs = item.get("messages")
        if not isinstance(raw_msgs, list):
            raw_msgs = []
        valid_msgs = [
            m
            for m in raw_msgs
            if isinstance(m, dict)
            and str(m.get("role", "")).lower() in ("user", "assistant")
            and isinstance(m.get("content"), str)
            and m["content"].strip()
        ]
        # Skip blank empty placeholder threads when migrating
        if not valid_msgs:
            skipped += 1
            continue

        title = str(item.get("title") or "Imported Conversation").strip()[:200] or "Imported Conversation"
        conv = Conversation(
            user_id=user_id,
            client_migration_id=client_id,
            title=title,
            created_at=_parse_iso_dt(item.get("createdAt")),
            updated_at=_parse_iso_dt(item.get("updatedAt")),
        )
        session.add(conv)
        session.flush()

        for m in valid_msgs:
            msg = Message(
                conversation_id=conv.id,
                role=str(m["role"]).lower(),
                content=m["content"].strip()[:15000],
                tools_used_json=json.dumps(m.get("toolsUsed") if isinstance(m.get("toolsUsed"), list) else []),
                sources_json=json.dumps(m.get("sources") if isinstance(m.get("sources"), list) else []),
                document_citations_json=json.dumps(
                    m.get("documentCitations") if isinstance(m.get("documentCitations"), list) else []
                ),
                status="complete",
                created_at=_parse_iso_dt(m.get("timestamp")),
            )
            session.add(msg)

        existing_ids.add(client_id)
        imported += 1

    session.flush()
    all_convs = list_conversations_for_user(session, user_id)
    return {
        "imported_count": imported,
        "skipped_count": skipped,
        "conversations": [serialize_conversation(c, include_messages=True) for c in all_convs],
    }


def record_provider_usage(
    session: Session,
    user_id: str | None,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    status: str = "success",
    error_code: str | None = None,
) -> None:
    rec = ProviderUsage(
        user_id=user_id,
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        status=status,
        error_code=error_code,
    )
    session.add(rec)
    session.flush()


def serialize_document(doc: Document, chunk_count: int | None = None) -> dict[str, Any]:
    return {
        "id": doc.id,
        "filename": doc.filename,
        "sha256_hash": doc.sha256_hash,
        "char_count": doc.char_count,
        "page_count": doc.page_count,
        "chunk_count": chunk_count if chunk_count is not None else len(doc.chunks),
        "createdAt": doc.created_at.isoformat(),
    }


def get_user_document_by_hash(session: Session, user_id: str, sha256_hash: str) -> Document | None:
    stmt = (
        select(Document)
        .options(selectinload(Document.chunks))
        .where(Document.user_id == user_id, Document.sha256_hash == sha256_hash)
    )
    return session.scalar(stmt)


def create_document_with_chunks(
    session: Session,
    user_id: str,
    filename: str,
    sha256_hash: str,
    char_count: int,
    page_count: int,
    chunks: list[ChunkRecord],
    conversation_id: str | None = None,
) -> Document:
    doc = Document(
        user_id=user_id,
        conversation_id=conversation_id,
        filename=filename,
        sha256_hash=sha256_hash,
        char_count=char_count,
        page_count=page_count,
    )
    session.add(doc)
    session.flush()

    for c in chunks:
        session.add(
            DocumentChunk(
                document_id=doc.id,
                user_id=user_id,
                chunk_index=c.chunk_index,
                page_number=c.page_number,
                char_start=c.char_start,
                char_end=c.char_end,
                token_estimate=c.token_estimate,
                content=c.content,
            )
        )
    session.flush()
    return doc


def list_documents_for_user(session: Session, user_id: str) -> list[Document]:
    stmt = (
        select(Document)
        .options(selectinload(Document.chunks))
        .where(Document.user_id == user_id)
        .order_by(Document.created_at.desc())
    )
    return list(session.scalars(stmt).all())


def get_document_chunks_for_user(session: Session, user_id: str, document_id: str) -> tuple[Document | None, list[ChunkRecord]]:
    stmt = (
        select(Document)
        .options(selectinload(Document.chunks))
        .where(Document.id == document_id, Document.user_id == user_id)
    )
    doc = session.scalar(stmt)
    if not doc:
        return None, []
    records = [
        ChunkRecord(
            chunk_index=c.chunk_index,
            page_number=c.page_number,
            char_start=c.char_start,
            char_end=c.char_end,
            token_estimate=c.token_estimate,
            content=c.content,
            filename=doc.filename,
            document_id=doc.id,
        )
        for c in doc.chunks
    ]
    return doc, records


def delete_document_for_user(session: Session, user_id: str, document_id: str) -> bool:
    stmt = select(Document).where(Document.id == document_id, Document.user_id == user_id)
    doc = session.scalar(stmt)
    if not doc:
        return False
    session.delete(doc)
    session.flush()
    return True
