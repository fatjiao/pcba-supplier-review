"""Write synthetic stream bytes into a small CFB v3 container for CLI tests."""

from dataclasses import dataclass
from pathlib import Path
import struct


FREE, END, FAT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD


def _allocate(blob, payload, table, unit):
    """Append one contiguous chain to the regular or mini sector pool."""
    if not blob:
        return END
    start = len(table)
    count = (len(blob) + unit - 1) // unit
    payload.extend(blob.ljust(count * unit, b"\0"))
    table.extend(range(start + 1, start + count))
    table.append(END)
    return start


def _words(numbers):
    return struct.pack(f"<{len(numbers)}I", *numbers)


@dataclass
class _Entry:
    name: str
    kind: int
    start: int = 0
    size: int = 0
    left: int = FREE
    right: int = FREE
    child: int = FREE
    black: int = 1

    def pack(self):
        name = (self.name + "\0").encode("utf-16le")
        if len(name) > 64:
            raise ValueError("CFB fixture entry name too long")
        return struct.pack("<64sHBBIII36xIQ", name, len(name), self.kind, self.black,
                           self.left, self.right, self.child, self.start, self.size)


def _tree(entries, indices):
    """Build a balanced sibling tree, coloring the last non-root level red."""
    indices.sort(key=lambda i: (len(entries[i].name), entries[i].name.upper()))
    deepest = len(indices).bit_length() - 1

    def link(group, depth):
        if not group:
            return FREE
        mid = len(group) // 2
        node = entries[group[mid]]
        node.black = int(depth == 0 or depth < deepest)
        node.left = link(group[:mid], depth + 1)
        node.right = link(group[mid + 1:], depth + 1)
        return group[mid]

    return link(indices, 0)


def write_pcb(path, streams):
    """Wrap PcbStreams.streams in an actual file. No Altium records are altered."""
    payload, fat = bytearray(), []
    mini, mini_fat = bytearray(), []
    entries = [_Entry("Root Entry", 5)]
    storage_ids = {"": 0}
    children = {0: []}
    for key, blob in sorted(streams.items()):
        storage, _, name = key.rpartition("/")
        if storage not in storage_ids:
            storage_ids[storage] = len(entries)
            children[0].append(len(entries))
            children[len(entries)] = []
            entries.append(_Entry(storage, 1))
        children[storage_ids[storage]].append(len(entries))
        pool = (mini, mini_fat, 64) if len(blob) < 4096 else (payload, fat, 512)
        entries.append(_Entry(name, 2, _allocate(blob, *pool), len(blob)))
    for parent, indices in children.items():
        entries[parent].child = _tree(entries, indices)
    entries[0].start = _allocate(mini, payload, fat, 512)
    entries[0].size = len(mini)
    mini_fat.extend([FREE] * (-len(mini_fat) % 128))
    first_mini_fat = _allocate(_words(mini_fat), payload, fat, 512)
    first_dir = _allocate(b"".join(entry.pack() for entry in entries), payload, fat, 512)

    # Each FAT sector accounts for 128 sectors including itself. Small fixtures
    # keep all FAT sector IDs in the header's 109-entry DIFAT.
    count = (len(fat) + 126) // 127
    if count > 109:
        raise ValueError("CFB fixture too large for header DIFAT")
    ids = list(range(len(fat), len(fat) + count))
    fat.extend([FAT] * count)
    fat.extend([FREE] * (-len(fat) % 128))
    header = bytearray(512)
    header[:8] = bytes.fromhex("D0 CF 11 E0 A1 B1 1A E1")
    struct.pack_into("<5H", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<9I", header, 40, 0, count, first_dir, 0, 4096,
                     first_mini_fat, len(mini_fat) // 128, END, 0)
    header[76:] = _words(ids + [FREE] * (109 - count))
    path = Path(path)
    path.write_bytes(header + payload + _words(fat))
    return path
