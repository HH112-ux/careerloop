"""Trace split provenance before deleting any node or severing its version edges."""
from collections import defaultdict
import re

from facts.models import Fact, FactVersion, Selection

from .models import Deletion
from .segments import Removal, Run, edited, split_runs


class Fragments:
    """Literal matching within proven provenance, never an account-wide text search."""
    def __init__(self, values):
        self.values = {text.strip() for text in values if text.strip()}
        # In particular, deleting "A" must not delete "QA" or "Alpha".
        patterns = []
        for text in sorted(self.values, key=len, reverse=True):
            left = r"(?<![A-Za-z0-9_])" if text[0].isascii() and text[0].isalnum() else ""
            right = r"(?![A-Za-z0-9_])" if text[-1].isascii() and text[-1].isalnum() else ""
            patterns.append(left + re.escape(text) + right)
        self.pattern = re.compile("|".join(patterns)) if patterns else None

    def clean(self, text):
        return self.pattern.sub("", text).strip() if self.pattern else text.strip()

    def matches(self, text):
        return bool(self.pattern and self.pattern.search(text))


class FactImpact:
    def __init__(self):
        self.history = {}
        self.sanitized = {}
        self.inserted_only = False
        self.replacements = {}
        self.redactions = {}
        self.lines = defaultdict(set)
        self.deleted = set()
        self.links = []
        self.offsets = []
        self.segments = []
        self.substitutions = []
        self.through = 0
        self.versions = set()
        self.fragments = Fragments([])

    @property
    def related(self):
        return {version.fact_id for version in self.history.values()} - self.deleted

    @property
    def lineage(self):
        rows = sorted([rev, int(block[1:])] for rev, blocks in self.lines.items() for block in blocks)
        data = {"links": self.links, "offsets": sorted(self.offsets), "segments": sorted(self.segments),
                "rows": rows, "through": self.through}
        if self.substitutions:
            data["substitutions"] = self.substitutions
        return data

    def remember(self, version, runs, changed):
        if not runs:
            return
        number = version.number + int(changed)
        if len(runs) == 1 and runs[0].origin == 0:
            self.offsets.append([version.fact_id, number, runs[0].start])
        else:
            self.segments.append([version.fact_id, number, runs])

    def apply(self):
        if self.history:
            Selection.objects.filter(version_id__in=self.history).delete()
            # Old versions lose confirmation and selections. A current
            # replacement always gets a new ID. For edit-only deletions we
            # can retain verified, unaffected text in non-current revisions.
            FactVersion.objects.filter(pk__in=self.history.keys() - self.sanitized.keys()).update(
                text="", confirmed_at=None, action="edit",
            )
            if self.sanitized:
                safe = []
                for pk, text in self.sanitized.items():
                    version = self.history[pk]
                    version.text = text
                    version.confirmed_at = None
                    if version.action != "split":
                        version.action = "edit"
                    safe.append(version)
                FactVersion.objects.bulk_update(safe, ["text", "confirmed_at", "action"])
            for fact_id, (original, remaining) in self.replacements.items():
                FactVersion.objects.create(
                    fact_id=fact_id, number=original.number + 1, category=original.category,
                    action="edit", text=remaining,
                )
        if self.deleted:
            Fact.objects.filter(pk__in=self.deleted).delete()


def _component(edges, roots):
    seen = set()
    pending = list(roots)
    while pending:
        pk = pending.pop()
        if pk not in seen:
            seen.add(pk)
            pending.extend(edges[pk] - seen)
    return seen


class _Locations:
    """Distinguish sentences that became identical only after a deletion."""
    def __init__(self):
        self.groups = {}
        self.clones = {}

    def replay(self, receipt_id, meta):
        for rev, line in meta.get("rows", []):
            self.groups[rev, line] = (receipt_id, meta["through"])
        if clone := meta.get("clone"):
            # A system revision repeats every line of its redacted predecessor.
            self.clones[clone] = meta["through"]

    def origin(self, rev, line):
        while (rev, line) not in self.groups and rev in self.clones:
            rev = self.clones[rev]
        return rev, self.groups.get((rev, line))

    def compatible(self, source, rev, line):
        original, group = source
        other, other_group = self.origin(rev, line)
        if group and other_group:
            return group == other_group
        # Previously distinct rows cannot become copies just by losing text.
        # A new user revision can still supply a verbatim copy at a new line.
        if group:
            return other > group[1]
        return not other_group or original > other_group[1]


def _sentence_copies(target, nodes, history, edges, locations, impact):
    """Require the same record and verbatim source sentence before joining trees."""
    record = target.source.record
    bodies = {}
    if record.erased:
        # Source removal clears line numbers, but the immutable first local/model
        # extraction is itself a verbatim quotation. Edits and manual facts do
        # not establish provenance, even if they contain exactly the same text.
        originals = {}
        for node in nodes.values():
            if node.origin in ("local", "model") and history[node.pk]:
                first = history[node.pk][-1]
                if first.number == 1 and first.action == "create" and first.text.strip():
                    originals[node.pk] = first.text.strip()
        family = _component(edges, [target.pk])
        quotes = {originals[pk] for pk in family if pk in originals}
        if len(quotes) != 1:
            return "", [], bodies
        quote = quotes.pop()
        roots = [pk for pk, value in originals.items() if value == quote]
        copies = [nodes[pk] for pk in _component(edges, roots) if pk in nodes]
    else:
        quote = (target.quote or "").strip()
        if not quote or target.origin == "manual":
            return "", [], bodies
        source = locations.origin(target.source_id, target.line)
        for rev in record.versions.all():
            impact.through = max(impact.through, rev.pk)
            body = rev.text.splitlines(keepends=True)
            for n, line in enumerate(body, 1):
                if line.strip() == quote and locations.compatible(source, rev.pk, n):
                    impact.lines[rev.pk].add(f"b{n}")
                    bodies[rev.pk] = body
        copies = [node for node in nodes.values() if node.origin in ("local", "model", "split")
                  and f"b{node.line}" in impact.lines.get(node.source_id, ())]
    return quote, copies, bodies


def _residual_partition(root, quote, children, history):
    """Recover a links-only tree only if all surviving parts tile the line."""
    pending = [root]
    offset = 0
    seeds = []
    seen = set()
    while pending:
        pk = pending.pop()
        if pk in seen or not history[pk]:
            return []
        seen.add(pk)
        # Each later split subdivides the retained left part, so visit its
        # new right child before any older right siblings.
        pending.extend(children[v.pk] for v in reversed(history[pk]) if v.pk in children)
        text = history[pk][0].text.strip()
        while offset < len(quote) and quote[offset].isspace():
            offset += 1
        if not text or not quote.startswith(text, offset):
            return []
        for version in history[pk]:
            if version.text.strip() != text:
                break
            seeds.append((version, offset))
        offset += len(text)
    return seeds if offset == len(quote) else []


def _sentence_runs(quote, copies, history, saved):
    """Replay edit and split transitions from extractions or surviving versions."""
    children = {node.split_from_id: node.pk for node in copies if node.split_from_id}
    mappings = {}
    replaced = defaultdict(list)
    pending = []
    persisted = {}
    following = {}
    for node in copies:
        versions = history[node.pk]
        if (quote and not node.split_from_id and any(not v.text for v in versions)
                and not any((node.pk, v.number) in saved for v in versions)):
            for version, offset in _residual_partition(node.pk, quote, children, history):
                pending.append((version, [Run(0, offset, len(version.text.strip()))]))
        for index, version in enumerate(versions):
            if index:
                following[version.pk] = versions[index - 1]
            text = version.text.strip()
            if not text:
                continue
            runs = saved.get((node.pk, version.number))
            if isinstance(runs, int):
                runs = [Run(0, runs, len(text))]
            if runs:
                persisted[version.pk] = runs
                pending.append((version, runs))
            elif quote and not node.split_from_id and text == quote:
                pending.append((version, [Run(0, 0, len(text))]))
    while pending:
        version, runs = pending.pop()
        if version.pk in mappings:
            continue
        text = version.text.strip()
        # The ledger already accounts for earlier cuts and insertion origins.
        # A transition from a predecessor must not overwrite its coordinates.
        runs = persisted.get(version.pk, runs)
        mappings[version.pk] = runs
        next_version = following.get(version.pk)
        if not next_version:
            continue
        child = children.get(version.pk)
        if child and history[child]:
            first = history[child][-1]
            branches = split_runs(runs, text, next_version, first, replaced)
            for part, inherited in zip((next_version, first), branches):
                if inherited:
                    pending.append((part, inherited))
        elif next_version.text.strip():
            left = next_version.text.strip()
            if next_version.action != "split" or left == text:
                pending.append((next_version, edited(runs, text, left, next_version.pk, replaced)))
    return mappings, replaced


def trace(target):
    impact = FactImpact()
    source = target.source
    record = source.record
    facts = Fact.objects.filter(source__record=record)
    nodes = {f.pk: f for f in facts}
    history = defaultdict(list)
    by_id = {}
    for version in FactVersion.objects.filter(fact__in=facts).order_by("-number"):
        history[version.fact_id].append(version)
        by_id[version.pk] = version

    edges = defaultdict(set)
    for node in nodes.values():
        if parent := by_id.get(node.split_from_id):
            edges[node.pk].add(parent.fact_id)
            edges[parent.fact_id].add(node.pk)
    # A deleted intermediate node no longer has a FactVersion. Its numeric
    # tombstone edges still connect siblings, including manual facts without lines.
    saved = {}
    substitutions = set()
    locations = _Locations()
    for receipt_id, meta in Deletion.objects.filter(
        owner_id=record.user_id, kind="fact", lineage__isnull=False,
    ).order_by("pk").values_list("pk", "lineage"):
        locations.replay(receipt_id, meta)
        for fact_id, number, offset in meta.get("offsets", []):
            if fact_id in nodes:
                saved[fact_id, number] = offset
        for fact_id, number, runs in meta.get("segments", []):
            if fact_id in nodes:
                saved[fact_id, number] = [Run(*run) for run in runs]
        for origin, start, end, prior in meta.get("substitutions", []):
            substitutions.add((origin, start, end, tuple(Run(*run) for run in prior)))
        for child, parent in meta.get("links", []):
            edges[child].add(parent)
            edges[parent].add(child)

    impact.deleted.add(target.pk)
    fragments = Fragments(v.text for v in history[target.pk])
    quote, copies, bodies = _sentence_copies(target, nodes, history, edges, locations, impact)
    # Keep a numeric edge to each equivalent extraction tree. Redacting the
    # original quotations can otherwise destroy the proof on the next delete.
    for copy in copies:
        if copy.pk != target.pk and not copy.split_from_id:
            edges[target.pk].add(copy.pk)
            edges[copy.pk].add(target.pk)
    family = _component(edges, [target.pk]) & nodes.keys()
    mappings, replaced = _sentence_runs(quote, [nodes[pk] for pk in family], history, saved)
    # A split can leave a replacement on the surviving branch while deleting
    # the version that proves which earlier addition it superseded. Record each
    # such edge once, using only immutable edit IDs and their local intervals.
    discovered = {(origin, start, end, tuple(prior)) for origin, changes in replaced.items()
                  for start, end, prior in changes}
    impact.substitutions = sorted(discovered - substitutions)
    for origin, start, end, prior in substitutions - discovered:
        replaced[origin].append((start, end, prior))
    removal = Removal(history[target.pk], mappings, replaced)
    impact.inserted_only = bool(removal.cuts) and 0 not in removal.cuts
    if 0 in removal.cuts and quote:
        residue = removal.sentence(quote)
    elif not removal.cuts and not mappings and fragments.matches(quote):
        residue = fragments.clean(quote)
    else:
        # A line number only locates the original. Neither a later addition
        # nor a missing partition proves that any source character was used.
        impact.lines.clear()
        bodies.clear()
    for revision, body in bodies.items():
        for block in impact.lines[revision]:
            body[int(block[1:]) - 1] = residue + "\n"
        impact.redactions[revision] = "".join(body)

    # If a split cuts a word in two, the direct provenance version is
    # authoritative even when the fragment has no word boundary in that text.
    pre_split = {}
    node = target
    while node.split_from_id in by_id and by_id[node.split_from_id].fact_id not in pre_split:
        parent = by_id[node.split_from_id]
        pre_split[parent.fact_id] = parent.text
        node = nodes[parent.fact_id]
    proven = {quote, *pre_split.values()} if quote else set()
    for pk in family - {target.pk}:
        versions = history[pk]
        if not versions:
            continue
        remaining = None
        for version in versions:
            if not version.text:
                continue
            if removal.cuts and version.pk in mappings:
                text = version.text.strip()
                residue, runs = removal.apply(text, mappings[version.pk])
                if residue == text:
                    impact.remember(version, runs, changed=False)
                    continue
                if version.pk == versions[0].pk:
                    impact.remember(version, runs, changed=True)
                elif residue and impact.inserted_only:
                    impact.sanitized[version.pk] = residue
                    impact.remember(version, runs, changed=False)
            elif fragments.matches(version.text):
                residue = fragments.clean(version.text)
            elif ((version.text == pre_split.get(pk) or version.text in proven)
                  and any(word in version.text for word in fragments.values)):
                # An edited split may have no exact partition. Never put an
                # unchanged, contaminated current value back into a new version.
                residue = ""
            else:
                continue
            impact.history[version.pk] = version
            if version.pk == versions[0].pk:
                remaining = residue.strip()
        latest = versions[0]
        if remaining is not None:
            if not remaining and all(not v.text or v.pk in impact.history for v in versions):
                impact.deleted.add(pk)
            else:
                impact.replacements[pk] = (latest, remaining)

    impact.fragments = Fragments(fragments.values | {v.text for v in impact.history.values()})
    impact.links = sorted([pk, neighbor] for pk in impact.deleted for neighbor in edges[pk])
    impact.versions.update(impact.history)
    for pk in impact.deleted:
        impact.versions.update(v.pk for v in history[pk])
    return impact


def legacy_impact(receipt):
    """The old direct parent was marked affected and its pre-split text blanked.

    The deleted leaf cannot supply plaintext. Follow only the proven path to
    earlier combined versions. Never guess at unrelated branches or accounts.
    """
    impact = FactImpact()
    parents = {int(key.split(":")[1]) for key in receipt.affected if key.startswith("fact:")}
    parents.discard(receipt.resource_id)
    if not parents:
        return impact
    owned = FactVersion.objects.filter(fact__source__record__user_id=receipt.owner_id)
    seeds = set(owned.filter(fact_id__in=parents, text="").values_list("fact_id", flat=True))
    impact.links = [[receipt.resource_id, parent] for parent in sorted(seeds)]
    seen = set()
    while seeds:
        seen.update(seeds)
        edges = Fact.objects.filter(pk__in=seeds).values_list("split_from_id", flat=True)
        seeds = set()
        for edge in owned.filter(pk__in=edges):
            for version in owned.filter(fact_id=edge.fact_id, number__lte=edge.number).exclude(text=""):
                impact.history[version.pk] = version
            if edge.fact_id not in seen:
                seeds.add(edge.fact_id)
    impact.versions.update(impact.history)
    impact.fragments = Fragments(v.text for v in impact.history.values())
    return impact
