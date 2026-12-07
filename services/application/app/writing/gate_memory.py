"""Approved character observations for the candidate being checked."""

from __future__ import annotations

import logging
import re
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import replace

from services.application.app.analysis.known_names import CHARACTER_LABEL_WORDS
from services.application.app.analysis.models import AnalysisCandidateType
from services.application.app.context_search.models import ContextItem, ContextPackage
from services.application.app.context_search.service import canonical_memory_item
from services.application.app.indexing.service import MEMORIES_COLLECTION
from services.application.app.memory.models import MemoryEntry, MemoryStatus
from services.application.app.memory.scope import character_key, normalize_name
from services.application.app.memory.service import MemoryService


_LOGGER = logging.getLogger(__name__)

# Recognize attached Korean particles without treating a name as an arbitrary
# substring of a longer word or name. A plain name can also end at punctuation.
_NAME_END = (
    r"(?:은|는|이|가|을|를|에|에서|에게|한테|께|와|과|랑|이랑|도|만|의|로|으로|"
    r"부터|까지|처럼|보다|에게서|한테서|에게는|에게도|에게만|이라|라고|이라고|라는|이라는)?(?!\w)"
)


def _round_robin(groups: Iterable[Iterable[MemoryEntry]]) -> Iterator[MemoryEntry]:
    pending = deque(iter(group) for group in groups)
    while pending:
        group = pending.popleft()
        entry = next(group, None)
        if entry is not None:
            yield entry
            pending.append(group)


def _matched_groups(
    text: str, entries: Iterable[MemoryEntry], included_ids: set[str], project_id: str,
) -> list[list[MemoryEntry]]:
    mentions: dict[str, int | None] = {}
    groups: dict[str, tuple[int, list[MemoryEntry]]] = {}
    text = text.casefold()
    for entry in entries:
        if (entry.project_id != project_id or entry.status is not MemoryStatus.CANONICAL
                or entry.memory_type is not AnalysisCandidateType.CHARACTER_OBSERVATION
                or entry.id in included_ids):
            continue
        key = character_key(entry.payload)
        if key is None:
            continue
        name = normalize_name(entry.payload["name"])
        if name in CHARACTER_LABEL_WORDS:
            continue
        if name not in mentions:
            pattern = r"[^\S\r\n]*".join(re.escape(letter) for letter in name)
            match = re.search(rf"(?<!\w){pattern}{_NAME_END}", text)
            mentions[name] = match.start() if match else None
        start = mentions[name]
        if start is not None:
            groups.setdefault(key, (start, []))[1].append(entry)
    return [entries for _, entries in sorted(groups.values(), key=lambda group: group[0])]


def _by_aspect(entries: Iterable[MemoryEntry]) -> Iterator[MemoryEntry]:
    # Keep a turn for old or unclassified observations. Tags guide coverage
    # within a character; no observation is disqualified by its tag.
    buckets: dict[str, list[MemoryEntry]] = {"": []}
    for entry in entries:
        aspect = entry.payload.get("aspect")
        label = " ".join(aspect.casefold().split()) if isinstance(aspect, str) else ""
        buckets.setdefault(label, []).append(entry)
    return _round_robin(buckets.values())


def add_character_evidence(
    package: ContextPackage, candidate_text: str, memory: MemoryService,
) -> ContextPackage:
    budget = package.context_budget
    if budget is None or package.token_estimate_total >= budget.max_tokens:
        return package
    try:
        entries = memory.list_memories(project_id=package.project_id)
    except Exception:
        # This is supplementary to the normal canonical search, whose
        # availability policy already permits an incomplete context package.
        _LOGGER.warning("Could not load supplementary character memories for writing gate")
        return package

    existing_ids = {
        item.pointer.document_id for item in package.macro_items + package.micro_evidence
        if item.pointer.collection == MEMORIES_COLLECTION
    }
    groups = _matched_groups(candidate_text, entries, existing_ids, package.project_id)
    additions: list[ContextItem] = []
    total = package.token_estimate_total
    for entry in _round_robin(_by_aspect(group) for group in groups):
        item = canonical_memory_item(entry)
        if total + item.token_estimate <= budget.max_tokens:
            additions.append(item)
            total += item.token_estimate
    if not additions:
        return package
    return replace(package, micro_evidence=package.micro_evidence + tuple(additions),
                   token_estimate_total=total)
