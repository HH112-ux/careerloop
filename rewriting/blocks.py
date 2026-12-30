"""Stable line/paragraph blocks, hashes and reversible per-proposal effects."""
import copy
import hashlib
import json


class BlockConflict(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def normalize_newlines(text):
    return str(text).replace("\r\n", "\n").replace("\r", "\n")


def normalize_text(text):
    return normalize_newlines(text).replace("\x00", "")


def parse_blocks(text):
    normalized = normalize_text(text)
    lines = normalized.split("\n")
    return [
        {"id": f"b{index + 1}", "text": line, "revision": 1}
        for index, line in enumerate(lines)
    ]


def clone_blocks(blocks):
    return copy.deepcopy(list(blocks))


def render_blocks(blocks):
    return "\n".join(str(block["text"]) for block in blocks)


def block_map(blocks):
    return {block["id"]: block for block in blocks}


def block_ids(blocks):
    return [block["id"] for block in blocks]


def body_hash(text):
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def order_hash(blocks):
    payload = json.dumps(block_ids(blocks), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def content_hash(text, blocks):
    body = body_hash(text)
    order = order_hash(blocks)
    return hashlib.sha256(f"{body}:{order}".encode("utf-8")).hexdigest(), body, order


def _index_of(blocks, block_id):
    for index, block in enumerate(blocks):
        if block["id"] == block_id:
            return index
    raise BlockConflict("target_missing")


def apply_modify(blocks, block_id, original_text, applied_text):
    result = clone_blocks(blocks)
    index = _index_of(result, block_id)
    block = result[index]
    before_text = block["text"]
    if not applied_text:
        raise BlockConflict("no_change")
    applied_text = normalize_newlines(applied_text)
    if applied_text == original_text:
        raise BlockConflict("no_change")
    if not original_text:
        raise BlockConflict("target_invalid")
    count = before_text.count(original_text)
    if count == 0:
        raise BlockConflict("target_changed")
    if count > 1:
        raise BlockConflict("target_ambiguous")
    start = before_text.index(original_text)
    after_text = (
        before_text[:start]
        + applied_text
        + before_text[start + len(original_text):]
    )
    before_revision = int(block.get("revision", 1))
    after_revision = before_revision + 1
    history = list(block.get("_ops") or [])
    op_id = f"m{len(history) + 1}-{after_revision}"
    history.append({
        "op_id": op_id,
        "original_text": original_text,
        "applied_text": applied_text,
        "before_text": before_text,
        "after_text": after_text,
        "before_revision": before_revision,
        "after_revision": after_revision,
    })
    result[index] = {
        "id": block_id,
        "text": after_text,
        "revision": after_revision,
        "_ops": history,
    }
    effect = {
        "kind": "modify",
        "op_id": op_id,
        "block_id": block_id,
        "original_text": original_text,
        "applied_text": applied_text,
        "before_text": before_text,
        "after_text": after_text,
        "before_revision": before_revision,
        "after_revision": after_revision,
    }
    return result, effect


def apply_add(blocks, anchor_block_id, placement, text, new_block_id):
    result = clone_blocks(blocks)
    if any(block["id"] == new_block_id for block in result):
        raise BlockConflict("duplicate_block")
    text = normalize_newlines(text)
    if placement == "end" or not anchor_block_id:
        index = len(result)
    else:
        anchor_index = _index_of(result, anchor_block_id)
        if placement == "before":
            index = anchor_index
        elif placement == "after":
            index = anchor_index + 1
        else:
            raise BlockConflict("target_invalid")
    before_order = block_ids(result)
    block = {"id": new_block_id, "text": text, "revision": 1}
    result.insert(index, block)
    effect = {
        "kind": "add",
        "block_id": new_block_id,
        "anchor_block_id": anchor_block_id,
        "placement": placement,
        "applied_text": text,
        "after_revision": 1,
        "insert_index": index,
        "before_order": before_order,
        "after_order": block_ids(result),
    }
    return result, effect


def apply_delete(blocks, block_id, expected_text):
    result = clone_blocks(blocks)
    index = _index_of(result, block_id)
    block = result[index]
    if block["text"] != expected_text:
        raise BlockConflict("target_changed")
    before_order = block_ids(result)
    removed = copy.deepcopy(block)
    result.pop(index)
    effect = {
        "kind": "delete",
        "block_id": block_id,
        "removed_block": removed,
        "original_index": index,
        "prev_id": before_order[index - 1] if index else "",
        "next_id": before_order[index + 1] if index + 1 < len(before_order) else "",
        "before_revision": int(block.get("revision", 1)),
        "before_order": before_order,
        "after_order": block_ids(result),
    }
    return result, effect


def reordered_ids(blocks, block_id, anchor_block_id, placement):
    order = block_ids(blocks)
    if block_id not in order:
        raise BlockConflict("target_missing")
    if placement == "end":
        remaining = [item for item in order if item != block_id]
        return remaining + [block_id]
    if placement not in ("before", "after") or anchor_block_id not in order:
        raise BlockConflict("target_missing")
    if anchor_block_id == block_id:
        raise BlockConflict("target_invalid")
    remaining = [item for item in order if item != block_id]
    anchor_index = remaining.index(anchor_block_id)
    insert_at = anchor_index if placement == "before" else anchor_index + 1
    remaining.insert(insert_at, block_id)
    return remaining


def apply_reorder(blocks, block_id, anchor_block_id, placement):
    result = clone_blocks(blocks)
    before_order = block_ids(result)
    after_order = reordered_ids(result, block_id, anchor_block_id, placement)
    if after_order == before_order:
        raise BlockConflict("no_change")
    by_id = block_map(result)
    result = [by_id[item] for item in after_order]
    effect = {
        "kind": "reorder",
        "block_id": block_id,
        "anchor_block_id": anchor_block_id,
        "placement": placement,
        "from_index": before_order.index(block_id),
        "to_index": after_order.index(block_id),
        "before_order": before_order,
        "after_order": after_order,
    }
    return result, effect


def undo_modify(blocks, effect):
    result = clone_blocks(blocks)
    block_id = effect["block_id"]
    index = _index_of(result, block_id)
    block = result[index]
    history = list(block.get("_ops") or [])
    target_op_id = effect.get("op_id")
    target_position = next(
        (
            position for position, entry in enumerate(history)
            if target_op_id and entry.get("op_id") == target_op_id
        ),
        None,
    )
    if target_position is not None:
        target_applied = normalize_newlines(effect.get("applied_text") or "")
        for later in history[target_position + 1:]:
            later_before = normalize_newlines(later.get("before_text") or "")
            later_original = normalize_newlines(later.get("original_text") or "")
            if later_before.count(target_applied) != 1:
                raise BlockConflict("target_changed")
            target_start = later_before.index(target_applied)
            target_end = target_start + len(target_applied)
            later_start = later_before.find(later_original)
            later_end = later_start + len(later_original)
            if later_start < target_end and target_start < later_end:
                raise BlockConflict("target_changed")
        history = [
            {
                **entry,
                **{
                    key: normalize_newlines(entry[key])
                    for key in ("original_text", "applied_text", "before_text", "after_text")
                    if isinstance(entry.get(key), str)
                },
            }
            for position, entry in enumerate(history)
            if position != target_position
        ]
    elif int(block.get("revision", 1)) > int(effect.get("after_revision", 1)):
        raise BlockConflict("target_changed")
    current = normalize_newlines(result[index]["text"])
    before_text = normalize_newlines(effect["before_text"])
    after_text = normalize_newlines(effect["after_text"])
    applied_text = normalize_newlines(effect.get("applied_text") or "")
    original_text = normalize_newlines(effect.get("original_text") or "")
    if current == after_text:
        restored = before_text
    elif applied_text and original_text and current.count(applied_text) == 1:
        restored = current.replace(applied_text, original_text, 1)
    else:
        raise BlockConflict("target_changed")
    revision = int(result[index].get("revision", 1)) + 1
    updated = {"id": block_id, "text": restored, "revision": revision}
    if history:
        updated["_ops"] = history
    result[index] = updated
    return result


def undo_add(blocks, effect):
    result = clone_blocks(blocks)
    block_id = effect["block_id"]
    index = _index_of(result, block_id)
    block = result[index]
    if (normalize_newlines(block["text"]) != normalize_newlines(effect.get("applied_text") or "")
            or int(block.get("revision", 1)) != int(effect.get("after_revision", 1))):
        raise BlockConflict("target_changed")
    result.pop(index)
    return result


def undo_delete(blocks, effect):
    result = clone_blocks(blocks)
    block_id = effect["block_id"]
    if any(block["id"] == block_id for block in result):
        raise BlockConflict("target_exists")
    removed = copy.deepcopy(effect["removed_block"])
    removed["text"] = normalize_newlines(removed["text"])
    next_id = effect.get("next_id") or ""
    prev_id = effect.get("prev_id") or ""
    ids = block_ids(result)
    if next_id and next_id in ids:
        index = ids.index(next_id)
    elif prev_id and prev_id in ids:
        index = ids.index(prev_id) + 1
    else:
        index = min(int(effect.get("original_index", len(result))), len(result))
    result.insert(index, removed)
    return result


def undo_reorder(blocks, effect):
    result = clone_blocks(blocks)
    if block_ids(result) != list(effect.get("after_order") or []):
        raise BlockConflict("target_changed")
    block_id = effect["block_id"]
    index = _index_of(result, block_id)
    block = result.pop(index)
    target = min(int(effect.get("from_index", index)), len(result))
    result.insert(target, block)
    return result


def undo_effect(blocks, effect):
    kind = effect.get("kind")
    if kind == "modify":
        return undo_modify(blocks, effect)
    if kind == "add":
        return undo_add(blocks, effect)
    if kind == "delete":
        return undo_delete(blocks, effect)
    if kind == "reorder":
        return undo_reorder(blocks, effect)
    raise BlockConflict("target_invalid")
