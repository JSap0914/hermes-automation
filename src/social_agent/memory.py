from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .models import new_id, utc_now

SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|xox[baprs]-[A-Za-z0-9-]{8,}|[A-Z_]*(?:TOKEN|SECRET|PASSWORD)\s*[:=]\s*[^\s]+|BEGIN PRIVATE KEY)", re.I)
PII_RE = re.compile(r"([\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|\b\+?\d[\d -]{8,}\d\b)")


class MemoryError(RuntimeError):
    pass


def redact_secrets(text: str) -> tuple[str, bool]:
    redacted = SECRET_RE.sub("[REDACTED_SECRET]", text)
    return redacted, redacted != text


def sanitize_text(text: str) -> tuple[str, bool]:
    return redact_secrets(text)


def contains_pii(text: str) -> bool:
    return bool(PII_RE.search(text))


@dataclass(frozen=True)
class RedactionResult:
    text: str
    redaction_applied: bool


def scan_and_redact_secrets(text: str) -> RedactionResult:
    redacted, changed = redact_secrets(text)
    return RedactionResult(redacted, changed)


class WikiMemory:
    def __init__(self, wiki_dir: str | Path = "memory/wiki") -> None:
        self.wiki_dir = Path(wiki_dir)
        self.wiki_dir.mkdir(parents=True, exist_ok=True)

    def write_summary(self, page: str, summary: str, *, source_ids: list[str], confidence: str = "medium", retention: str = "standard", allowed_sinks: list[str] | None = None) -> Path:
        safe_page = slugify(page)
        redacted, changed = redact_secrets(summary)
        if contains_pii(redacted) and allowed_sinks and "public_post" in allowed_sinks:
            raise MemoryError("PII cannot be written to public-retrievable memory")
        body = (
            f"# {safe_page}\n\n"
            f"- updated_at: {utc_now()}\n"
            f"- source_ids: {', '.join(source_ids)}\n"
            f"- confidence: {confidence}\n"
            f"- retention: {retention}\n"
            f"- allowed_sinks: {', '.join(allowed_sinks or ['memory'])}\n"
            f"- redaction_applied: {str(changed).lower()}\n\n"
            f"## Summary\n\n{redacted}\n"
        )
        path = self.wiki_dir / f"{safe_page}.md"
        _atomic_write(path, body)
        return path

    def forget(self, page: str, reason: str = "operator request") -> Path:
        path = self.wiki_dir / f"{slugify(page)}.md"
        if path.exists():
            _atomic_write(path, path.read_text(encoding="utf-8") + f"\n\nTOMBSTONE: {reason}\n")
            return path
        return self.write_summary(f"{page}-tombstone", f"Forgotten: {reason}", source_ids=["operator"], confidence="high", retention="tombstone")

    def export_bundle(self, output: str | Path, include_raw: bool = False) -> Path:
        pages: dict[str, str] = {}
        for path in sorted(self.wiki_dir.glob("*.md")):
            text, _ = redact_secrets(path.read_text(encoding="utf-8"))
            pages[path.name] = text
        bundle = {"schema_version": 1, "created_at": utc_now(), "wiki_pages": pages}
        out = Path(output)
        out.write_text(json.dumps(bundle, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
        return out

    def import_bundle(self, input_path: str | Path, *, force: bool = False) -> list[Path]:
        data = json.loads(Path(input_path).read_text(encoding="utf-8"))
        if data.get("schema_version") != 1:
            raise MemoryError("unsupported memory bundle schema")
        written: list[Path] = []
        pages = data.get("wiki_pages", data.get("items", {}))
        if isinstance(pages, list):
            iterable = [(item.get("name", f"import-{i}.md"), item.get("text", "")) for i, item in enumerate(pages)]
        else:
            iterable = list(pages.items())
        for name, text in iterable:
            if contains_pii(text) or SECRET_RE.search(text):
                raise MemoryError(f"refusing unsafe memory page: {name}")
            path = self.wiki_dir / Path(name).name
            if path.exists() and not force:
                raise MemoryError(f"refusing to overwrite existing page without force: {name}")
            _atomic_write(path, text)
            written.append(path)
        return written


class MemoryStore(WikiMemory):
    def __init__(self, ledger=None, wiki_dir: str | Path = "memory/wiki") -> None:
        super().__init__(wiki_dir)
        self.ledger = ledger

    def write_memory(self, *, title: str, summary: str, source_ids: list[str], confidence: str = "medium", retention_class: str = "normal") -> Path:
        return self.write_summary(title, summary, source_ids=source_ids, confidence=confidence, retention=retention_class)

    def export_bundle(self, output: str | Path, include_raw: bool = False) -> Path:
        return super().export_bundle(output, include_raw=include_raw)

    def import_bundle(self, input_path: str | Path, *, force: bool = False) -> int:
        return len(super().import_bundle(input_path, force=force))


@dataclass(frozen=True)
class MemoryItem:
    path: Path


@dataclass(frozen=True)
class ImportResult:
    imported_count: int


class MemoryCompiler:
    def __init__(self, *, wiki_dir: str | Path, raw_dir: str | Path | None = None) -> None:
        self.wiki_dir = Path(wiki_dir)
        self.raw_dir = Path(raw_dir) if raw_dir is not None else self.wiki_dir.parent / "raw"
        self.wiki = WikiMemory(self.wiki_dir)
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    def write_memory_item(self, *, source_ids: list[str], text: str, confidence: str, retention_class: str, allowed_retrieval_sinks: list[str]) -> MemoryItem:
        path = self.wiki.write_summary("memory-" + "-".join(source_ids), text, source_ids=source_ids, confidence=confidence, retention=retention_class, allowed_sinks=allowed_retrieval_sinks)
        return MemoryItem(path)

    def forget(self, query: str) -> int:
        count = 0
        for path in self.wiki_dir.glob("*.md"):
            text = path.read_text(encoding="utf-8")
            if query in text:
                _atomic_write(path, text + "\nTOMBSTONE: forgotten by query.\n")
                count += 1
        if count == 0:
            self.wiki.forget(query)
            count = 1
        return count


def export_memory(*, wiki_dir: str | Path, output: str | Path) -> Path:
    return WikiMemory(wiki_dir).export_bundle(output)


def import_memory(*, input_path: str | Path, wiki_dir: str | Path, force: bool = False) -> ImportResult:
    return ImportResult(len(WikiMemory(wiki_dir).import_bundle(input_path, force=force)))


def slugify(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9가-힣_.-]+", "-", value.strip()).strip(".-")
    safe = safe.replace("..", "-")
    return safe or new_id("page")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
