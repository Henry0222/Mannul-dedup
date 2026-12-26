"""Apply complete DeepSeek keyword groups to the 1.x project rules."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from itertools import combinations

from .ai_vocabulary import Suggestion, stage_suggestions
from .deepseek import DeepSeekError
from .vocabulary import _compile, _key, _parts, merge_vocabulary


MAX_GROUP_TERMS = 24
MAX_BATCH_TERMS = 48
QUALIFIERS = {"2d", "3d", "4d", "full", "partial", "static", "dynamic", "complete",
              "single", "digital", "virtual", "clinical"}
PROTECTED = (
    ("accuracy", "trueness", "precision"),
    ("intraoral scanner", "intraoral scan", "intraoral scanning"),
    ("cad", "cam", "cad/cam"),
    ("bite registration", "bite registration material"),
)
PROMPT = """你负责规范论文作者关键词。每个 id 是独立的候选组。只合并严格同义词、拼写变体和含义明确的缩写。
设备与方法、上下位概念、不同技术、范围或结局分别保留。缩写可能对应多个概念或无法确定时，放进 uncertain。
每组从已有词中选择规范的全称作为 canonical。每个 terms 数组下标恰好出现一次。
明确独立的单个词单独成组。不要生成新词。只返回如下 JSON 对象：
{"items":[{"id":0,"groups":[{"canonical":1,"members":[0,1]},{"canonical":2,"members":[2]}],"uncertain":[3]}]}。"""


def _pair(left: str, right: str) -> tuple[str, str]:
    return tuple(sorted((_key(left), _key(right))))


def _separate_pairs(spec: dict) -> set[tuple[str, str]]:
    return {_pair(*row) for row in spec.get("keywordSeparatePairs", [])}


def _protected_pairs(spec: dict, mapping: dict[str, str]) -> set[tuple[str, str]]:
    pairs = _separate_pairs(spec) | {_pair(a, b) for terms in PROTECTED for a, b in combinations(terms, 2)}
    roots = {_pair(mapping.get(a, a), mapping.get(b, b)) for a, b in pairs}
    return {(a, b) for a, b in roots if a != b}


def _candidate_pairs(labels: dict[str, str], blocked: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Shortlist spelling variants, word order variants and possible acronyms."""
    index: dict[str, list[str]] = defaultdict(list)
    parsed: dict[str, tuple[list[str], str, str]] = {}
    pairs = set()
    for term in sorted(labels):
        words = re.findall(r"[a-z0-9]+", term)
        if not words or len(term) > 160 or not term.isascii():
            continue
        compact = "".join(words)
        acronym = "".join(word[0] for word in words) if len(words) > 1 else ""
        parsed[term] = words, compact, acronym
        keys = {"order:" + " ".join(sorted(words))}
        if len(compact) >= 5:
            keys.update("gram:" + compact[i:i + 3] for i in range(len(compact) - 2))
        short = acronym or compact
        if 2 <= len(short) <= 7:
            keys.add("abbr:" + short)
        near = Counter(other for key in keys if len(index[key]) < 120 for other in index[key])
        for other, common in sorted(near.items(), key=lambda row: (-row[1], row[0]))[:30]:
            pair = _pair(term, other)
            if pair in blocked:
                continue
            other_words, other_compact, other_acronym = parsed[other]
            changed = set(words) ^ set(other_words)
            if changed and changed <= QUALIFIERS:
                continue
            close_spelling = (common >= 2 and min(len(compact), len(other_compact)) >= 6
                              and SequenceMatcher(None, compact, other_compact).ratio() >= .89)
            if (acronym == other_compact or other_acronym == compact
                    or sorted(words) == sorted(other_words) or close_spelling):
                pairs.add(pair)
        for key in keys:
            if len(index[key]) < 120:
                index[key].append(term)
    return pairs


def _components(pairs: set[tuple[str, str]]):
    edges = defaultdict(set)
    for left, right in pairs:
        edges[left].add(right)
        edges[right].add(left)
    while edges:
        queue = [min(edges)]
        terms = set(queue)
        while queue:
            for neighbor in edges.pop(queue.pop()) - terms:
                terms.add(neighbor)
                queue.append(neighbor)
        yield sorted(terms)


def _partition(answer: dict, terms: list[str]) -> dict[str, str | None]:
    groups, uncertain = answer.get("groups"), answer.get("uncertain")
    if not isinstance(groups, list) or not isinstance(uncertain, list):
        raise ValueError("API 回复缺少关键词分组。")
    assigned: dict[str, str | None] = {}

    def assign(index, target):
        if type(index) is not int or not 0 <= index < len(terms) or terms[index] in assigned:
            raise ValueError("API 回复含重复或未知词号。")
        assigned[terms[index]] = target

    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("API 分组格式有误。")
        kept, members = group.get("canonical"), group.get("members")
        if (type(kept) is not int or not 0 <= kept < len(terms)
                or not isinstance(members, list) or kept not in members):
            raise ValueError("API 选出的保留词不在对应组内。")
        for member in members:
            assign(member, terms[kept])
    for term in uncertain:
        assign(term, None)
    if len(assigned) != len(terms):
        raise ValueError("API 回复遗漏候选词。")
    return assigned


def _apply_partition(spec, partition, labels, mapping):
    blocked = _protected_pairs(spec, mapping)
    proposed = [Suggestion("keywords", labels[target], labels[term], "DeepSeek 判断为同义词")
                for term, target in partition.items() if target is not None and term != target]
    draft, accepted, rejected = stage_suggestions(spec, [], proposed, keep_keyword_target=True)
    final, _ = _compile(draft).get("keywords", ({}, set()))

    def root(term):
        return _key(final.get(term, term))

    if rejected or any(root(a) == root(b) for a, b in blocked):
        raise ValueError("API 分组与现有词汇规则冲突。")
    if any(root(term) != root(target) for term, target in partition.items() if target is not None):
        raise ValueError("API 分组未通过保留词校验。")
    decisions = {term: target for term, target in partition.items() if target is not None}
    separate = {(a, b) for a, b in combinations(sorted(decisions), 2) if decisions[a] != decisions[b]}
    if any(root(a) == root(b) for a, b in separate):
        raise ValueError("API 判为不同概念的词仍指向同一个保留词。")
    saved_pairs = _separate_pairs(spec)
    if separate - saved_pairs:
        draft["keywordSeparatePairs"] = [list(pair) for pair in sorted(saved_pairs | separate)]
    return draft, final, len(accepted), len(separate - saved_pairs)


def automatic_merge(records, spec, client, *, auto_keyword=True, progress=None, cancelled=None):
    """Return a project draft with validated changes and the unresolved count."""
    mapping, excluded = _compile(spec).get("keywords", ({}, set()))
    excluded = excluded | {_key(word) for word in spec.get("autoKeywordExclusions", [])}
    normalized, _ = merge_vocabulary(records, {**spec, "autoKeywordVariants": auto_keyword})
    labels = {}
    for record in normalized:
        for line in record.values("DE"):
            for word in _parts(line):
                key = _key(word)
                if key not in excluded:
                    labels.setdefault(key, mapping.get(key, word))
    pairs = _candidate_pairs(labels, _protected_pairs(spec, mapping))
    components = list(_components(pairs))
    stats = {"kind": "keywords", "records": len(records), "terms": len(labels), "batches": 0,
             "separate": 0, "pending": 0, "failed": 0}
    batches = []
    used = MAX_BATCH_TERMS
    for component in components:
        if len(component) > MAX_GROUP_TERMS:
            stats["pending"] += len(component)
            continue
        if used + len(component) > MAX_BATCH_TERMS:
            batches.append([])
            used = 0
        batches[-1].append(component)
        used += len(component)

    draft = spec
    merged = 0
    for position, batch in enumerate(batches):
        if cancelled and cancelled():
            raise DeepSeekError("已停止自动合并关键词。")
        if progress:
            progress(f"正在判定关键词同义组 {position + 1}/{len(batches)} 批…")
        stats["batches"] += 1
        payload = [{"id": i, "terms": [labels[term] for term in terms]} for i, terms in enumerate(batch)]
        try:
            reply = client.request_json([{"role": "system", "content": PROMPT},
                                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}])
            items = reply.get("items")
            if not isinstance(items, list):
                raise DeepSeekError("API 回复缺少 items。")
        except (DeepSeekError, OSError) as exc:
            stats["pending"] += sum(len(group) for later in batches[position:] for group in later)
            stats["error"] = str(exc)
            break
        for i, terms in enumerate(batch):
            if cancelled and cancelled():
                raise DeepSeekError("已停止自动合并关键词。")
            try:
                matches = [row for row in items if isinstance(row, dict)
                           and type(row.get("id")) is int and row["id"] == i]
                if len(matches) != 1:
                    raise ValueError("API 回复缺少唯一的候选组编号。")
                partition = _partition(matches[0], terms)
                draft, mapping, added, separate = _apply_partition(draft, partition, labels, mapping)
            except ValueError:
                stats["failed"] += 1
                stats["pending"] += len(terms)
            else:
                stats["pending"] += sum(target is None for target in partition.values())
                stats["separate"] += separate
                merged += added
    return draft, merged, stats
