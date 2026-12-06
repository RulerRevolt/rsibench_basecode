"""Base adapter contract for plugging any verifiable benchmark into RSI-Bench."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
import sqlite3
from typing import Any, Callable

from ..asset_store import AssetStore
from ..task_format import HarborTaskDir, HarborTaskSpec


TEXT_PREVIEW_CHARS = 1200
TABULAR_PREVIEW_CHARS = 1500
BINARY_SUMMARY_CHARS = 3500
SCRIPT_PREVIEW_CHARS = 2500
MAX_DETAILED_FILES = 40
SAMPLE_ROWS = 3
XLSX_MAX_SHEETS = 6
XLSX_PREVIEW_ROWS = 6
XLSX_FORMULA_SCAN_ROWS = 5000
TRUNCATED = "\n...[truncated]"

BINARY_SUFFIXES = {
    ".sqlite", ".sqlite3", ".db", ".duckdb", ".xlsx", ".xlsm", ".xls",
    ".parquet", ".zip", ".gz", ".tar",
}
TABULAR_SUFFIXES = {".csv", ".tsv", ".jsonl"}
BINARY_LABELS = {
    ".xls": "Excel 97-2003 workbook",
    ".parquet": "Apache Parquet file",
    ".zip": "ZIP archive",
    ".gz": "gzip archive",
    ".tar": "tar archive",
}
_SQLITE_MAGIC = b"SQLite format 3\x00"


def _bound(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - len(TRUNCATED)] + TRUNCATED


def _join_bounded(parts: list[str], limit: int, what: str) -> str:
    """Join whole parts while they fit, truncate the first misfit, and count the rest."""
    reserve = 48  # room for the "...[N more <what> omitted]" note
    out: list[str] = []
    used = 0
    for i, part in enumerate(parts):
        cost = len(part) + (1 if out else 0)
        if used + cost <= limit - reserve:
            out.append(part)
            used += cost
            continue
        room = limit - reserve - used - (1 if out else 0)
        if room > 80:
            out.append(_bound(part, room))
            i += 1
        if i < len(parts):
            out.append(f"...[{len(parts) - i} more {what} omitted]")
        break
    return _bound("\n".join(out), limit)


def _cell(value: Any) -> str:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<blob {len(bytes(value))} bytes>"
    text = repr(value) if isinstance(value, str) else str(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _rows_block(columns: list[str], rows: list[tuple]) -> str:
    lines = [f"    columns: {', '.join(columns)}"] if columns else []
    lines += [f"    row: ({', '.join(_cell(v) for v in row)})" for row in rows]
    return "\n".join(lines)


def _sniff(path: Path) -> bytes:
    with path.open("rb") as fh:
        return fh.read(4096)


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def summarize_sqlite(path: Path) -> str:
    uri = path.resolve().as_uri()
    con = sqlite3.connect(f"{uri}?mode=ro", uri=True)
    try:
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except sqlite3.Error:  # e.g. WAL database in a read-only directory
        con.close()
        con = sqlite3.connect(f"{uri}?mode=ro&immutable=1", uri=True)
    try:
        objects = con.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE type IN ('table', 'view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        parts = [f"SQLite database: {len(objects)} tables/views"]
        for kind, name, ddl in objects:
            ident = _quote_ident(name)
            try:
                count = con.execute(f"SELECT COUNT(*) FROM {ident}").fetchone()[0]
                cur = con.execute(f"SELECT * FROM {ident} LIMIT {SAMPLE_ROWS}")
                sample = _rows_block([d[0] for d in cur.description or []], cur.fetchall())
            except sqlite3.Error as exc:
                count, sample = "?", f"    (unreadable: {exc})"
            ddl_text = " ".join((ddl or f"{kind} {name}").split())
            parts.append(f"- {kind} {name} ({count} rows)\n    {_bound(ddl_text, 600)}\n{sample}")
        return _join_bounded(parts, BINARY_SUMMARY_CHARS, "tables")
    finally:
        con.close()


def summarize_duckdb(path: Path) -> str:
    try:
        import duckdb
    except ImportError:
        return "DuckDB database (duckdb module not installed; schema unavailable)"
    con = duckdb.connect(str(path), read_only=True)
    try:
        tables = con.execute(
            "SELECT table_schema, table_name, table_type FROM information_schema.tables "
            "WHERE table_schema NOT IN ('information_schema', 'pg_catalog') ORDER BY 1, 2"
        ).fetchall()
        parts = [f"DuckDB database: {len(tables)} tables/views"]
        for schema, name, kind in tables:
            ident = f"{_quote_ident(schema)}.{_quote_ident(name)}"
            try:
                cols = con.execute(f"DESCRIBE {ident}").fetchall()
                count = con.execute(f"SELECT COUNT(*) FROM {ident}").fetchone()[0]
                cur = con.execute(f"SELECT * FROM {ident} LIMIT {SAMPLE_ROWS}")
                sample = _rows_block([], cur.fetchall())
                col_text = ", ".join(f"{c[0]} {c[1]}" for c in cols)
            except duckdb.Error as exc:
                count, col_text, sample = "?", "", f"    (unreadable: {exc})"
            label = name if schema == "main" else f"{schema}.{name}"
            kind = "table" if kind.upper() == "BASE TABLE" else kind.lower()
            parts.append(
                f"- {kind} {label} ({count} rows)\n    columns: {_bound(col_text, 600)}"
                + (f"\n{sample}" if sample else "")
            )
        return _join_bounded(parts, BINARY_SUMMARY_CHARS, "tables")
    finally:
        con.close()


def _is_formula(value: Any) -> bool:
    return (isinstance(value, str) and value.startswith("=")) or type(value).__name__ in (
        "ArrayFormula", "DataTableFormula",
    )


def summarize_xlsx(path: Path) -> str:
    try:
        import openpyxl
    except ImportError:
        return "Excel workbook (openpyxl not installed; sheets unavailable)"
    wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        sheets = wb.worksheets
        parts = [f"Excel workbook: {len(sheets)} sheets ({', '.join(ws.title for ws in sheets)})"]
        total_formulas = 0
        for ws in sheets[:XLSX_MAX_SHEETS]:
            try:
                dims = ws.calculate_dimension()
            except ValueError:
                dims = "unknown"
            preview: list[str] = []
            formulas = scanned = 0
            partial = False
            for row in ws.iter_rows(values_only=True):
                scanned += 1
                formulas += sum(1 for v in row if _is_formula(v))
                if len(preview) < XLSX_PREVIEW_ROWS and any(v is not None for v in row):
                    while row and row[-1] is None:
                        row = row[:-1]
                    preview.append(f"    row {scanned}: ({', '.join(_cell(v) for v in row)})")
                if scanned >= XLSX_FORMULA_SCAN_ROWS:
                    partial = True
                    break
            total_formulas += formulas
            scope = f"first {scanned} rows" if partial else "sheet"
            parts.append(
                f"- sheet {ws.title!r} dims={dims} formulas={formulas} (in {scope})\n"
                + ("\n".join(preview) if preview else "    (empty)")
            )
        if len(sheets) > XLSX_MAX_SHEETS:
            parts.append(f"...[{len(sheets) - XLSX_MAX_SHEETS} more sheets not previewed]")
        parts.insert(1, "Formulas present: " + ("yes" if total_formulas else "none found"))
        return _join_bounded(parts, BINARY_SUMMARY_CHARS, "sheets")
    finally:
        wb.close()


def summarize_tabular(path: Path) -> str:
    lines: list[str] = []
    total = 0
    with path.open("rb") as fh:
        for raw in fh:
            total += 1
            if len(lines) < 6:
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                lines.append(text if len(text) <= 240 else text[:237] + "...")
    if path.suffix.lower() == ".jsonl":
        head = f"JSONL: {total} records"
        shown = lines[:5]
    else:
        head = f"{path.suffix.lower().lstrip('.').upper()}: {max(0, total - 1)} data rows + header"
        shown = lines
    return _bound("\n".join([head, *shown]), TABULAR_PREVIEW_CHARS)


def summarize_text(path: Path) -> str:
    with path.open("rb") as fh:
        raw = fh.read(TEXT_PREVIEW_CHARS * 4 + 4)
        more = bool(fh.read(1))
    content = raw.decode("utf-8", errors="replace")
    if len(content) > TEXT_PREVIEW_CHARS or more:
        return content[:TEXT_PREVIEW_CHARS] + TRUNCATED
    return content


def summarize_workspace_file(path: Path) -> tuple[str, str]:
    """Return `(kind_label, bounded_summary)` without ever dumping raw binary bytes."""
    suffix = path.suffix.lower()
    size = path.stat().st_size
    head = _sniff(path)
    handler: Callable[[Path], str] | None = None
    if head.startswith(_SQLITE_MAGIC):
        label, handler = "SQLite database", summarize_sqlite
    elif suffix == ".duckdb" or (suffix == ".db" and head[8:12] == b"DUCK"):
        label, handler = "DuckDB database", summarize_duckdb
    elif suffix in (".xlsx", ".xlsm") and head.startswith(b"PK"):
        label, handler = "Excel workbook", summarize_xlsx
    elif suffix in BINARY_SUFFIXES or b"\0" in head:
        label = BINARY_LABELS.get(suffix, "binary data")
        return label, f"{label}: {size} bytes (binary; content not shown)"
    elif suffix in TABULAR_SUFFIXES:
        return "tabular text", summarize_tabular(path)
    else:
        return "text", summarize_text(path)
    try:
        return label, handler(path)
    except Exception as exc:  # corrupt or unsupported file: report, never dump
        return label, f"{label}: {size} bytes (could not be summarized: {type(exc).__name__}: {exc})"[:600]


class BaseBenchmarkAdapter(ABC):
    """Interface each collaborator implements to onboard a benchmark vertical.

    Implementing a new benchmark vertical (e.g., tau2-bench, BFCL, BIRD-SQL,
    Terminal-Bench) only requires subclassing `BaseBenchmarkAdapter` and
    registering it in `ADAPTER_REGISTRY`.
    """

    domain: str = "generic"

    @abstractmethod
    def build_starter_seeds(self) -> list[HarborTaskSpec]:
        """Return validated G0 HarborTaskSpec starter seeds for this domain."""

    @abstractmethod
    def default_operators(self) -> list[dict[str, Any]]:
        """Return initial G0 structural evolution operators for this domain."""

    @abstractmethod
    def default_difficulty_guidance(self) -> str:
        """Return domain-specific guidance preventing grind/length inflation."""

    @staticmethod
    def _workspace_sources(task: HarborTaskDir) -> list[tuple[str, Path | None, str]]:
        """`(workspace-relative path, file or None, note)` for disk files and asset_refs."""
        sources: dict[str, tuple[Path | None, str]] = {}
        store = AssetStore()
        allowed = (task.path.resolve(), store.root)
        if task.workspace_dir.is_dir():
            for p in sorted(task.workspace_dir.rglob("*")):
                rel_path = p.relative_to(task.workspace_dir)
                if not p.is_file() or any(part.startswith(".env") for part in rel_path.parts):
                    continue
                if not any(p.resolve().is_relative_to(root) for root in allowed):
                    sources[rel_path.as_posix()] = (None, "symlink outside task; not shown")
                    continue
                sources[rel_path.as_posix()] = (p, "")
        refs = task.rsi_meta.get("asset_refs") or {}
        for key, ref in sorted(refs.items() if isinstance(refs, dict) else []):
            prefix, _, rel = str(key).partition("/")
            if prefix != "workspace" or not rel or rel in sources:
                continue
            sha = ref.get("sha256") if isinstance(ref, dict) else ref
            mode = ref.get("mode", "copy") if isinstance(ref, dict) else "copy"
            short = f"asset sha256:{str(sha)[:12]}, mode={mode}"
            try:
                sources[rel] = (store.get_path(sha), short)
            except (FileNotFoundError, ValueError, TypeError):
                sources[rel] = (None, f"{short}, blob missing from local asset store")
        return [(rel, path, note) for rel, (path, note) in sorted(sources.items())]

    def build_evolver_context(self, task: HarborTaskDir) -> str:
        """Summarize workspace assets & verifier contracts for the Evolver.

        Binary assets (SQLite/DuckDB/xlsx/...) and `workspace/` asset_refs are summarized
        as schema, counts, and samples; raw bytes are never inlined.
        """
        files = []
        sources = self._workspace_sources(task)
        for i, (rel, path, note) in enumerate(sources):
            if i >= MAX_DETAILED_FILES:
                rest = ", ".join(r for r, _, _ in sources[i:])
                files.append(_bound(f"...[{len(sources) - i} more files: {rest}]", 1500))
                break
            if path is None:
                files.append(f"### workspace/{rel} ({note})")
                continue
            try:
                kind, body = summarize_workspace_file(path)
                size = path.stat().st_size
            except OSError as exc:
                files.append(f"### workspace/{rel} (unreadable: {type(exc).__name__})")
                continue
            if kind == "text" and not note:
                files.append(f"### workspace/{rel}\n```\n{body}\n```")
            else:
                meta = ", ".join(x for x in (kind, f"{size} bytes", note) if x)
                files.append(f"### workspace/{rel} ({meta})\n```\n{body}\n```")
        ws_block = "\n\n".join(files) if files else "(empty workspace)"
        solve_text = _bound(task.solve_script_path.read_text(encoding="utf-8", errors="replace"),
                            SCRIPT_PREVIEW_CHARS)
        test_text = _bound(task.test_script_path.read_text(encoding="utf-8", errors="replace"),
                           SCRIPT_PREVIEW_CHARS)
        return (
            f"Domain: {self.domain}\n"
            f"Capability tag: {task.capability_tag}\n"
            f"Invariants: {task.capability_invariants}\n\n"
            f"## Workspace Files\n{ws_block}\n\n"
            f"## Current Oracle (solution/solve.sh)\n```bash\n{solve_text}\n```\n\n"
            f"## Current Verifier (tests/test.sh)\n```bash\n{test_text}\n```"
        )

    def create_tool_session(self, task: HarborTaskDir) -> Callable[[dict[str, Any]], str] | None:
        """Optional host-managed interactive tool session (e.g. hidden-rule black-box env)."""
        return None

    def load_external_seeds(self, source_path: Path, limit: int | None = None) -> list[HarborTaskSpec]:
        """Optional hook for collaborators to convert an external benchmark repo into HarborTaskSpecs."""
        raise NotImplementedError(
            f"{self.__class__.__name__} does not implement load_external_seeds(); "
            f"use build_starter_seeds() or override load_external_seeds() for {source_path}."
        )
