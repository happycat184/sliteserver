"""Built-in ``minecraft:menu`` type ids + container slot counts (JE 1.21.x).

References: https://minecraft.wiki/w/Java_Edition_protocol/Inventory#Types
"""

from __future__ import annotations

# --- MenuType registry indices (network / Open Screen packet inventoryType) ---
MENU_GENERIC_9X1 = 0
MENU_GENERIC_9X2 = 1
MENU_GENERIC_9X3 = 2
MENU_GENERIC_9X4 = 3
MENU_GENERIC_9X5 = 4
MENU_GENERIC_9X6 = 5
MENU_GENERIC_3X3 = 6
MENU_CRAFTER_3X3 = 7
MENU_ANVIL = 8
MENU_BEACON = 9
MENU_BLAST_FURNACE = 10
MENU_BREWING_STAND = 11
MENU_CRAFTING = 12
MENU_ENCHANTMENT = 13
MENU_FURNACE = 14
MENU_GRINDSTONE = 15
MENU_HOPPER = 16
MENU_LECTERN = 17
MENU_LOOM = 18
MENU_MERCHANT = 19
MENU_SHULKER_BOX = 20
MENU_SMITHING = 21
MENU_SMOKER = 22
MENU_CARTOGRAPHY_TABLE = 23
MENU_STONECUTTER = 24

# Block base name (no minecraft:) -> (menu_type_id, container_slot_count, title_translation_key)
# container_slot_count = only the block GUI slots (not player inventory); matches wiki slot layouts.
_BLOCK_GUI: dict[str, tuple[int, int, str]] = {
    # Chest-like / storage (shared generic_9x3 — same as wiki chest section)
    "barrel": (MENU_GENERIC_9X3, 27, "container.barrel"),
    "trapped_chest": (MENU_GENERIC_9X3, 27, "container.chest"),
    "ender_chest": (MENU_GENERIC_9X3, 27, "container.enderchest"),
    # Crafting / processing
    "crafting_table": (MENU_CRAFTING, 10, "container.crafting"),
    "furnace": (MENU_FURNACE, 3, "container.furnace"),
    "blast_furnace": (MENU_BLAST_FURNACE, 3, "container.blast_furnace"),
    "smoker": (MENU_SMOKER, 3, "container.smoker"),
    "brewing_stand": (MENU_BREWING_STAND, 5, "container.brewing"),
    "enchanting_table": (MENU_ENCHANTMENT, 2, "container.enchant"),
    "anvil": (MENU_ANVIL, 3, "container.repair"),
    "grindstone": (MENU_GRINDSTONE, 3, "container.grindstone"),
    "smithing_table": (MENU_SMITHING, 4, "container.smithing"),
    "cartography_table": (MENU_CARTOGRAPHY_TABLE, 3, "container.cartography_table"),
    "stonecutter": (MENU_STONECUTTER, 2, "container.stonecutter"),
    "loom": (MENU_LOOM, 4, "container.loom"),
    "hopper": (MENU_HOPPER, 5, "container.hopper"),
    "dispenser": (MENU_GENERIC_3X3, 9, "container.dispenser"),
    "dropper": (MENU_GENERIC_3X3, 9, "container.dropper"),
    "beacon": (MENU_BEACON, 1, "container.beacon"),
    "crafter": (MENU_CRAFTER_3X3, 9, "container.crafter"),
    # Lectern: wiki lists only slot 0 + buttons — send one slot so client opens UI.
    "lectern": (MENU_LECTERN, 1, "container.lectern"),
}


def menu_spec_for_block_name(registry_name: str) -> tuple[int, int, str] | None:
    """
    Return ``(menu_type_id, container_slot_count, title_translate_key)`` for this block type,
    or ``None`` if opening a menu is not implemented / not a workstation.
    """
    base = registry_name.split(":")[-1]
    if base in _BLOCK_GUI:
        return _BLOCK_GUI[base]
    if base.endswith("_shulker_box") or base == "shulker_box":
        return (MENU_SHULKER_BOX, 27, "container.shulkerBox")
    return None


def persists_container_items(registry_name: str) -> bool:
    """Whether we allocate the shared 27-slot ``FlatWorld`` storage at this block position."""
    base = registry_name.split(":")[-1]
    if base in ("chest", "barrel", "trapped_chest"):
        return True
    if base.endswith("_shulker_box") or base == "shulker_box":
        return True
    return False
