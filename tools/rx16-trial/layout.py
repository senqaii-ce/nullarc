"""Validate the live console extent against the PR 1 boot path's VRAM writes."""
import re

ADDRESS_LIMIT = 1 << 48
GART_TABLE = 0x2400000
DEFAULT_PAGE = 0x2440000

# Reserved ranges for the accepted bringup5.sh and mesboot kiqsched path.
BOOT_WRITES = (
    (0x1100000, 0x1109000),  # PSP ring, command and fence
    (0x1400000, 0x2400000),  # PhxBringup TMR
    (GART_TABLE, DEFAULT_PAGE),
    (DEFAULT_PAGE, DEFAULT_PAGE + 0x1000),
    (0x2500000, 0x2590000),  # Probe queues, writeback and test buffers
    (0x4000000, 0x5000000),  # PSP firmware staging and TOC
    (0x8000000, 0xC000000),  # bringup5.sh TMR
)


def check_layout(report, registry_layout, bar_base, bar_size, console_base, row_bytes, height):
    register_match = re.fullmatch(
        r"VRAM MC=(0x[0-9a-f]{1,12}) physical=(0x[0-9a-f]{1,12}) size=(0x[0-9a-f]{1,12}) "
        r"GART-root=(0x[0-9a-f]{1,12}) default-page=(0x[0-9a-f]{1,12})",
        report.rstrip("\n"),
    )
    if not register_match:
        raise ValueError("invalid mesboot layout report")
    mc, phys, size, root, default = (int(field, 16) for field in register_match.groups())
    if (mc, phys, size) != registry_layout or root != phys + GART_TABLE or default != phys + DEFAULT_PAGE:
        raise ValueError("mesboot layout disagrees with the live carve-out or expected offsets")
    if not 0 < phys < ADDRESS_LIMIT or not 0 < mc < ADDRESS_LIMIT or not 0 < size <= ADDRESS_LIMIT - max(mc, phys):
        raise ValueError("invalid carve-out extent")
    if not 0 < bar_base < ADDRESS_LIMIT or not 0 < bar_size <= ADDRESS_LIMIT - bar_base:
        raise ValueError("invalid framebuffer BAR extent")

    offset = console_base - bar_base
    limit = min(size, bar_size)
    if not 0 <= offset < limit or row_bytes <= 0 or height <= 0 or height > (limit - offset) // row_bytes:
        raise ValueError("invalid console extent in framebuffer BAR or carve-out")
    end = offset + row_bytes * height
    for write_start, write_end in BOOT_WRITES:
        if write_end > limit:
            raise ValueError(f"boot write extent [{write_start:#x}, {write_end:#x}) exceeds BAR or carve-out")
        if offset < write_end and write_start < end:
            raise ValueError(f"console overlaps boot writes in [{write_start:#x}, {write_end:#x})")
    return offset, end
