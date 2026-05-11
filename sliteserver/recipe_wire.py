"""Wire encoding for 1.21.4 ``RecipeDisplay`` / ``SlotDisplay`` (recipe book packets)."""

from __future__ import annotations

from .protocol.codec import PacketCodec

_RD_SHAPELESS = 0
_RD_SHAPED = 1

# items.json ``minecraft:crafting_table`` — used as ``craftingStation`` SlotDisplay (not empty).
_CRAFTING_TABLE_ITEM_ID = 314


def _v(x: int) -> bytes:
    return PacketCodec.write_varint(x)


def slot_display_empty() -> bytes:
    return _v(0)


def slot_display_item(item_id: int) -> bytes:
    return _v(2) + _v(int(item_id))


def slot_display_recipe_result(item_id: int) -> bytes:
    """Result slot for ``RecipeDisplay``: use plain ``item`` display (varint id only).

    Using ``item_stack`` + ``Slot`` triggers strict client ItemStack validation
    (``Empty ItemStack not allowed``) when components/data do not match vanilla.
    """
    iid = int(item_id)
    if iid <= 0:
        raise ValueError("recipe result item id must be positive")
    return slot_display_item(iid)


def slot_display_crafting_station() -> bytes:
    return slot_display_item(_CRAFTING_TABLE_ITEM_ID)


def recipe_display_shaped(
    width: int,
    height: int,
    ingredients_row_major: list[int | None],
    result_id: int,
    result_count: int,
) -> bytes:
    if len(ingredients_row_major) != width * height:
        raise ValueError("ingredient grid size mismatch")
    out = bytearray()
    out += _v(_RD_SHAPED)
    out += _v(int(width))
    out += _v(int(height))
    out += _v(width * height)
    for cell in ingredients_row_major:
        if cell is None:
            out += slot_display_empty()
        else:
            out += slot_display_item(int(cell))
    out += slot_display_recipe_result(int(result_id))
    out += slot_display_crafting_station()
    return bytes(out)


def recipe_display_shapeless(
    ingredient_ids: list[int],
    result_id: int,
    result_count: int,
) -> bytes:
    out = bytearray()
    out += _v(_RD_SHAPELESS)
    out += _v(len(ingredient_ids))
    for i in ingredient_ids:
        out += slot_display_item(int(i))
    out += slot_display_recipe_result(int(result_id))
    out += slot_display_crafting_station()
    return bytes(out)


def encode_recipe_book_entry(display_id: int, recipe_display: bytes) -> bytes:
    """One ``recipe_book_add`` entry (inner recipe + flags)."""
    out = bytearray()
    out += _v(int(display_id))
    out += recipe_display
    out += _v(0)  # group (unused)
    out += _v(3)  # crafting_misc
    out += PacketCodec.write_bool(False)  # no craftingRequirements
    out.append(0)  # flags: no notification / highlight
    return bytes(out)


def build_recipe_book_add_packet(entry_payloads: list[bytes], *, replace: bool) -> bytes:
    body = bytearray()
    body += _v(len(entry_payloads))
    for e in entry_payloads:
        body += e
    body += PacketCodec.write_bool(replace)
    return bytes(body)


def build_declare_recipes_empty() -> bytes:
    """``declare_recipes`` with no item sets and no stonecutter rows (client accepts)."""
    return _v(0) + _v(0)


def build_recipe_book_settings_default() -> bytes:
    """Default recipe-book GUI toggles (all off)."""
    return b"".join(PacketCodec.write_bool(False) for _ in range(8))
