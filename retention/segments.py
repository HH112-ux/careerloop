"""Numeric provenance for verbatim text carried through fact revisions.

Each run describes consecutive characters in local reading order. Origin zero
is the shared, remaining sentence. Inserted characters belong to the edit that
introduced them. No text or content fingerprint goes into the deletion ledger.
"""
from collections import defaultdict
from difflib import SequenceMatcher
from typing import NamedTuple
import unicodedata


class Run(NamedTuple):
    origin: int
    start: int
    length: int


def portion(runs, start, end):
    """Slice in local coordinates without changing the original identities."""
    result = []
    pos = 0
    for origin, offset, size in runs:
        left, right = max(pos, start), min(pos + size, end)
        if left < right:
            result.append(Run(origin, offset + left - pos, right - left))
        pos += size
        if pos >= end:
            break
    return result


def _punctuation(text):
    return all(c.isspace() or unicodedata.category(c).startswith("P") for c in text)


def _edit_punctuation(runs, before, a, b):
    if a >= b or not _punctuation(before[a:b]):
        return []
    prior = portion(runs, a, b)
    return prior if all(r.origin for r in prior) else []


def _removed_edit(replaced, runs, before, a, b):
    """Associate an omitted part of an added word with its surviving edge."""
    if a >= b:
        return
    prior = _edit_punctuation(runs, before, a, b)
    for pos in (a - 1, b):
        if not 0 <= pos < len(before):
            continue
        neighbors = portion(runs, pos, pos + 1)
        if not neighbors or not neighbors[0].origin:
            continue
        if not prior:
            # A shortened addition (Extra. -> Ext.) also supersedes the
            # missing letters. Never attach a separate omitted word or
            # anything from the original document to this correction.
            omitted = before[a:b] if pos < a else before[a:b][::-1]
            end = next((i for i, c in enumerate(omitted) if not c.isalnum()), len(omitted))
            if not before[pos].isalnum() or not end or not _punctuation(omitted[end:]):
                continue
            prior = portion(runs, a, b)
            if not all(run.origin for run in prior):
                return
        neighbor = neighbors[0]
        replaced[neighbor.origin].append((neighbor.start, neighbor.start + 1, prior))
        return


def edited(runs, before, after, version_id, replaced):
    """Align consecutive versions of this fact only. Keep additions separate."""
    if before == after:
        return runs
    # A single insertion is common, including word-internal insertions. Anchor
    # the complete old value first so a repeated letter in a prefix cannot
    # take the place of a character in the old value.
    at = after.find(before)
    if at >= 0:
        stop = at + len(before)
        prefix = [Run(version_id, 0, at)] if at else []
        suffix = [Run(version_id, stop, len(after) - stop)] if stop < len(after) else []
        return prefix + runs + suffix
    extra = len(after) - len(before)
    if extra > 0:
        pos = next(i for i, char in enumerate(before) if char != after[i])
        if before[pos:] == after[pos + extra:]:
            return (portion(runs, 0, pos) + [Run(version_id, pos, extra)]
                    + portion(runs, pos, len(before)))

    result = []
    for op, a, b, c, d in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if op == "equal":
            result.extend(portion(runs, a, b))
        elif op == "delete":
            _removed_edit(replaced, runs, before, a, b)
        elif c < d:
            result.append(Run(version_id, c, d - c))
            if op == "replace":
                # Keep the new identity, but also scrub superseded additions
                # when their replacement is removed. A replacement never
                # grants permission to erase an original document interval.
                prior = [r for r in portion(runs, a, b) if r.origin]
                if prior:
                    replaced[version_id].append((c, d, prior))
    return result


def _added_split(runs, before, versions, parts, replaced):
    """Require source coverage, allowing corrections of edit-local punctuation."""
    boundary = len(parts[0])
    result = [[], []]
    old = new = 0
    joined = "".join(parts)
    corrections = []
    for a, b, size in SequenceMatcher(None, before, joined, autojunk=False).get_matching_blocks():
        if a > old and not (before[old:a].isspace() and new <= boundary <= b):
            prior = _edit_punctuation(runs, before, old, a)
            if not prior or new < boundary < b:
                return None
            corrections.append((old, a, new, b, prior))
        for i, (start, end) in enumerate(((0, boundary), (boundary, len(joined)))):
            lo, hi = max(start, new), min(end, b)
            if lo < hi:
                result[i].append(Run(versions[i].pk, lo - start, hi - lo))
            lo, hi = max(start, b), min(end, b + size)
            if lo < hi:
                result[i].extend(portion(runs, a + lo - b, a + hi - b))
        old, new = a + size, b + size
    # Publish these edges only after validating both sides of the split.
    for a, b, start, end, prior in corrections:
        if start == end:
            _removed_edit(replaced, runs, before, a, b)
        elif end <= boundary:
            replaced[versions[0].pk].append((start, end, prior))
        else:
            replaced[versions[1].pk].append((start - boundary, end - boundary, prior))
    return result


def _source_split(runs, before, versions, parts, replaced):
    """Reserve a complete source-bearing edge before comparing individual texts.

    A split may correct an addition to the exact spelling of a word on the
    opposite side. In that case only the ordered split of the known source
    and edit intervals can tell the two occurrences apart.
    """
    start, end = None, None
    pos = 0
    for run in runs:
        if run.origin == 0:
            if start is None:
                start = pos
            end = pos + run.length
        pos += run.length
    if start is None or any(before in part for part in parts):
        return None
    # Reserve any existing punctuation and other verbatim additions on
    # the source side before considering newly typed punctuation there.
    left, right = parts
    if before.startswith(left) and len(left) >= end:
        end = len(left)
    if before.endswith(right) and len(before) - len(right) <= start:
        start = len(before) - len(right)
    for i, boundary in enumerate((end, start)):
        if not 0 < boundary < len(before):
            continue
        values = (before[:boundary].rstrip(), before[boundary:].lstrip())
        if not all(values):
            continue
        prefix, match, suffix = parts[i].partition(values[i])
        if not match or not _punctuation(prefix + suffix):
            continue
        bases = (portion(runs, 0, len(values[0])),
                 portion(runs, len(before) - len(values[1]), len(before)))
        return [edited(base, old, new, version.pk, replaced)
                for base, old, new, version in zip(bases, values, parts, versions)]
    return None


def split_runs(runs, before, left, right, replaced):
    """Inherit each verified part of a split independently of its sibling.

    Both form fields are editable. An unchanged part is evidence even when
    the other field no longer matches, including when it is the entire parent.
    Only inspect the two versions attached to this particular split edge.
    """
    versions = (left, right)
    parts = [v.text.strip() for v in versions]
    if all(parts):
        partition = _source_split(runs, before, versions, parts, replaced)
        if partition:
            return partition
    inherited = [None, None]
    intervals = [None, None]
    for i, part in enumerate(parts):
        if not part:
            continue
        start = before.find(part) if i == 0 else before.rfind(part)
        if start < 0:
            continue
        end = start + len(part)
        # Prefer the ordered prefix/suffix for repeated text. An interior
        # excerpt can be located without its sibling only if it is unique.
        if ((i == 0 and start == 0) or (i == 1 and end == len(before))
                or before.find(part) == before.rfind(part)):
            intervals[i] = start, end
            inherited[i] = portion(runs, start, end)

    for i, part in enumerate(parts):
        if not part:
            continue
        if before in part:
            inherited[i] = edited(runs, before, part, versions[i].pk, replaced)
            continue
        sibling = intervals[1 - i]
        if sibling and sibling[0] == 0:
            start, end = sibling[1], len(before)
        elif sibling and sibling[1] == len(before):
            start, end = 0, sibling[0]
        else:
            continue
        original = before[start:end]
        start += len(original) - len(original.lstrip())
        original = original.strip()
        base = portion(runs, start, start + len(original))
        if inherited[i]:
            # An exact excerpt can still omit old punctuation on the same
            # side of the boundary. Never take it from the verbatim sibling.
            lo, hi = intervals[i]
            if start <= lo and hi <= start + len(original):
                _removed_edit(replaced, runs, before, start, lo)
                _removed_edit(replaced, runs, before, hi, start + len(original))
            continue
        if not original:
            inherited[i] = [Run(versions[i].pk, 0, len(part))]
        else:
            # The verbatim sibling fixes the boundary. A wholly edit-local
            # remainder can be corrected in the form without attributing any
            # of its characters to the PDF. Keep the stricter source check.
            if original in part or all(r.origin for r in base):
                inherited[i] = edited(base, original, part, versions[i].pk, replaced)
    if all(parts) and not all(inherited):
        added = _added_split(runs, before, versions, parts, replaced)
        if added:
            return [verified or extra for verified, extra in zip(inherited, added)]
    return inherited


class Removal:
    """Union of the target's ranges since its most recent split."""
    def __init__(self, versions, mappings, replaced):
        ranges = defaultdict(list)
        pending = []
        for version in versions:
            pending.extend(mappings.get(version.pk, ()))
            if version.action == "split":
                break
        seen = set()
        while pending:
            run = pending.pop()
            if run in seen:
                continue
            seen.add(run)
            end = run.start + run.length
            ranges[run.origin].append((run.start, end))
            for left, right, prior in replaced.get(run.origin, ()):
                if run.start <= left and end >= right:
                    pending.extend(prior)
        self.cuts = {}
        for origin, intervals in ranges.items():
            merged = []
            for left, right in sorted(intervals):
                if merged and left <= merged[-1][1]:
                    left, previous = merged.pop()
                    right = max(previous, right)
                merged.append((left, right))
            self.cuts[origin] = merged
        self.trim = 0

    def sentence(self, text):
        raw, _ = self._subtract(text, [Run(0, 0, len(text))])
        self.trim = len(raw) - len(raw.lstrip())
        return raw.strip()

    def _subtract(self, text, runs):
        pieces, kept = [], []
        pos = 0
        for origin, start, size in runs:
            current = start
            end = start + size
            shift = self.trim if origin == 0 else 0
            for left, right in self.cuts.get(origin, ()):
                if left >= end:
                    break
                if current < left:
                    pieces.append(text[pos + current - start:pos + left - start])
                    kept.append(Run(origin, current - shift, left - current))
                current = max(current, right)
                # The online source sentence shrinks. Edit-local coordinates
                # remain anchored to their immutable version number.
                if origin == 0:
                    shift += right - left
            if current < end:
                pieces.append(text[pos + current - start:pos + size])
                kept.append(Run(origin, current - shift, end - current))
            pos += size
        return "".join(pieces), kept

    def apply(self, text, runs):
        raw, kept = self._subtract(text, runs)
        start = len(raw) - len(raw.lstrip())
        return raw.strip(), portion(kept, start, len(raw.rstrip()))
