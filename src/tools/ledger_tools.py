"""Read-only SQL guardrail and parameterized ledger & policy retrieval tools."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from src.data.init_db import connect_readonly

try:
    import sqlglot
except ImportError:  # pragma: no cover
    sqlglot = None

FORBIDDEN_SQL_KEYWORDS = {
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "ALTER",
    "ATTACH",
    "DETACH",
    "COPY",
    "CREATE",
    "PRAGMA",
    "VACUUM",
    "REPLACE",
    "TRUNCATE",
    "EXEC",
    "EXECUTE",
    "GRANT",
    "REVOKE",
}

ALLOWED_TABLES = {"settlements", "transactions", "fee_documents", "compiled_rules"}


def validate_readonly_sql(sql: str) -> str:
    """Validate that `sql` is a single read-only SELECT or WITH query."""
    cleaned = (sql or "").strip()
    if not cleaned:
        raise ValueError("SQL query must not be empty.")
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if ";" in cleaned:
        raise ValueError("Multiple SQL statements are not permitted.")
    if "--" in cleaned or "/*" in cleaned or "*/" in cleaned:
        raise ValueError("SQL comments are not permitted in agent queries.")

    upper = cleaned.upper()
    if not (upper.startswith("SELECT ") or upper.startswith("WITH ")):
        raise ValueError("Only read-only SELECT or WITH queries are permitted.")

    tokens = set(re.findall(r"\b[A-Z_]+\b", upper))
    blocked = tokens & FORBIDDEN_SQL_KEYWORDS
    if blocked:
        raise ValueError(f"Disallowed SQL keywords detected: {sorted(blocked)}")

    if sqlglot is not None:
        parsed = sqlglot.parse_one(cleaned, read="sqlite")
        if parsed.key.lower() not in {"select", "union", "with"}:
            raise ValueError(f"Unsupported SQL statement type: {parsed.key}")

    return cleaned


def query_ledger_sql(
    sql: str,
    *,
    params: tuple[Any, ...] = (),
    db_path: Path | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """Execute a validated read-only SQL query against the ledger database."""
    safe_sql = validate_readonly_sql(sql)
    con = connect_readonly(db_path)
    try:
        cursor = con.execute(safe_sql, params)
        columns = [desc[0] for desc in (cursor.description or [])]
        rows = [dict(row) for row in cursor.fetchmany(max(1, min(limit, 500)))]
        return {
            "ok": True,
            "columns": columns,
            "row_count": len(rows),
            "rows": rows,
        }
    finally:
        con.close()


def retrieve_fee_policies(query: str = "", *, db_path: Path | None = None) -> list[dict[str, str]]:
    """Retrieve relevant fee schedule and SLA policy documents ordered by keyword relevance."""
    con = connect_readonly(db_path)
    try:
        docs = [dict(r) for r in con.execute("SELECT id, title, text FROM fee_documents ORDER BY id").fetchall()]
    finally:
        con.close()

    terms = [t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(t) > 2]
    if not terms:
        return docs

    scored: list[tuple[int, dict[str, str]]] = []
    for doc in docs:
        haystack = f"{doc['title']} {doc['text']}".lower()
        hits = sum(1 for t in terms if t in haystack)
        scored.append((hits, doc))

    scored.sort(key=lambda item: item[0], reverse=True)
    matched = [doc for hits, doc in scored if hits > 0]
    return matched if matched else docs
