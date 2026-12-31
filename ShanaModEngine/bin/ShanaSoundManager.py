import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import os
import struct
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


# ==============================================================================
# SLPS_255.99 AUDIO SECTION DEFINITIONS (PH[0] IN-PLACE SECTION SHIFTING)
# ==============================================================================
VO_STOCK_LAYOUT = {
    "sfx_start": 21,      # BGM:   0 .. sfx_start - 1       (stock 0..20, 21 tracks)
    "bgsfx_start": 69,    # SFX:   sfx_start .. bgsfx_start - 1 (stock 21..68, 48 tracks)
    "voice_start": 79,    # BGSFX: bgsfx_start .. voice_start - 1 (stock 69..78, 10 tracks)
    "voice_end": 4166,    # Voice: voice_start .. voice_end - 1 (stock 79..4165, 4087 tracks)
}
VO_MAX_SLTI_LIMIT = 0x7FFF  # Signed 16-bit slti/addiu immediate cap (32767)
BATTLE_VOICE_BLOCK_LEN = 200  # Stock battle voices occupy voice_start .. voice_start + 199

# Channel Range Table @ 0x0022A300 (u16 min, u16 max per channel)
CH_TABLE_VAS = {
    "bgm_min":   0x0022A304,  # Always 0
    "bgm_max":   0x0022A306,  # sfx_start
    "voice_min": 0x0022A308,  # voice_start
    "voice_max": 0x0022A30A,  # voice_end
    "sfx_min":   0x0022A30C,  # sfx_start
    "sfx_max":   0x0022A30E,  # bgsfx_start
    "bgsfx_min": 0x0022A310,  # bgsfx_start
    "bgsfx_max": 0x0022A312,  # voice_start
}

# Every PH[0] MIPS 'slti' (opcode 0x0A) enforcing a VO.AFS section boundary
SLTI_BOUND_VAS = {
    "sfx_start": [
        0x001BCF90,  # Save-load BGM restore upper bound (< sfx_start)
        0x001BDB90,  # -154 SFX lower bound (< sfx_start)
    ],
    "bgsfx_start": [
        0x001BDB9C,  # -154 SFX upper bound (< bgsfx_start)
        0x001BD9B4,  # -157 BGSFX lower bound (< bgsfx_start)
        0x001AB33C,  # State BGSFX raw ID lower bound (< bgsfx_start)
        0x001AB378,  # State BGSFX post-add lower bound (< bgsfx_start)
    ],
    "voice_start": [
        0x001BD9C0,  # -157 BGSFX upper bound (< voice_start)
        0x001AB348,  # State BGSFX raw ID upper bound (< voice_start)
        0x001AB384,  # State BGSFX post-add upper bound (< voice_start)
        0x001BCF40,  # Save-load BGSFX restore upper bound (< voice_start)
        0x001BDA4C,  # 0x001BDA00 Voice lower bound (< voice_start)
    ],
    "voice_end": [
        0x001BDA30,  # 0x001BDA00 abs voice (-156) upper bound
        0x001BDA54,  # 0x001BDA00 voice check 2 upper bound
        0x001BDAE0,  # 0x001BDAD0 chapter voice base upper bound
        0x001BDAF0,  # 0x001BDAD0 rel voice (-155) arg upper bound
        0x001C43B8,  # VM opcode -155 upper bound
        0x001C441C,  # VM opcode -156 upper bound
    ],
}

# Every PH[0] MIPS 'addiu' (opcode 0x09) adding a section base offset to a relative script Arg1
ADDIU_BOUND_VAS = {
    "sfx_start": [
        0x001BDB84,  # -154 SFX: fid = Arg1 + sfx_start
    ],
    "bgsfx_start": [
        0x001BD9AC,  # -157 BGSFX: fid = Arg1 + bgsfx_start
        0x001AB364,  # State BGSFX: fid = Arg1 + bgsfx_start
    ],
}

# BGSFX 79-entry metadata table guard @ 0x001A8214 (slti $at, $s0, imm)
BGSFX_META_GUARD_VA = 0x001A8214

# 10-Battle Config Table @ 0x002409E0 (stride 0x178, memcpy'd into 0x003276C0)
BATTLE_TABLE_VA = 0x002409E0
BATTLE_STRIDE = 0x178
BATTLE_COUNT = 10

# (key, label, short_col, struct_offset, channel_key, is_3line_pool)
BATTLE_AUDIO_FIELDS = [
    ("bgm",      "Battle BGM",             "BGM",        0x02, "BGM",   False),
    ("shana_p1", "Shana Pool 1 (+0..+2)",  "Shana P1",   0x14, "VOICE", True),
    ("enemy_p1", "Enemy Pool 1 (+0..+2)",  "Enemy P1",   0x16, "VOICE", True),
    ("shana_p2", "Shana Pool 2 (+0..+2)",  "Shana P2",   0x18, "VOICE", True),
    ("enemy_p2", "Enemy Pool 2 (+0..+2)",  "Enemy P2",   0x1A, "VOICE", True),
    ("shana_v3", "Shana Voice 3",          "Shana V3",   0x1C, "VOICE", False),
    ("enemy_v3", "Enemy Voice 3",          "Enemy V3",   0x1E, "VOICE", False),
    ("shana_v4", "Shana Voice 4",          "Shana V4",   0x20, "VOICE", False),
    ("enemy_v4", "Enemy Voice 4",          "Enemy V4",   0x22, "VOICE", False),
    ("shana_v5", "Shana Voice 5",          "Shana V5",   0x24, "VOICE", False),
    ("enemy_v5", "Enemy Voice 5",          "Enemy V5",   0x26, "VOICE", False),
]

STOCK_BATTLE_VALUES = [
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 97,  "shana_p2": 82, "enemy_p2": 100, "shana_v3": 95, "enemy_v3": 113, "shana_v4": 96, "enemy_v4": 114, "shana_v5": 89, "enemy_v5": 107},
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 115, "shana_p2": 82, "enemy_p2": 118, "shana_v3": 95, "enemy_v3": 131, "shana_v4": 96, "enemy_v4": 132, "shana_v5": 89, "enemy_v5": 125},
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 133, "shana_p2": 82, "enemy_p2": 136, "shana_v3": 95, "enemy_v3": 149, "shana_v4": 96, "enemy_v4": 151, "shana_v5": 89, "enemy_v5": 143},
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 152, "shana_p2": 82, "enemy_p2": 155, "shana_v3": 95, "enemy_v3": 168, "shana_v4": 96, "enemy_v4": 169, "shana_v5": 89, "enemy_v5": 162},
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 170, "shana_p2": 82, "enemy_p2": 173, "shana_v3": 95, "enemy_v3": 186, "shana_v4": 96, "enemy_v4": 188, "shana_v5": 89, "enemy_v5": 180},
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 189, "shana_p2": 82, "enemy_p2": 192, "shana_v3": 95, "enemy_v3": 205, "shana_v4": 96, "enemy_v4": 206, "shana_v5": 89, "enemy_v5": 199},
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 207, "shana_p2": 82, "enemy_p2": 210, "shana_v3": 95, "enemy_v3": 223, "shana_v4": 96, "enemy_v4": 224, "shana_v5": 89, "enemy_v5": 217},
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 243, "shana_p2": 82, "enemy_p2": 246, "shana_v3": 95, "enemy_v3": 259, "shana_v4": 96, "enemy_v4": 260, "shana_v5": 89, "enemy_v5": 253},
    {"bgm": 17, "shana_p1": 79, "enemy_p1": 225, "shana_p2": 82, "enemy_p2": 228, "shana_v3": 95, "enemy_v3": 241, "shana_v4": 96, "enemy_v4": 242, "shana_v5": 89, "enemy_v5": 235},
    {"bgm": 19, "shana_p1": 79, "enemy_p1": 261, "shana_p2": 82, "enemy_p2": 264, "shana_v3": 95, "enemy_v3": 277, "shana_v4": 96, "enemy_v4": 278, "shana_v5": 89, "enemy_v5": 271},
]

# Hardcoded PH[0] MIPS 'addiu' immediates for Menu/Battle BGM and Battle/UI SFX
# (key, label, va, stock_val, channel_key)
HARDCODED_AUDIO_ADDIUS = [
    ("menu_bgm_1",          "Battle Menu BGM (0x001AAF04)",    0x001AAF04, 10, "BGM"),
    ("menu_bgm_2",          "Main Menu BGM (0x001D6BB4)",    0x001D6BB4, 15, "BGM"),
    ("battle_bgm_p2",       "Battle Phase-2 BGM (Battles 0-8)",     0x001E53CC, 18, "BGM"),
    ("battle_bgm_p2_final", "Battle Phase-2 BGM (Battle 9 / Final)", 0x001E53D0, 20, "BGM"),
    ("battle_sfx_1",        "Battle SFX Start (0x001E5FA8)",           0x001E5FA8, 65, "SFX"),
    ("battle_sfx_2",        "Battle SFX Win (0x001E5FE0)",           0x001E5FE0, 66, "SFX"),
    ("battle_sfx_3",        "Battle SFX Lose (0x001E5EA0)",           0x001E5EA0, 67, "SFX"),
    ("ui_sfx_68",           "UI Select (?) SFX (0x001BFADC)",           0x001BFADC, 68, "SFX"),
    ("ui_sfx_base",         "Timed Attack/Move (?) SFX Base (+idx, 0x001BF458)", 0x001BF458, 62, "SFX"),
]

# Battle Event Script Table @ 0x002431D0 (10 battles x 2 sides x 64B mini-scripts)
BATTLE_EVENT_TABLE_VA = 0x002431D0
BATTLE_EVENT_BATTLE_STRIDE = 0x80
BATTLE_EVENT_SIDE_STRIDE = 0x40
BATTLE_EVENT_OP_SIZES = {
    0xFFDB: 2,  # wait/sync
    0xFF64: 4,  # -156 PlayVoice(u16 vo_id)
    0xFFAD: 4,  # 1-arg cmd
    0xFFBD: 4,  # 1-arg cmd
    0xFFC8: 6,  # 2-arg cmd
}

FILTER_OPTIONS = [
    "All Tracks",
    "BGM",
    "SFX",
    "BGSFX",
    "Battle Voices",
    "Story Voices",
    "Modified / Added Only",
]

ADD_SECTION_CHOICES = ["BGM", "SFX", "BGSFX", "Voice"]

ENCODE_PRESETS = {
    "BGM (Stereo 48kHz, Loop, 2048B Header)":        {"channels": 2, "loop": True},
    "BGSFX (Mono 48kHz, Loop, 2048B Header)":        {"channels": 1, "loop": True},
    "SFX / Voice (Mono 48kHz, No Loop, 40B Header)": {"channels": 1, "loop": False},
}


# ==============================================================================
# ELF & MIPS HELPERS
# ==============================================================================
def _enc_slti(rt: int, rs: int, imm: int) -> int:
    return (0x0A << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)


def _enc_addiu(rt: int, rs: int, imm: int) -> int:
    return (0x09 << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)


def parse_elf_load_segs(data: bytes) -> List[Tuple[int, int, int]]:
    if len(data) < 0x34 or data[:4] != b"\x7fELF":
        raise ValueError("Not a valid PS2 ELF file.")
    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    segs = []
    for i in range(e_phnum):
        p_type, p_off, p_vaddr, _, p_filesz, _, _, _ = struct.unpack_from(
            "<8I", data, e_phoff + i * e_phentsize
        )
        if p_type == 1 and p_filesz > 0:
            segs.append((p_vaddr, p_off, p_filesz))
    return segs


def elf_vaddr_to_file(vaddr: int, segs: List[Tuple[int, int, int]]) -> Optional[int]:
    for p_vaddr, p_off, p_filesz in segs:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_off + (vaddr - p_vaddr)
    return None


def _ensure_file_backup(path: str):
    bak_path = path + ".bak"
    if not os.path.exists(bak_path):
        with open(path, "rb") as src, open(bak_path, "wb") as dst:
            dst.write(src.read())


def get_channel_bounds(layout: Dict[str, int], ch_key: str) -> Tuple[int, int]:
    if ch_key == "BGM":
        return (0, layout["sfx_start"])
    if ch_key == "SFX":
        return (layout["sfx_start"], layout["bgsfx_start"])
    if ch_key == "BGSFX":
        return (layout["bgsfx_start"], layout["voice_start"])
    if ch_key == "VOICE":
        return (layout["voice_start"], layout["voice_end"])
    raise ValueError(f"Unknown channel key: {ch_key}")


def validate_layout(layout: Dict[str, int]):
    s = int(layout["sfx_start"])
    b = int(layout["bgsfx_start"])
    v = int(layout["voice_start"])
    e = int(layout["voice_end"])
    if not (0 < s < b < v < e <= VO_MAX_SLTI_LIMIT):
        raise ValueError(
            f"Section boundaries must satisfy 0 < BGM_end({s}) < SFX_end({b}) "
            f"< BGSFX_end({v}) < Voice_end({e}) <= {VO_MAX_SLTI_LIMIT}."
        )


def read_slps_audio_layout(slps_path: str) -> Tuple[Dict[str, int], List[str]]:
    with open(slps_path, "rb") as f:
        data = f.read()
    segs = parse_elf_load_segs(data)

    def rd_u16(va: int) -> int:
        off = elf_vaddr_to_file(va, segs)
        if off is None:
            raise ValueError(f"Could not resolve VA 0x{va:08X} in SLPS_255.99.")
        return struct.unpack_from("<H", data, off)[0]

    def rd_u32(va: int) -> int:
        off = elf_vaddr_to_file(va, segs)
        if off is None:
            raise ValueError(f"Could not resolve VA 0x{va:08X} in SLPS_255.99.")
        return struct.unpack_from("<I", data, off)[0]

    layout = {
        "sfx_start": rd_u16(CH_TABLE_VAS["sfx_min"]),
        "bgsfx_start": rd_u16(CH_TABLE_VAS["bgsfx_min"]),
        "voice_start": rd_u16(CH_TABLE_VAS["voice_min"]),
        "voice_end": rd_u16(CH_TABLE_VAS["voice_max"]),
    }

    warnings: List[str] = []
    expected_ch = [
        ("bgm_min", 0),
        ("bgm_max", layout["sfx_start"]),
        ("sfx_max", layout["bgsfx_start"]),
        ("bgsfx_max", layout["voice_start"]),
    ]
    for name, exp in expected_ch:
        got = rd_u16(CH_TABLE_VAS[name])
        if got != exp:
            warnings.append(f"Channel table {name} (0x{CH_TABLE_VAS[name]:08X}) is {got}, expected {exp}.")

    for key, vas in SLTI_BOUND_VAS.items():
        exp = layout[key]
        for va in vas:
            insn = rd_u32(va)
            if ((insn >> 26) & 0x3F) != 0x0A:
                raise ValueError(f"Unexpected opcode at 0x{va:08X} (0x{insn:08X}); expected slti.")
            imm = insn & 0xFFFF
            if imm != exp:
                warnings.append(f"slti @ 0x{va:08X} ({key}) is {imm}, expected {exp}.")

    for key, vas in ADDIU_BOUND_VAS.items():
        exp = layout[key]
        for va in vas:
            insn = rd_u32(va)
            if ((insn >> 26) & 0x3F) != 0x09:
                raise ValueError(f"Unexpected opcode at 0x{va:08X} (0x{insn:08X}); expected addiu.")
            imm = insn & 0xFFFF
            if imm != exp:
                warnings.append(f"addiu @ 0x{va:08X} ({key}) is {imm}, expected {exp}.")

    return layout, warnings


def patch_slps_audio_layout(slps_path: str, layout: Dict[str, int], make_backup: bool = True) -> bool:
    validate_layout(layout)
    with open(slps_path, "rb") as f:
        data = bytearray(f.read())
    segs = parse_elf_load_segs(data)

    changed = False

    ch_writes = [
        (CH_TABLE_VAS["bgm_min"], 0),
        (CH_TABLE_VAS["bgm_max"], layout["sfx_start"]),
        (CH_TABLE_VAS["voice_min"], layout["voice_start"]),
        (CH_TABLE_VAS["voice_max"], layout["voice_end"]),
        (CH_TABLE_VAS["sfx_min"], layout["sfx_start"]),
        (CH_TABLE_VAS["sfx_max"], layout["bgsfx_start"]),
        (CH_TABLE_VAS["bgsfx_min"], layout["bgsfx_start"]),
        (CH_TABLE_VAS["bgsfx_max"], layout["voice_start"]),
    ]
    for va, val in ch_writes:
        foff = elf_vaddr_to_file(va, segs)
        if foff is None:
            raise ValueError(f"Could not resolve channel table VA 0x{va:08X}.")
        if struct.unpack_from("<H", data, foff)[0] != val:
            struct.pack_into("<H", data, foff, val)
            changed = True

    for key, vas in SLTI_BOUND_VAS.items():
        val = int(layout[key])
        for va in vas:
            foff = elf_vaddr_to_file(va, segs)
            if foff is None:
                raise ValueError(f"Could not resolve slti VA 0x{va:08X}.")
            insn = struct.unpack_from("<I", data, foff)[0]
            if ((insn >> 26) & 0x3F) != 0x0A:
                raise ValueError(f"Expected slti at 0x{va:08X}, found 0x{insn:08X}.")
            rs = (insn >> 21) & 0x1F
            rt = (insn >> 16) & 0x1F
            patched = _enc_slti(rt, rs, val)
            if insn != patched:
                struct.pack_into("<I", data, foff, patched)
                changed = True

    for key, vas in ADDIU_BOUND_VAS.items():
        val = int(layout[key])
        for va in vas:
            foff = elf_vaddr_to_file(va, segs)
            if foff is None:
                raise ValueError(f"Could not resolve addiu VA 0x{va:08X}.")
            insn = struct.unpack_from("<I", data, foff)[0]
            if ((insn >> 26) & 0x3F) != 0x09:
                raise ValueError(f"Expected addiu at 0x{va:08X}, found 0x{insn:08X}.")
            rs = (insn >> 21) & 0x1F
            rt = (insn >> 16) & 0x1F
            patched = _enc_addiu(rt, rs, val)
            if insn != patched:
                struct.pack_into("<I", data, foff, patched)
                changed = True

    guard_off = elf_vaddr_to_file(BGSFX_META_GUARD_VA, segs)
    if guard_off is not None:
        insn = struct.unpack_from("<I", data, guard_off)[0]
        if ((insn >> 26) & 0x3F) == 0x0A:
            rs = (insn >> 21) & 0x1F
            rt = (insn >> 16) & 0x1F
            target_guard = 79 if layout["bgsfx_start"] >= 69 else 0
            patched = _enc_slti(rt, rs, target_guard)
            if insn != patched:
                struct.pack_into("<I", data, guard_off, patched)
                changed = True

    if changed:
        if make_backup:
            _ensure_file_backup(slps_path)
        with open(slps_path, "wb") as f:
            f.write(data)

    return changed


def parse_battle_event_voices(
    data: bytes, segs: List[Tuple[int, int, int]]
) -> List[Dict[str, List[Tuple[int, int]]]]:
    results: List[Dict[str, List[Tuple[int, int]]]] = []
    for b in range(BATTLE_COUNT):
        entry: Dict[str, List[Tuple[int, int]]] = {"shana": [], "enemy": []}
        for side_idx, side_key in ((0, "shana"), (1, "enemy")):
            base_va = (
                BATTLE_EVENT_TABLE_VA
                + b * BATTLE_EVENT_BATTLE_STRIDE
                + side_idx * BATTLE_EVENT_SIDE_STRIDE
            )
            base_off = elf_vaddr_to_file(base_va, segs)
            if base_off is None:
                raise ValueError(f"Could not resolve Battle {b} {side_key} event script @ 0x{base_va:08X}.")
            pos = 0
            while pos + 2 <= BATTLE_EVENT_SIDE_STRIDE:
                op = struct.unpack_from("<H", data, base_off + pos)[0]
                if op == 0xFFFF:
                    break
                step = BATTLE_EVENT_OP_SIZES.get(op)
                if step is None or pos + step > BATTLE_EVENT_SIDE_STRIDE:
                    break
                if op == 0xFF64:
                    arg_va = base_va + pos + 2
                    vo_id = struct.unpack_from("<H", data, base_off + pos + 2)[0]
                    entry[side_key].append((arg_va, vo_id))
                pos += step
        results.append(entry)
    return results


def read_battle_ui_audio(
    slps_path: str,
) -> Tuple[List[Dict[str, int]], Dict[str, int], List[Dict[str, List[Tuple[int, int]]]]]:
    with open(slps_path, "rb") as f:
        data = f.read()
    segs = parse_elf_load_segs(data)

    battles: List[Dict[str, int]] = []
    for b in range(BATTLE_COUNT):
        base_va = BATTLE_TABLE_VA + b * BATTLE_STRIDE
        row: Dict[str, int] = {}
        for key, _, _, field_off, _, _ in BATTLE_AUDIO_FIELDS:
            foff = elf_vaddr_to_file(base_va + field_off, segs)
            if foff is None:
                raise ValueError(f"Could not resolve Battle {b} field {key} @ 0x{base_va + field_off:08X}.")
            row[key] = struct.unpack_from("<H", data, foff)[0]
        battles.append(row)

    hardcoded: Dict[str, int] = {}
    for key, _, va, _, _ in HARDCODED_AUDIO_ADDIUS:
        foff = elf_vaddr_to_file(va, segs)
        if foff is None:
            raise ValueError(f"Could not resolve hardcoded audio VA 0x{va:08X}.")
        insn = struct.unpack_from("<I", data, foff)[0]
        if ((insn >> 26) & 0x3F) != 0x09:
            raise ValueError(f"Expected addiu at 0x{va:08X}, found 0x{insn:08X}.")
        hardcoded[key] = insn & 0xFFFF

    event_voices = parse_battle_event_voices(data, segs)
    return battles, hardcoded, event_voices


def patch_battle_ui_audio(
    slps_path: str,
    layout: Dict[str, int],
    battles: List[Dict[str, int]],
    hardcoded: Dict[str, int],
    event_voices: Optional[List[Dict[str, List[Tuple[int, int]]]]] = None,
    make_backup: bool = True,
) -> bool:
    if len(battles) != BATTLE_COUNT:
        raise ValueError(f"Expected {BATTLE_COUNT} battle rows, got {len(battles)}.")

    with open(slps_path, "rb") as f:
        data = bytearray(f.read())
    segs = parse_elf_load_segs(data)

    changed = False
    for b in range(BATTLE_COUNT):
        base_va = BATTLE_TABLE_VA + b * BATTLE_STRIDE
        row = battles[b]
        for key, label, _, field_off, ch_key, is_pool in BATTLE_AUDIO_FIELDS:
            val = int(row[key])
            ch_min, ch_max = get_channel_bounds(layout, ch_key)
            top_allowed = ch_max - (3 if is_pool else 1)
            if not (ch_min <= val <= top_allowed):
                raise ValueError(
                    f"Battle {b} {label} ({val}) must be inside {ch_key} range [{ch_min} .. {top_allowed}]."
                )
            foff = elf_vaddr_to_file(base_va + field_off, segs)
            if foff is None:
                raise ValueError(f"Could not resolve Battle {b} field {key} @ 0x{base_va + field_off:08X}.")
            if struct.unpack_from("<H", data, foff)[0] != val:
                struct.pack_into("<H", data, foff, val)
                changed = True

    if event_voices is not None:
        vo_min, vo_max = get_channel_bounds(layout, "VOICE")
        for b, sides in enumerate(event_voices):
            for side_key in ("shana", "enemy"):
                for arg_va, val in sides[side_key]:
                    val = int(val)
                    if not (vo_min <= val < vo_max):
                        raise ValueError(
                            f"Battle {b} {side_key.title()} Event Voice ({val}) must be inside VOICE range [{vo_min} .. {vo_max - 1}]."
                        )
                    foff = elf_vaddr_to_file(arg_va, segs)
                    if foff is None:
                        raise ValueError(f"Could not resolve event voice VA 0x{arg_va:08X}.")
                    if struct.unpack_from("<H", data, foff)[0] != val:
                        struct.pack_into("<H", data, foff, val)
                        changed = True

    for key, label, va, _, ch_key in HARDCODED_AUDIO_ADDIUS:
        val = int(hardcoded[key])
        ch_min, ch_max = get_channel_bounds(layout, ch_key)
        if not (ch_min <= val < ch_max):
            raise ValueError(f"{label} ({val}) must be inside {ch_key} range [{ch_min} .. {ch_max - 1}].")
        foff = elf_vaddr_to_file(va, segs)
        if foff is None:
            raise ValueError(f"Could not resolve hardcoded audio VA 0x{va:08X}.")
        insn = struct.unpack_from("<I", data, foff)[0]
        if ((insn >> 26) & 0x3F) != 0x09:
            raise ValueError(f"Expected addiu at 0x{va:08X}, found 0x{insn:08X}.")
        patched = (insn & 0xFFFF0000) | (val & 0xFFFF)
        if insn != patched:
            struct.pack_into("<I", data, foff, patched)
            changed = True

    if changed:
        if make_backup:
            _ensure_file_backup(slps_path)
        with open(slps_path, "wb") as f:
            f.write(data)

    return changed


# ==============================================================================
# ADX & AFS HELPERS
# ==============================================================================
def align_2048(val: int) -> int:
    return (val + 0x7FF) & ~0x7FF


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def read_wav_loop_points(wav_path: str) -> Optional[dict]:
    """
    Inspects a RIFF/WAVE file for embedded loop points from:
      1. 'smpl' chunk with a non-zero loop start
      2. 'cue ' + 'LIST/adtl' ('labl') markers (how FL Studio Playlist Marker loop exports)
      3. 'smpl' chunk starting at 0 (full-track fallback)
    Returns a dict with sample_rate, total_samples, loop_start_sample, loop_end_sample,
    loop_start_sec, loop_end_sec, has_custom_loop, and source description, or None.
    """
    if not wav_path or not os.path.exists(wav_path):
        return None
    try:
        with open(wav_path, "rb") as fp:
            riff = fp.read(12)
            if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
                return None

            sample_rate = 0
            block_align = 0
            data_size = 0
            smpl_loop = None  # (start_smp, end_smp_incl)
            cues: List[Tuple[int, int]] = []
            labels: Dict[int, str] = {}

            while True:
                hdr = fp.read(8)
                if len(hdr) < 8:
                    break
                cid = hdr[:4]
                csz = struct.unpack("<I", hdr[4:8])[0]
                next_pos = fp.tell() + csz + (csz & 1)

                if cid == b"fmt " and csz >= 16:
                    raw = fp.read(16)
                    _, _, sr, _, ba, _ = struct.unpack("<HHIIHH", raw)
                    sample_rate = sr
                    block_align = ba
                elif cid == b"data":
                    data_size = csz
                elif cid == b"smpl" and csz >= 36:
                    raw = fp.read(csz)
                    vals = struct.unpack_from("<9I", raw, 0)
                    num_loops = vals[7]
                    if num_loops >= 1 and len(raw) >= 60:
                        _, _, l_start, l_end, _, _ = struct.unpack_from("<6I", raw, 36)
                        if l_end > l_start:
                            smpl_loop = (l_start, l_end)
                elif cid == b"cue " and csz >= 4:
                    raw = fp.read(csz)
                    num_cues = struct.unpack_from("<I", raw, 0)[0]
                    for k in range(num_cues):
                        off = 4 + k * 24
                        if off + 24 <= len(raw):
                            c_id, c_pos, _, _, _, c_off = struct.unpack_from("<II4sIII", raw, off)
                            cues.append((c_id, c_off if c_off else c_pos))
                elif cid == b"LIST" and csz >= 4:
                    raw = fp.read(csz)
                    if raw[:4] == b"adtl":
                        pos = 4
                        while pos + 8 <= len(raw):
                            sub_id = raw[pos : pos + 4]
                            sub_sz = struct.unpack_from("<I", raw, pos + 4)[0]
                            sub_data = raw[pos + 8 : pos + 8 + sub_sz]
                            if sub_id == b"labl" and len(sub_data) >= 4:
                                c_id = struct.unpack_from("<I", sub_data, 0)[0]
                                txt = sub_data[4:].split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
                                labels[c_id] = txt
                            pos += 8 + sub_sz + (sub_sz & 1)

                fp.seek(next_pos)
    except Exception:
        return None

    if sample_rate <= 0 or block_align <= 0 or data_size <= 0:
        return None

    total_samples = data_size // block_align
    if total_samples <= 1:
        return None

    def _make_result(l_start: int, l_end: int, source: str) -> dict:
        l_start = max(0, min(l_start, total_samples - 1))
        l_end = max(l_start + 1, min(l_end, total_samples))
        return {
            "sample_rate": sample_rate,
            "total_samples": total_samples,
            "loop_start_sample": l_start,
            "loop_end_sample": l_end,
            "loop_start_sec": l_start / float(sample_rate),
            "loop_end_sec": l_end / float(sample_rate),
            "has_custom_loop": (l_start > 0 or l_end < total_samples),
            "source": source,
        }

    # Priority 1: smpl chunk with an explicit non-zero loop start
    if smpl_loop is not None and smpl_loop[0] > 0:
        return _make_result(smpl_loop[0], smpl_loop[1] + 1, "WAV smpl chunk")

    # Priority 2: cue + LIST/adtl markers (FL Studio Playlist Marker loop exports start/end here)
    if cues:
        cue_items = sorted([(pos, labels.get(cid, "")) for cid, pos in cues], key=lambda x: x[0])

        start_tags = {"start", "loop", "loop start", "loop_start", "loopstart", "marker loop"}
        end_tags = {"end", "loop end", "loop_end", "loopend"}

        start_match = next(((p, lbl) for p, lbl in cue_items if lbl.lower() in start_tags), None)
        end_match = next(((p, lbl) for p, lbl in reversed(cue_items) if lbl.lower() in end_tags), None)

        if start_match is not None:
            l_start, s_lbl = start_match
            if end_match is not None and end_match[0] > l_start:
                l_end, e_lbl = end_match
                src = f"WAV cue markers ('{s_lbl}' -> '{e_lbl}')"
            else:
                l_end = total_samples
                src = f"WAV cue marker ('{s_lbl}' -> file end)"
            if l_end > l_start:
                return _make_result(l_start, l_end, src)

        # Fallback: non-zero interior cue marker (e.g. unnamed FL Studio loop marker)
        interior = [(p, lbl) for p, lbl in cue_items if 0 < p < total_samples]
        if interior:
            l_start, s_lbl = interior[0]
            after = [(p, lbl) for p, lbl in cue_items if p > l_start]
            if after:
                l_end, e_lbl = after[-1]
                src = f"WAV cue markers ('{s_lbl or 'cue'}' -> '{e_lbl or 'end'}')"
            else:
                l_end = total_samples
                src = f"WAV cue marker ('{s_lbl or 'cue'}' -> file end)"
            return _make_result(l_start, l_end, src)

    # Priority 3: smpl chunk starting at 0
    if smpl_loop is not None:
        return _make_result(smpl_loop[0], smpl_loop[1] + 1, "WAV smpl chunk (full track)")

    return None


def parse_loop_input(text: str, unit: str) -> Optional[float]:
    """
    Parses a Loop Start/End text field.
    - unit == "Samples": accepts integer sample counts (commas/underscores allowed)
    - unit == "Seconds": accepts float seconds (e.g. '12.5') or M:SS.sss (e.g. '2:19.0')
    Returns None if blank; raises ValueError if invalid or negative.
    """
    s = text.strip()
    if not s:
        return None
    if unit == "Samples":
        cleaned = s.replace(",", "").replace("_", "")
        val = int(cleaned, 10)
        if val < 0:
            raise ValueError("Sample index must be non-negative.")
        return float(val)
    if ":" in s:
        parts = s.split(":")
        if len(parts) == 2:
            mins = float(parts[0])
            secs = float(parts[1])
            val = mins * 60.0 + secs
        elif len(parts) == 3:
            hrs = float(parts[0])
            mins = float(parts[1])
            secs = float(parts[2])
            val = hrs * 3600.0 + mins * 60.0 + secs
        else:
            raise ValueError("Invalid timestamp format.")
    else:
        val = float(s)
    if val < 0:
        raise ValueError("Time value must be non-negative.")
    return val


def format_sec_clean(sec: float) -> str:
    s = f"{sec:.6f}".rstrip("0").rstrip(".")
    return s if s else "0"


def parse_adx_header(hdr: bytes) -> dict:
    info = {
        "valid": False,
        "summary": "Empty / Unknown",
        "channels": 0,
        "sample_rate": 0,
        "total_samples": 0,
        "duration": 0.0,
        "loop": False,
        "loop_start": 0,
        "loop_end": 0,
        "version": 0,
    }
    if len(hdr) < 20:
        return info

    magic, c_off = struct.unpack_from(">HH", hdr, 0)
    if magic != 0x8000 or c_off < 14:
        info["summary"] = "Non-ADX"
        return info

    enc_type = hdr[4]
    channels = hdr[7]
    sample_rate, total_samples = struct.unpack_from(">II", hdr, 8)
    version = hdr[18]

    if sample_rate == 0 or channels == 0 or channels > 8:
        info["summary"] = "Invalid ADX"
        return info

    duration = total_samples / float(sample_rate)
    loop = False
    l_start = 0
    l_end = 0
    if enc_type in (3, 4):
        if version == 3 and len(hdr) >= 0x2C and c_off >= 0x26:
            loop_flag = struct.unpack_from(">I", hdr, 0x18)[0]
            cand_start = struct.unpack_from(">I", hdr, 0x1C)[0]
            cand_end = struct.unpack_from(">I", hdr, 0x24)[0]
            if loop_flag == 1 and cand_end > cand_start and cand_end <= total_samples:
                loop = True
                l_start = cand_start
                l_end = cand_end
        elif version == 4 and len(hdr) >= 0x38 and c_off >= 0x32:
            loop_flag = struct.unpack_from(">I", hdr, 0x24)[0]
            cand_start = struct.unpack_from(">I", hdr, 0x28)[0]
            cand_end = struct.unpack_from(">I", hdr, 0x30)[0]
            if loop_flag == 1 and cand_end > cand_start and cand_end <= total_samples:
                loop = True
                l_start = cand_start
                l_end = cand_end

    ch_str = "Mono" if channels == 1 else ("Stereo" if channels == 2 else f"{channels}ch")
    if loop:
        if l_start > 0 or l_end < total_samples:
            loop_str = f" [Loop {l_start / float(sample_rate):.2f}s-{l_end / float(sample_rate):.2f}s]"
        else:
            loop_str = " [Loop]"
    else:
        loop_str = ""
    fmt_tag = "AHX" if enc_type in (0x10, 0x11) else f"ADX v{version}"
    info.update(
        {
            "valid": True,
            "channels": channels,
            "sample_rate": sample_rate,
            "total_samples": total_samples,
            "duration": duration,
            "loop": loop,
            "loop_start": l_start,
            "loop_end": l_end,
            "version": version,
            "summary": f"{fmt_tag} | {sample_rate}Hz {ch_str} | {duration:.2f}s{loop_str}",
        }
    )
    return info


def normalize_adx_for_vo(
    src_path: str,
    dst_path: str,
    loop: bool = False,
    loop_start_sec: Optional[float] = None,
    loop_end_sec: Optional[float] = None,
    loop_start_sample: Optional[int] = None,
    loop_end_sample: Optional[int] = None,
    source_sample_rate: Optional[int] = None,
) -> dict:
    """
    Rewrites an FFmpeg-encoded ADX into a PS2 VO.AFS-compliant CRI ADX v4 file:
    - Fixes FFmpeg's total_samples = 0 bug by counting exact 18-byte/ch ADX frames
    - Non-looping (SFX / Battle Voice / Story Voice): 40-byte (0x0028) header (c_off = 0x0024)
    - Looping (BGM / BGSFX): 2048-byte (0x0800) header (c_off = 0x07FC) with v4 loop table @ 0x20..0x37
    - Accepts loop points in exact samples or seconds, snapping cleanly to 32-sample CRI ADX frame boundaries
    - Appends a frame-aligned 0x8001 end-of-stream block
    """
    with open(src_path, "rb") as f:
        raw = f.read()

    if len(raw) < 36 or raw[:2] != b"\x80\x00":
        raise ValueError("Encoded audio does not have a valid CRI ADX header (0x8000).")

    orig_c_off = struct.unpack_from(">H", raw, 2)[0]
    orig_data_start = orig_c_off + 4
    enc_type = raw[4]
    block_size = raw[5]
    bit_depth = raw[6]
    channels = raw[7]
    sample_rate = struct.unpack_from(">I", raw, 8)[0]
    highpass = struct.unpack_from(">H", raw, 16)[0] or 500

    if enc_type != 3 or block_size != 18 or bit_depth != 4:
        raise ValueError(f"Unsupported ADX encoding parameters (enc={enc_type}, block={block_size}, bits={bit_depth}).")
    if channels not in (1, 2) or sample_rate == 0:
        raise ValueError(f"Unsupported ADX channels/rate ({channels}ch, {sample_rate}Hz).")

    frame_stride = block_size * channels
    pos = orig_data_start
    end = len(raw)
    while pos + frame_stride <= end:
        if raw[pos] == 0x80 and raw[pos + 1] == 0x01:
            break
        pos += frame_stride

    audio_bytes = raw[orig_data_start:pos]
    num_frames = len(audio_bytes) // frame_stride
    if num_frames == 0:
        raise ValueError("Encoded ADX contains zero audio frames.")

    total_samples = num_frames * 32

    if loop:
        # Compute 32-sample frame-aligned loop points (preferring exact sample counts when provided)
        if loop_start_sample is not None and loop_start_sample > 0:
            scaled_start = (
                loop_start_sample * sample_rate / float(source_sample_rate)
                if source_sample_rate and source_sample_rate != sample_rate
                else float(loop_start_sample)
            )
            l_start_frame = min(num_frames - 1, max(0, int(round(scaled_start / 32.0))))
        elif loop_start_sec is not None and loop_start_sec > 0:
            l_start_frame = min(num_frames - 1, max(0, int(round((loop_start_sec * sample_rate) / 32.0))))
        else:
            l_start_frame = 0

        if loop_end_sample is not None and loop_end_sample > 0:
            scaled_end = (
                loop_end_sample * sample_rate / float(source_sample_rate)
                if source_sample_rate and source_sample_rate != sample_rate
                else float(loop_end_sample)
            )
            l_end_frame = min(num_frames, max(l_start_frame + 1, int(round(scaled_end / 32.0))))
        elif loop_end_sec is not None and loop_end_sec > 0:
            l_end_frame = min(num_frames, max(l_start_frame + 1, int(round((loop_end_sec * sample_rate) / 32.0))))
        else:
            l_end_frame = num_frames

        # Size header so loop_start_byte lands on an exact 0x800 (2048-byte) PS2 DVD sector boundary
        # (yields 0x0800 when l_start_frame == 0; >= 0x40 leaves room for v4 loop table + "(c)CRI")
        min_hdr = 0x40
        hdr_size = (-(l_start_frame * frame_stride)) % 0x800
        while hdr_size < min_hdr:
            hdr_size += 0x800
        c_off = hdr_size - 4

        header = bytearray(hdr_size)
        struct.pack_into(
            ">HHBBBBIIHBB",
            header,
            0,
            0x8000,         # Magic
            c_off,          # Copyright offset -> audio starts at hdr_size
            3,              # Standard ADX
            18,             # Block size
            4,              # Bit depth
            channels,       # 1 or 2
            sample_rate,    # 48000
            total_samples,  # Exact total samples
            highpass,       # 500 Hz
            4,              # ADX v4
            0,              # Flags (unencrypted)
        )

        l_start_sample = l_start_frame * 32
        l_start_byte = hdr_size + l_start_frame * frame_stride
        l_end_sample = l_end_frame * 32
        l_end_byte = hdr_size + l_end_frame * frame_stride

        struct.pack_into(
            ">IIIIII",
            header,
            0x20,
            1,               # AlignmentSamples (0) + LoopEnabled (1)
            1,               # Loop flag / type (1)
            l_start_sample,  # Loop start sample
            l_start_byte,    # Loop start byte offset (exact 0x800 multiple)
            l_end_sample,    # Loop end sample
            l_end_byte,      # Loop end byte offset (exact 0x8001 footer start)
        )
        header[hdr_size - 6 : hdr_size] = b"(c)CRI"

        # Pad the 0x8001 end-of-stream block cleanly to the next 0x800 (2048-byte) sector boundary
        data_end = hdr_size + len(audio_bytes)
        min_end = data_end + max(frame_stride, 18)
        aligned_end = (min_end + 0x7FF) & ~0x7FF
        pad_len = (aligned_end - data_end) - 4
        footer = struct.pack(">HH", 0x8001, pad_len) + (b"\x00" * pad_len)
    else:
        hdr_size = 0x0028
        c_off = 0x0024
        header = bytearray(hdr_size)
        struct.pack_into(
            ">HHBBBBIIHBB",
            header,
            0,
            0x8000,         # Magic
            c_off,          # Copyright offset -> audio starts at 0x0028
            3,              # Standard ADX
            18,             # Block size
            4,              # Bit depth
            channels,       # 1 or 2
            sample_rate,    # 48000
            total_samples,  # Exact total samples
            highpass,       # 500 Hz
            4,              # ADX v4
            0,              # Flags (unencrypted)
        )
        header[0x0022:0x0028] = b"(c)CRI"

        pad_len = frame_stride - 4
        footer = struct.pack(">HH", 0x8001, pad_len) + (b"\x00" * pad_len)

    with open(dst_path, "wb") as f:
        f.write(header)
        f.write(audio_bytes)
        f.write(footer)

    return parse_adx_header(bytes(header))


def get_section_key(fid: int, layout: Dict[str, int]) -> str:
    if fid < layout["sfx_start"]:
        return "BGM"
    if fid < layout["bgsfx_start"]:
        return "SFX"
    if fid < layout["voice_start"]:
        return "BGSFX"
    return "VOICE"


def get_section_label(fid: int, layout: Dict[str, int]) -> str:
    if fid < layout["sfx_start"]:
        return "BGM"
    if fid < layout["bgsfx_start"]:
        return "SFX"
    if fid < layout["voice_start"]:
        return "BGSFX"
    if fid < layout["voice_start"] + BATTLE_VOICE_BLOCK_LEN:
        return "Battle Voice"
    return "Story Voice"


def get_short_script_hint(fid: int, layout: Dict[str, int]) -> str:
    if fid < layout["sfx_start"]:
        return f"-153 Arg1={fid}"
    if fid < layout["bgsfx_start"]:
        return f"-154 Arg1={fid - layout['sfx_start']}"
    if fid < layout["voice_start"]:
        return f"-157 Arg1={fid - layout['bgsfx_start']}"
    return f"-156 Arg1={fid}"


@dataclass
class AudioEntry:
    name: str
    size: int
    source_kind: str  # "afs" or "file"
    afs_offset: int = 0
    file_path: Optional[str] = None
    dir_meta: bytes = b"\x00" * 16
    adx_summary: str = ""
    adx_valid: bool = True
    sample_rate: int = 0
    channels: int = 0
    total_samples: int = 0
    loop: bool = False
    loop_start: int = 0
    loop_end: int = 0
    status: str = "Saved"
    orig_index: Optional[int] = None


class VOAFSArchive:
    def __init__(self):
        self.path: Optional[str] = None
        self.entries: List[AudioEntry] = []
        self.has_dir: bool = False
        self.dir_ptr_mode: str = "none"
        self.dirty: bool = False

    def load(self, afs_path: str, progress_cb=None):
        file_size = os.path.getsize(afs_path)
        entries: List[AudioEntry] = []
        has_dir = False
        dir_ptr_mode = "none"

        with open(afs_path, "rb") as f:
            if f.read(4) != b"AFS\x00":
                raise ValueError("Selected file is not a valid AFS archive (missing 'AFS\\0' magic).")
            file_count, = struct.unpack("<I", f.read(4))
            raw_toc = [struct.unpack("<II", f.read(8)) for _ in range(file_count)]

            dir_off, dir_sz = 0, 0
            after_pos = 8 + file_count * 8
            if after_pos + 8 <= file_size:
                f.seek(after_pos)
                cand_off, cand_sz = struct.unpack("<II", f.read(8))
                if cand_off > 0 and cand_sz >= file_count * 48 and cand_off + cand_sz <= file_size:
                    dir_off, dir_sz = cand_off, cand_sz
                    has_dir = True
                    dir_ptr_mode = "after_entries"

            if not has_dir:
                first_off = min((off for off, sz in raw_toc if off > 0), default=0)
                if first_off >= after_pos + 8:
                    f.seek(first_off - 8)
                    cand_off, cand_sz = struct.unpack("<II", f.read(8))
                    if cand_off > 0 and cand_sz >= file_count * 48 and cand_off + cand_sz <= file_size:
                        dir_off, dir_sz = cand_off, cand_sz
                        has_dir = True
                        dir_ptr_mode = "end_of_header"

            dir_names = []
            dir_metas = []
            if has_dir:
                f.seek(dir_off)
                dir_blob = f.read(file_count * 48)
                for i in range(file_count):
                    rec = dir_blob[i * 48 : (i + 1) * 48]
                    raw_name = rec[:32].split(b"\x00", 1)[0]
                    try:
                        name = raw_name.decode("shift_jis")
                    except Exception:
                        name = raw_name.decode("ascii", errors="replace")
                    dir_names.append(name or f"VO_{i:04d}.adx")
                    dir_metas.append(rec[32:48])
            else:
                dir_names = [f"VO_{i:04d}.adx" for i in range(file_count)]
                dir_metas = [b"\x00" * 16 for _ in range(file_count)]

            for i, (off, sz) in enumerate(raw_toc):
                if sz > 0 and off + min(sz, 64) <= file_size:
                    f.seek(off)
                    hdr = f.read(min(sz, 64))
                    adx = parse_adx_header(hdr)
                else:
                    adx = parse_adx_header(b"")

                entries.append(
                    AudioEntry(
                        name=dir_names[i],
                        size=sz,
                        source_kind="afs",
                        afs_offset=off,
                        dir_meta=dir_metas[i],
                        adx_summary=adx["summary"],
                        adx_valid=adx["valid"],
                        sample_rate=adx["sample_rate"],
                        channels=adx["channels"],
                        total_samples=adx["total_samples"],
                        loop=adx["loop"],
                        loop_start=adx["loop_start"],
                        loop_end=adx["loop_end"],
                        status="Saved",
                        orig_index=i,
                    )
                )
                if progress_cb and (i % 250 == 0 or i == file_count - 1):
                    progress_cb(i + 1, file_count)

        self.path = afs_path
        self.entries = entries
        self.has_dir = has_dir
        self.dir_ptr_mode = dir_ptr_mode
        self.dirty = False

    def extract_entry(self, idx: int, out_path: str):
        entry = self.entries[idx]
        if entry.source_kind == "file" and entry.file_path:
            with open(entry.file_path, "rb") as src, open(out_path, "wb") as dst:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
        else:
            if not self.path:
                raise ValueError("No VO.AFS archive is loaded.")
            with open(self.path, "rb") as src, open(out_path, "wb") as dst:
                src.seek(entry.afs_offset)
                rem = entry.size
                while rem > 0:
                    chunk = src.read(min(1024 * 1024, rem))
                    if not chunk:
                        break
                    dst.write(chunk)
                    rem -= len(chunk)

    def save(self, out_path: Optional[str] = None, progress_cb=None):
        if not self.path and not out_path:
            raise ValueError("No output VO.AFS path specified.")
        target_path = out_path or self.path
        tmp_path = target_path + ".tmp"

        file_count = len(self.entries)
        header_raw_size = 8 + (file_count + 1) * 8
        header_size = align_2048(header_raw_size)

        toc_offsets: List[Tuple[int, int]] = []
        new_afs_offsets: List[int] = []
        cur_pos = header_size

        src_afs = open(self.path, "rb") if self.path and os.path.exists(self.path) else None
        try:
            with open(tmp_path, "wb") as dst:
                dst.write(b"\x00" * header_size)

                for i, entry in enumerate(self.entries):
                    if entry.size == 0:
                        toc_offsets.append((0, 0))
                        new_afs_offsets.append(0)
                    else:
                        entry_off = cur_pos
                        written = 0
                        if entry.source_kind == "file":
                            with open(entry.file_path, "rb") as ext_f:
                                while True:
                                    buf = ext_f.read(1024 * 1024)
                                    if not buf:
                                        break
                                    dst.write(buf)
                                    written += len(buf)
                        else:
                            if src_afs is None:
                                raise ValueError("Original VO.AFS is unavailable for copying unchanged tracks.")
                            src_afs.seek(entry.afs_offset)
                            rem = entry.size
                            while rem > 0:
                                buf = src_afs.read(min(1024 * 1024, rem))
                                if not buf:
                                    raise IOError(f"Unexpected EOF reading track #{i} from {self.path}.")
                                dst.write(buf)
                                written += len(buf)
                                rem -= len(buf)

                        pad = align_2048(written) - written
                        if pad > 0:
                            dst.write(b"\x00" * pad)

                        toc_offsets.append((entry_off, written))
                        new_afs_offsets.append(entry_off)
                        cur_pos = entry_off + written + pad

                    if progress_cb and (i % 64 == 0 or i == file_count - 1):
                        progress_cb(i + 1, file_count)

                dir_off, dir_sz = 0, 0
                if self.has_dir:
                    dir_off = cur_pos
                    dir_buf = bytearray()
                    for i, entry in enumerate(self.entries):
                        enc_name = entry.name.encode("shift_jis", errors="replace")[:31]
                        name_field = enc_name.ljust(32, b"\x00")
                        meta = bytearray(entry.dir_meta if len(entry.dir_meta) == 16 else b"\x00" * 16)
                        struct.pack_into("<I", meta, 12, toc_offsets[i][1])
                        dir_buf.extend(name_field)
                        dir_buf.extend(meta)
                    dir_sz = len(dir_buf)
                    dst.write(dir_buf)
                    pad = align_2048(dir_sz) - dir_sz
                    if pad > 0:
                        dst.write(b"\x00" * pad)

                header = bytearray(header_size)
                struct.pack_into("<4sI", header, 0, b"AFS\x00", file_count)
                for i, (off, sz) in enumerate(toc_offsets):
                    struct.pack_into("<II", header, 8 + i * 8, off, sz)

                if self.has_dir:
                    ptr_pos = (
                        header_size - 8
                        if self.dir_ptr_mode == "end_of_header"
                        else 8 + file_count * 8
                    )
                    struct.pack_into("<II", header, ptr_pos, dir_off, dir_sz)

                dst.seek(0)
                dst.write(header)
        except Exception:
            if src_afs is not None:
                src_afs.close()
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            raise
        else:
            if src_afs is not None:
                src_afs.close()

        os.replace(tmp_path, target_path)
        self.path = target_path

        for i, entry in enumerate(self.entries):
            entry.source_kind = "afs"
            entry.afs_offset = new_afs_offsets[i]
            entry.size = toc_offsets[i][1]
            entry.file_path = None
            entry.status = "Saved"
            entry.orig_index = i
        self.dirty = False


# ==============================================================================
# MAIN APPLICATION
# ==============================================================================
class ShanaSoundManager(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana Sound Manager")
        self.geometry("1220x790")
        self.minsize(1040, 680)

        self._temp_import_files: List[str] = []

        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("shana.sound.manager")
        except Exception:
            pass

        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        icon_path = os.path.join(self.base_dir, "mea.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        # Locate VBin tools (works whether launched from bin/ or root)
        vbin_direct = os.path.join(self.base_dir, "VBin")
        vbin_nested = os.path.join(self.base_dir, "bin", "VBin")
        self.vbin_dir = vbin_direct if os.path.isdir(vbin_direct) else vbin_nested
        self.vgmstream_path = os.path.join(self.vbin_dir, "vgmstream", "vgmstream-cli.exe")
        self.ffmpeg_path = os.path.join(self.vbin_dir, "ffmpeg", "bin", "ffmpeg.exe")

        self.archive = VOAFSArchive()
        self.slps_path: Optional[str] = None
        self.vo_path: Optional[str] = None
        self.busy: bool = False

        # Live section layout vs. last-saved on-disk SLPS layout
        self.layout: Dict[str, int] = dict(VO_STOCK_LAYOUT)
        self.disk_layout: Dict[str, int] = dict(VO_STOCK_LAYOUT)
        self.layout_dirty: bool = False

        # Battle & UI audio state
        self.battle_rows: List[Dict[str, int]] = [dict(r) for r in STOCK_BATTLE_VALUES]
        self.hardcoded_vals: Dict[str, int] = {k: sv for k, _, _, sv, _ in HARDCODED_AUDIO_ADDIUS}
        self.battle_event_voices: List[Dict[str, List[Tuple[int, int]]]] = [
            {"shana": [], "enemy": []} for _ in range(BATTLE_COUNT)
        ]
        self.stock_event_voices: List[Dict[str, List[Tuple[int, int]]]] = [
            {"shana": [], "enemy": []} for _ in range(BATTLE_COUNT)
        ]
        self.battle_dirty: bool = False
        self.selected_battle_idx: int = 0

        self.var_slps = tk.StringVar()
        self.var_vo = tk.StringVar()
        self.var_filter = tk.StringVar(value=FILTER_OPTIONS[0])
        self.var_search = tk.StringVar()
        self.var_add_section = tk.StringVar(value="BGM")
        self.var_auto_patch_slps = tk.BooleanVar(value=True)
        self.var_use_wav_markers = tk.BooleanVar(value=True)

        # Converter tab state
        self.var_dec_in = tk.StringVar()
        self.var_dec_out = tk.StringVar()
        self.var_dec_no_loop = tk.BooleanVar(value=True)

        self.var_enc_in = tk.StringVar()
        self.var_enc_out = tk.StringVar()
        self.var_enc_preset = tk.StringVar(value=list(ENCODE_PRESETS.keys())[0])
        self.var_enc_loop = tk.BooleanVar(value=True)
        self.var_enc_auto_wav_markers = tk.BooleanVar(value=True)
        self.var_enc_loop_unit = tk.StringVar(value="Seconds")
        self._prev_enc_loop_unit = "Seconds"
        self.var_enc_loop_start = tk.StringVar(value="0")
        self.var_enc_loop_end = tk.StringVar(value="")
        self._enc_wav_info: Optional[dict] = None

        self.battle_field_vars = {k: tk.StringVar() for k, *_ in BATTLE_AUDIO_FIELDS}
        self.battle_field_hints: Dict[str, tk.Label] = {}
        self.event_field_vars = {"shana": tk.StringVar(), "enemy": tk.StringVar()}
        self.event_field_entries: Dict[str, tk.Entry] = {}
        self.event_field_hints: Dict[str, tk.Label] = {}
        self.hardcoded_vars = {k: tk.StringVar(value=str(sv)) for k, _, _, sv, _ in HARDCODED_AUDIO_ADDIUS}
        self.hardcoded_hints: Dict[str, tk.Label] = {}

        self._setup_ui()
        self._auto_detect_extracted_iso()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # UI CONSTRUCTION
    # ------------------------------------------------------------------
    def _setup_ui(self):
        # --- Shared Top File Loader Frame ---
        files_lf = tk.LabelFrame(self, text="Project Files (SLPS_255.99 & DATA/VO.AFS)", padx=8, pady=6)
        files_lf.pack(fill=tk.X, padx=10, pady=(8, 4))

        tk.Label(files_lf, text="SLPS_255.99:", width=12, anchor="e").grid(row=0, column=0, padx=4, pady=2)
        tk.Entry(files_lf, textvariable=self.var_slps, state="readonly").grid(row=0, column=1, sticky="ew", padx=4, pady=2)
        tk.Button(files_lf, text="Browse SLPS...", width=14, command=self.browse_slps).grid(row=0, column=2, padx=4, pady=2)
        tk.Button(
            files_lf, text="Load @ISO Folder...", width=18, bg="lightblue",
            command=self.browse_extracted_folder
        ).grid(row=0, column=3, rowspan=2, padx=(6, 2), pady=2, sticky="ns")

        tk.Label(files_lf, text="VO.AFS:", width=12, anchor="e").grid(row=1, column=0, padx=4, pady=2)
        tk.Entry(files_lf, textvariable=self.var_vo, state="readonly").grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        tk.Button(files_lf, text="Browse VO.AFS...", width=14, command=self.browse_vo_afs).grid(row=1, column=2, padx=4, pady=2)
        files_lf.columnconfigure(1, weight=1)

        # --- Notebook Tabs ---
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        self.tab_vo = tk.Frame(self.notebook)
        self.tab_battle = tk.Frame(self.notebook)
        self.tab_conv = tk.Frame(self.notebook)
        self.notebook.add(self.tab_vo, text="  VO.AFS & Section Layout  ")
        self.notebook.add(self.tab_battle, text="  Battle, Menu & UI Audio (SLPS)  ")
        self.notebook.add(self.tab_conv, text="  Audio Converter (vgmstream / FFmpeg)  ")

        self.action_buttons: List[tk.Button] = []
        self._build_vo_tab(self.tab_vo)
        self._build_battle_tab(self.tab_battle)
        self._build_converter_tab(self.tab_conv)

        # --- Shared Status & Progress Bar ---
        stat_bar = tk.Frame(self)
        stat_bar.pack(fill=tk.X, padx=10, pady=(2, 8))
        self.lbl_status = tk.Label(stat_bar, text="Ready.", fg="gray40", anchor="w")
        self.lbl_status.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.progress = ttk.Progressbar(stat_bar, mode="determinate", length=220)
        self.progress.pack(side=tk.RIGHT, padx=(8, 0))

    def _build_vo_tab(self, parent: tk.Frame):
        # --- Live Section Layout Bar ---
        lay_lf = tk.LabelFrame(
            parent,
            text="Contiguous VO.AFS Section Layout (In-Place PH[0] SLPS Boundaries — No PT_LOAD Needed)",
            padx=8, pady=6,
        )
        lay_lf.pack(fill=tk.X, padx=6, pady=(6, 4))

        row_badges = tk.Frame(lay_lf)
        row_badges.pack(fill=tk.X)
        self.lbl_layout_badges = tk.Label(
            row_badges,
            text="",
            font=("Segoe UI", 9, "bold"),
            fg="navy",
            anchor="w",
        )
        self.lbl_layout_badges.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.lbl_slps_state = tk.Label(row_badges, text="SLPS: Not loaded", fg="gray40")
        self.lbl_slps_state.pack(side=tk.RIGHT, padx=4)

        row_opts = tk.Frame(lay_lf)
        row_opts.pack(fill=tk.X, pady=(6, 0))

        tk.Checkbutton(
            row_opts,
            text="Auto-patch SLPS_255.99 bounds & Battle/UI tables on Save",
            variable=self.var_auto_patch_slps,
        ).pack(side=tk.LEFT, padx=(0, 14))

        tk.Checkbutton(
            row_opts,
            text="Auto-use embedded WAV loop markers (cue / smpl) on BGM/BGSFX import",
            variable=self.var_use_wav_markers,
        ).pack(side=tk.LEFT, padx=(0, 14))

        self.btn_sync_slps_only = tk.Button(
            row_opts, text="Sync SLPS Bounds Only", bg="moccasin",
            command=self.sync_slps_bounds_only
        )
        self.btn_sync_slps_only.pack(side=tk.RIGHT)
        self.action_buttons.append(self.btn_sync_slps_only)

        # --- Filter & Summary Bar ---
        filt_bar = tk.Frame(parent)
        filt_bar.pack(fill=tk.X, padx=6, pady=(4, 2))

        tk.Label(filt_bar, text="Filter:").pack(side=tk.LEFT, padx=(0, 4))
        cbo_filter = ttk.Combobox(
            filt_bar, textvariable=self.var_filter, values=FILTER_OPTIONS,
            state="readonly", width=22
        )
        cbo_filter.pack(side=tk.LEFT, padx=(0, 12))
        cbo_filter.bind("<<ComboboxSelected>>", lambda e: self.refresh_tree())

        tk.Label(filt_bar, text="Search (ID / Name):").pack(side=tk.LEFT, padx=(0, 4))
        ent_search = tk.Entry(filt_bar, textvariable=self.var_search, width=24)
        ent_search.pack(side=tk.LEFT, padx=(0, 6))
        ent_search.bind("<KeyRelease>", lambda e: self.refresh_tree())
        tk.Button(filt_bar, text="Clear", command=self._clear_search).pack(side=tk.LEFT)

        self.lbl_vo_summary = tk.Label(filt_bar, text="VO.AFS: Not loaded", fg="darkblue", font=("Segoe UI", 9, "bold"))
        self.lbl_vo_summary.pack(side=tk.RIGHT, padx=4)

        # --- Main Treeview ---
        tree_frame = tk.Frame(parent)
        tree_frame.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)

        cols = ("fid", "dkz", "section", "name", "size", "format", "script", "status")
        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="extended")
        headings = [
            ("fid", "ID (0-based)", 82, "center"),
            ("dkz", "DkZ #", 68, "center"),
            ("section", "Section", 110, "center"),
            ("name", "Filename", 175, "w"),
            ("size", "Size", 82, "e"),
            ("format", "ADX Info", 235, "w"),
            ("script", "Script Opcode Arg", 170, "w"),
            ("status", "Status", 82, "center"),
        ]
        for cid, text, width, anchor in headings:
            self.tree.heading(cid, text=text)
            self.tree.column(cid, width=width, anchor=anchor, stretch=(cid in ("name", "format", "script")))

        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(tree_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        self.tree.tag_configure("modified", background="#fff7d6")
        self.tree.tag_configure("added", background="#e6f7e6")
        self.tree.tag_configure("invalid", foreground="firebrick")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        # --- Selected Entry Script Reference Bar ---
        info_lf = tk.LabelFrame(parent, text="Selected Track Usage", padx=8, pady=4)
        info_lf.pack(fill=tk.X, padx=6, pady=(2, 4))
        self.lbl_selection_info = tk.Label(
            info_lf, text="Select a track to see its exact VO.AFS index and script opcode arguments.",
            anchor="w", justify="left", fg="gray30"
        )
        self.lbl_selection_info.pack(fill=tk.X)

        # --- Action Buttons ---
        act_bar = tk.Frame(parent)
        act_bar.pack(fill=tk.X, padx=6, pady=(2, 6))

        tk.Label(act_bar, text="Target:").pack(side=tk.LEFT, padx=(0, 4))
        cbo_add = ttk.Combobox(
            act_bar, textvariable=self.var_add_section, values=ADD_SECTION_CHOICES,
            state="readonly", width=7
        )
        cbo_add.pack(side=tk.LEFT, padx=(0, 4))

        btn_specs = [
            ("Add .ADX...", "#d4f0d4", self.add_tracks_to_section),
            ("Insert Before...", "#e6f2ff", self.insert_track),
            ("Replace...", "#fff0c2", self.replace_track),
            ("Remove", "#ffd6d6", self.remove_tracks),
            ("Up", None, lambda: self.move_track_in_section(-1)),
            ("Down", None, lambda: self.move_track_in_section(1)),
            ("Extract .ADX...", "#e8e8ff", self.extract_tracks),
            ("Extract .WAV...", "#d6f5f5", self.extract_tracks_as_wav),
        ]
        for text, bg, cmd in btn_specs:
            kw = {"bg": bg} if bg else {}
            b = tk.Button(act_bar, text=text, command=cmd, padx=6, **kw)
            b.pack(side=tk.LEFT, padx=(0, 4))
            self.action_buttons.append(b)

        self.btn_save = tk.Button(
            act_bar, text="Save VO.AFS & Sync SLPS", bg="lightgreen",
            font=("Segoe UI", 9, "bold"), padx=12, command=self.save_all
        )
        self.btn_save.pack(side=tk.RIGHT)
        self.action_buttons.append(self.btn_save)

        self._update_layout_display()

    def _build_battle_tab(self, parent: tk.Frame):
        tbl_lf = tk.LabelFrame(
            parent,
            text="10-Battle Audio Table (SLPS @ 0x002409E0 & Cut-In Events @ 0x002431D0 — Raw 0-based VO.AFS IDs)",
            padx=8, pady=6,
        )
        tbl_lf.pack(fill=tk.BOTH, expand=True, padx=6, pady=(6, 4))

        b_cols = ("battle",) + tuple(k for k, *_ in BATTLE_AUDIO_FIELDS) + ("shana_evt", "enemy_evt")
        self.battle_tree = ttk.Treeview(tbl_lf, columns=b_cols, show="headings", height=10, selectmode="browse")
        self.battle_tree.heading("battle", text="Battle")
        self.battle_tree.column("battle", width=72, anchor="center", stretch=False)
        for key, _, short_col, _, _, _ in BATTLE_AUDIO_FIELDS:
            self.battle_tree.heading(key, text=short_col)
            self.battle_tree.column(key, width=74, anchor="center", stretch=True)
        for cid, hdr in (("shana_evt", "Shana Evt"), ("enemy_evt", "Enemy Evt")):
            self.battle_tree.heading(cid, text=hdr)
            self.battle_tree.column(cid, width=78, anchor="center", stretch=True)

        self.battle_tree.pack(fill=tk.BOTH, expand=True)
        self.battle_tree.tag_configure("modified", background="#fff7d6")
        self.battle_tree.bind("<<TreeviewSelect>>", self._on_battle_select)

        edit_lf = tk.LabelFrame(
            parent,
            text="Edit Selected Battle (Pool 1 & 2 randomly pick Base, Base+1, or Base+2; Event fields take comma-separated IDs if multiple)",
            padx=8, pady=6,
        )
        edit_lf.pack(fill=tk.X, padx=6, pady=4)

        self.lbl_battle_edit_hdr = tk.Label(edit_lf, text="Battle 0 (0x002409E0)", font=("Segoe UI", 9, "bold"), fg="darkblue")
        self.lbl_battle_edit_hdr.grid(row=0, column=0, columnspan=6, sticky="w", pady=(0, 4))

        for idx, (key, label, _, _, _, _) in enumerate(BATTLE_AUDIO_FIELDS):
            r = 1 + (idx // 3)
            c = (idx % 3) * 3
            tk.Label(edit_lf, text=f"{label}:", anchor="e").grid(row=r, column=c, sticky="e", padx=(6, 4), pady=2)
            ent = tk.Entry(edit_lf, textvariable=self.battle_field_vars[key], width=8, justify="center")
            ent.grid(row=r, column=c + 1, sticky="w", padx=(0, 4), pady=2)
            ent.bind("<KeyRelease>", lambda e, k=key: self._update_battle_field_hint(k))
            hint = tk.Label(edit_lf, text="", fg="gray45", anchor="w", width=20)
            hint.grid(row=r, column=c + 2, sticky="w", padx=(0, 8), pady=2)
            self.battle_field_hints[key] = hint

        for col_idx, (side_key, label) in enumerate((("shana", "Shana Event (-156)"), ("enemy", "Enemy Event (-156)"))):
            c = col_idx * 3
            tk.Label(edit_lf, text=f"{label}:", anchor="e").grid(row=5, column=c, sticky="e", padx=(6, 4), pady=2)
            ent = tk.Entry(edit_lf, textvariable=self.event_field_vars[side_key], width=12, justify="center")
            ent.grid(row=5, column=c + 1, sticky="w", padx=(0, 4), pady=2)
            ent.bind("<KeyRelease>", lambda e, sk=side_key: self._update_event_field_hint(sk))
            self.event_field_entries[side_key] = ent
            hint = tk.Label(edit_lf, text="", fg="gray45", anchor="w", width=20)
            hint.grid(row=5, column=c + 2, sticky="w", padx=(0, 8), pady=2)
            self.event_field_hints[side_key] = hint

        row_b_btns = tk.Frame(edit_lf)
        row_b_btns.grid(row=6, column=0, columnspan=9, sticky="ew", pady=(6, 0))

        b_apply = tk.Button(row_b_btns, text="Apply to Battle Row", bg="#d4f0d4", command=self.apply_selected_battle_row)
        b_apply.pack(side=tk.LEFT, padx=(0, 6))
        b_reset_row = tk.Button(row_b_btns, text="Restore Row to Stock (Shifted)", command=self.restore_selected_battle_row)
        b_reset_row.pack(side=tk.LEFT, padx=6)
        self.action_buttons.extend([b_apply, b_reset_row])

        hc_lf = tk.LabelFrame(
            parent,
            text="Hardcoded Menu/Battle BGM & Battle/UI SFX (PH[0] addiu Immediates — Raw 0-based VO.AFS IDs)",
            padx=8, pady=6,
        )
        hc_lf.pack(fill=tk.X, padx=6, pady=4)

        for idx, (key, label, _, _, _) in enumerate(HARDCODED_AUDIO_ADDIUS):
            r = idx // 2
            c = (idx % 2) * 3
            tk.Label(hc_lf, text=f"{label}:", anchor="e").grid(row=r, column=c, sticky="e", padx=(6, 4), pady=2)
            ent = tk.Entry(hc_lf, textvariable=self.hardcoded_vars[key], width=8, justify="center")
            ent.grid(row=r, column=c + 1, sticky="w", padx=(0, 4), pady=2)
            ent.bind("<KeyRelease>", lambda e, k=key: self._on_hardcoded_edit(k))
            hint = tk.Label(hc_lf, text="", fg="gray45", anchor="w", width=26)
            hint.grid(row=r, column=c + 2, sticky="w", padx=(0, 10), pady=2)
            self.hardcoded_hints[key] = hint

        b_foot = tk.Frame(parent)
        b_foot.pack(fill=tk.X, padx=6, pady=(4, 6))

        b_reset_all = tk.Button(b_foot, text="Restore All Battle & UI to Stock (Shifted)", command=self.restore_all_battle_stock)
        b_reset_all.pack(side=tk.LEFT)

        self.lbl_battle_dirty = tk.Label(b_foot, text="", fg="darkorange")
        self.lbl_battle_dirty.pack(side=tk.LEFT, padx=12)

        b_patch = tk.Button(
            b_foot, text="Patch Battle & UI Audio to SLPS", bg="lightgreen",
            font=("Segoe UI", 9, "bold"), padx=12, command=self.save_battle_ui_to_slps
        )
        b_patch.pack(side=tk.RIGHT)
        self.action_buttons.extend([b_reset_all, b_patch])

        self._refresh_battle_tree(select_idx=0)
        self._refresh_all_hardcoded_hints()

    def _build_converter_tab(self, parent: tk.Frame):
        # --- Tool Availability Banner ---
        tool_bar = tk.Frame(parent)
        tool_bar.pack(fill=tk.X, padx=10, pady=(10, 4))

        vgm_ok = os.path.exists(self.vgmstream_path)
        ff_ok = os.path.exists(self.ffmpeg_path)
        tk.Label(
            tool_bar,
            text=f"vgmstream-cli.exe: {'Found' if vgm_ok else 'Missing (install via Hub)'}",
            fg="darkgreen" if vgm_ok else "firebrick",
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 24))
        tk.Label(
            tool_bar,
            text=f"ffmpeg.exe: {'Found' if ff_ok else 'Missing (install via Hub)'}",
            fg="darkgreen" if ff_ok else "firebrick",
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT)

        # --- Section 1: Decode ADX -> WAV (vgmstream) ---
        dec_lf = tk.LabelFrame(parent, text="Decode ADX to WAV (vgmstream)", padx=12, pady=12)
        dec_lf.pack(fill=tk.X, padx=10, pady=8)
        dec_lf.columnconfigure(1, weight=1)

        tk.Label(dec_lf, text="Input .ADX File:", width=16, anchor="e").grid(row=0, column=0, padx=4, pady=6)
        tk.Entry(dec_lf, textvariable=self.var_dec_in).grid(row=0, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(dec_lf, text="Browse...", width=12, command=self._browse_dec_in).grid(row=0, column=2, padx=4, pady=6)

        tk.Label(dec_lf, text="Output .WAV File:", width=16, anchor="e").grid(row=1, column=0, padx=4, pady=6)
        tk.Entry(dec_lf, textvariable=self.var_dec_out).grid(row=1, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(dec_lf, text="Browse...", width=12, command=self._browse_dec_out).grid(row=1, column=2, padx=4, pady=6)

        tk.Checkbutton(
            dec_lf,
            text="Ignore loop points (export single playthrough instead of 2x loop fade)",
            variable=self.var_dec_no_loop,
        ).grid(row=2, column=1, sticky="w", padx=4, pady=(2, 8))

        dec_btn_row = tk.Frame(dec_lf)
        dec_btn_row.grid(row=3, column=0, columnspan=3, pady=(4, 0))
        btn_dec = tk.Button(
            dec_btn_row, text="Decode ADX to WAV", bg="lightblue",
            font=("Segoe UI", 10, "bold"), padx=16, pady=4,
            command=self.run_decode_adx_to_wav,
        )
        btn_dec.pack(side=tk.LEFT, padx=6)
        self.action_buttons.append(btn_dec)

        # --- Section 2: Encode Audio -> PS2 ADX (FFmpeg + CRI ADX v4 Normalizer) ---
        enc_lf = tk.LabelFrame(
            parent,
            text="Encode Audio (WAV / MP3 / FLAC / OGG) to PS2 VO.AFS ADX (FFmpeg + CRI ADX v4 Header)",
            padx=12, pady=12,
        )
        enc_lf.pack(fill=tk.X, padx=10, pady=8)
        enc_lf.columnconfigure(1, weight=1)

        tk.Label(enc_lf, text="Input Audio File:", width=16, anchor="e").grid(row=0, column=0, padx=4, pady=6)
        tk.Entry(enc_lf, textvariable=self.var_enc_in).grid(row=0, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(enc_lf, text="Browse...", width=12, command=self._browse_enc_in).grid(row=0, column=2, padx=4, pady=6)

        tk.Label(enc_lf, text="Output .ADX File:", width=16, anchor="e").grid(row=1, column=0, padx=4, pady=6)
        tk.Entry(enc_lf, textvariable=self.var_enc_out).grid(row=1, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(enc_lf, text="Browse...", width=12, command=self._browse_enc_out).grid(row=1, column=2, padx=4, pady=6)

        tk.Label(enc_lf, text="Target Preset:", width=16, anchor="e").grid(row=2, column=0, padx=4, pady=6)
        cbo_preset = ttk.Combobox(
            enc_lf, textvariable=self.var_enc_preset, values=list(ENCODE_PRESETS.keys()),
            state="readonly", width=46
        )
        cbo_preset.grid(row=2, column=1, sticky="w", padx=6, pady=6)
        cbo_preset.bind("<<ComboboxSelected>>", self._on_encode_preset_change)

        loop_row = tk.Frame(enc_lf)
        loop_row.grid(row=3, column=1, columnspan=2, sticky="w", padx=4, pady=(4, 4))

        tk.Checkbutton(
            loop_row, text="Enable Loop", variable=self.var_enc_loop,
            command=self._toggle_loop_entries,
        ).pack(side=tk.LEFT, padx=(0, 12))

        tk.Label(loop_row, text="Units:").pack(side=tk.LEFT, padx=(0, 4))
        self.cbo_loop_unit = ttk.Combobox(
            loop_row, textvariable=self.var_enc_loop_unit, values=["Seconds", "Samples"],
            state="readonly", width=9,
        )
        self.cbo_loop_unit.pack(side=tk.LEFT, padx=(0, 12))
        self.cbo_loop_unit.bind("<<ComboboxSelected>>", self._on_loop_unit_change)

        tk.Label(loop_row, text="Loop Start:").pack(side=tk.LEFT, padx=(0, 4))
        self.ent_loop_start = tk.Entry(loop_row, textvariable=self.var_enc_loop_start, width=11, justify="center")
        self.ent_loop_start.pack(side=tk.LEFT, padx=(0, 12))

        tk.Label(loop_row, text="Loop End (blank = end):").pack(side=tk.LEFT, padx=(0, 4))
        self.ent_loop_end = tk.Entry(loop_row, textvariable=self.var_enc_loop_end, width=11, justify="center")
        self.ent_loop_end.pack(side=tk.LEFT, padx=(0, 10))

        self.btn_read_wav_markers = tk.Button(
            loop_row, text="Read WAV Markers", command=lambda: self._inspect_enc_wav_markers(force_fill=True)
        )
        self.btn_read_wav_markers.pack(side=tk.LEFT)

        marker_row = tk.Frame(enc_lf)
        marker_row.grid(row=4, column=1, columnspan=2, sticky="w", padx=4, pady=(0, 6))
        tk.Checkbutton(
            marker_row,
            text="Auto-fill loop points from WAV markers (FL Studio cue / smpl)",
            variable=self.var_enc_auto_wav_markers,
        ).pack(side=tk.LEFT, padx=(0, 14))
        self.lbl_enc_wav_markers = tk.Label(marker_row, text="", fg="gray45", anchor="w")
        self.lbl_enc_wav_markers.pack(side=tk.LEFT)

        tk.Label(
            enc_lf,
            text=(
                "Automatically resamples to 48000 Hz, fixes FFmpeg's sample-count bug, snaps loop points to 32-sample ADX frames, and writes stock VO.AFS headers:\n"
                "• Looping (BGM / BGSFX): 2048-byte (0x0800) CRI ADX v4 header with loop table (accepts seconds like 12.5, M:SS like 2:19.0, or exact samples)\n"
                "• Non-Looping (SFX / Battle Voice / Story Voice): 40-byte (0x0028) CRI ADX v4 header"
            ),
            fg="gray40",
            justify="left",
        ).grid(row=5, column=1, columnspan=2, sticky="w", padx=6, pady=(2, 10))

        enc_btn_row = tk.Frame(enc_lf)
        enc_btn_row.grid(row=6, column=0, columnspan=3, pady=(4, 0))
        btn_enc = tk.Button(
            enc_btn_row, text="Encode to PS2 ADX", bg="lightgreen",
            font=("Segoe UI", 10, "bold"), padx=16, pady=4,
            command=self.run_encode_to_adx,
        )
        btn_enc.pack(side=tk.LEFT, padx=6)
        self.action_buttons.append(btn_enc)

        self._toggle_loop_entries()

    # ------------------------------------------------------------------
    # CONVERTER TAB HANDLERS
    # ------------------------------------------------------------------
    def _browse_dec_in(self):
        p = filedialog.askopenfilename(
            title="Select .ADX File to Decode",
            filetypes=[("CRI ADX Audio", "*.adx *.ADX"), ("All Files", "*.*")],
        )
        if p:
            self.var_dec_in.set(p)
            if not self.var_dec_out.get().strip():
                self.var_dec_out.set(os.path.splitext(p)[0] + ".wav")

    def _browse_dec_out(self):
        p = filedialog.asksaveasfilename(
            title="Save Decoded .WAV As",
            defaultextension=".wav",
            filetypes=[("WAV Audio", "*.wav"), ("All Files", "*.*")],
        )
        if p:
            self.var_dec_out.set(p)

    def _browse_enc_in(self):
        p = filedialog.askopenfilename(
            title="Select Audio File to Encode to ADX",
            filetypes=[("Audio Files", "*.wav *.mp3 *.flac *.ogg *.m4a *.aac"), ("All Files", "*.*")],
        )
        if p:
            self.var_enc_in.set(p)
            if not self.var_enc_out.get().strip():
                self.var_enc_out.set(os.path.splitext(p)[0] + ".adx")
            self._inspect_enc_wav_markers(force_fill=False)

    def _browse_enc_out(self):
        p = filedialog.asksaveasfilename(
            title="Save Encoded .ADX As",
            defaultextension=".adx",
            filetypes=[("CRI ADX Audio", "*.adx"), ("All Files", "*.*")],
        )
        if p:
            self.var_enc_out.set(p)

    def _inspect_enc_wav_markers(self, force_fill: bool = False):
        in_file = self.var_enc_in.get().strip()
        info = read_wav_loop_points(in_file) if in_file and os.path.exists(in_file) else None
        self._enc_wav_info = info

        if not info:
            self.lbl_enc_wav_markers.config(text="No embedded WAV loop markers found.", fg="gray45")
            if force_fill:
                messagebox.showinfo(
                    "No WAV Markers Found",
                    "No embedded 'cue' or 'smpl' loop markers were found in the selected input file.",
                )
            return

        l_s_sec = info["loop_start_sec"]
        l_e_sec = info["loop_end_sec"]
        l_s_smp = info["loop_start_sample"]
        l_e_smp = info["loop_end_sample"]
        sr = info["sample_rate"]
        src = info["source"]

        if info["has_custom_loop"]:
            self.lbl_enc_wav_markers.config(
                text=f"Detected {src}: {l_s_sec:.3f}s ({l_s_smp:,} smp) -> {l_e_sec:.3f}s ({l_e_smp:,} smp) @ {sr}Hz",
                fg="darkgreen",
            )
            if force_fill or self.var_enc_auto_wav_markers.get():
                if self.var_enc_loop_unit.get() == "Samples":
                    self.var_enc_loop_start.set(str(l_s_smp))
                    self.var_enc_loop_end.set(str(l_e_smp))
                else:
                    self.var_enc_loop_start.set(format_sec_clean(l_s_sec))
                    self.var_enc_loop_end.set(format_sec_clean(l_e_sec))
        else:
            self.lbl_enc_wav_markers.config(
                text=f"Detected {src}: 0.000s -> {l_e_sec:.3f}s ({l_e_smp:,} smp @ {sr}Hz)",
                fg="gray40",
            )
            if force_fill:
                if self.var_enc_loop_unit.get() == "Samples":
                    self.var_enc_loop_start.set("0")
                    self.var_enc_loop_end.set(str(l_e_smp))
                else:
                    self.var_enc_loop_start.set("0")
                    self.var_enc_loop_end.set("")

    def _on_loop_unit_change(self, event=None):
        new_unit = self.var_enc_loop_unit.get()
        old_unit = self._prev_enc_loop_unit
        if new_unit == old_unit:
            return
        sr = self._enc_wav_info["sample_rate"] if self._enc_wav_info else 48000
        for var in (self.var_enc_loop_start, self.var_enc_loop_end):
            raw = var.get().strip()
            if not raw:
                continue
            try:
                val = parse_loop_input(raw, old_unit)
                if val is None:
                    continue
                if new_unit == "Samples":
                    var.set(str(int(round(val * sr))))
                else:
                    var.set(format_sec_clean(val / float(sr)))
            except ValueError:
                pass
        self._prev_enc_loop_unit = new_unit

    def _on_encode_preset_change(self, event=None):
        preset = ENCODE_PRESETS.get(self.var_enc_preset.get())
        if preset:
            self.var_enc_loop.set(preset["loop"])
            self._toggle_loop_entries()

    def _toggle_loop_entries(self):
        st = tk.NORMAL if self.var_enc_loop.get() else tk.DISABLED
        self.ent_loop_start.config(state=st)
        self.ent_loop_end.config(state=st)
        self.cbo_loop_unit.config(state="readonly" if self.var_enc_loop.get() else tk.DISABLED)
        self.btn_read_wav_markers.config(state=st)

    def run_decode_adx_to_wav(self):
        if self.busy:
            return
        in_file = self.var_dec_in.get().strip()
        out_file = self.var_dec_out.get().strip()
        if not in_file or not os.path.exists(in_file):
            messagebox.showerror("Error", "Please select an existing .ADX input file.")
            return
        if not out_file:
            messagebox.showerror("Error", "Please specify an output .WAV path.")
            return
        if not os.path.exists(self.vgmstream_path):
            messagebox.showerror("Missing vgmstream", f"vgmstream-cli.exe not found at:\n{self.vgmstream_path}")
            return

        no_loop = self.var_dec_no_loop.get()
        self._set_busy(True, f"Decoding {os.path.basename(in_file)} to WAV...", "blue")

        def worker():
            try:
                cmd = [self.vgmstream_path]
                if no_loop:
                    cmd.append("-i")
                cmd.extend(["-o", os.path.normpath(out_file), os.path.normpath(in_file)])
                creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.run(cmd, check=True, capture_output=True, text=True, creationflags=creation_flags)
                self.after(0, lambda: self._set_busy(False, f"Decoded -> {os.path.basename(out_file)}", "green"))
                self.after(0, lambda: messagebox.showinfo("Decode Complete", f"Saved WAV to:\n{out_file}"))
            except subprocess.CalledProcessError as e:
                err = (e.stderr or e.stdout or str(e))[-1000:]
                self.after(0, lambda: self._set_busy(False, "Decode failed.", "red"))
                self.after(0, lambda m=err: messagebox.showerror("vgmstream Error", m))
            except Exception as e:
                self.after(0, lambda: self._set_busy(False, "Decode failed.", "red"))
                self.after(0, lambda m=str(e): messagebox.showerror("Decode Error", m))

        threading.Thread(target=worker, daemon=True).start()

    def run_encode_to_adx(self):
        if self.busy:
            return
        in_file = self.var_enc_in.get().strip()
        out_file = self.var_enc_out.get().strip()
        if not in_file or not os.path.exists(in_file):
            messagebox.showerror("Error", "Please select an existing input audio file.")
            return
        if not out_file:
            messagebox.showerror("Error", "Please specify an output .ADX path.")
            return
        if not os.path.exists(self.ffmpeg_path):
            messagebox.showerror("Missing FFmpeg", f"ffmpeg.exe not found at:\n{self.ffmpeg_path}")
            return

        preset = ENCODE_PRESETS[self.var_enc_preset.get()]
        channels = preset["channels"]
        loop = self.var_enc_loop.get()

        unit = self.var_enc_loop_unit.get()
        wav_info = read_wav_loop_points(in_file) if os.path.exists(in_file) else None
        source_sr = wav_info["sample_rate"] if wav_info else None

        loop_start_sec: Optional[float] = None
        loop_end_sec: Optional[float] = None
        loop_start_sample: Optional[int] = None
        loop_end_sample: Optional[int] = None

        if loop:
            try:
                s_val = parse_loop_input(self.var_enc_loop_start.get(), unit)
                e_val = parse_loop_input(self.var_enc_loop_end.get(), unit)
                if e_val is not None and e_val <= (s_val or 0.0):
                    raise ValueError("Loop End must be greater than Loop Start.")
                if unit == "Samples":
                    loop_start_sample = int(s_val) if s_val is not None else None
                    loop_end_sample = int(e_val) if e_val is not None else None
                else:
                    loop_start_sec = s_val
                    loop_end_sec = e_val
            except ValueError as err:
                messagebox.showerror(
                    "Invalid Loop Points",
                    f"{err}\n\nUse seconds (e.g. 12.5 or 2:19.0) in Seconds mode, or whole integers in Samples mode.",
                )
                return

        self._set_busy(True, f"Encoding {os.path.basename(in_file)} to PS2 ADX...", "blue")

        def worker():
            raw_tmp = os.path.normpath(out_file) + ".ffraw.adx"
            try:
                cmd = [
                    self.ffmpeg_path, "-y", "-i", os.path.normpath(in_file),
                    "-vn", "-c:a", "adpcm_adx", "-ac", str(channels), "-ar", "48000", raw_tmp,
                ]
                creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.run(cmd, check=True, capture_output=True, text=True, creationflags=creation_flags)

                info = normalize_adx_for_vo(
                    raw_tmp,
                    os.path.normpath(out_file),
                    loop=loop,
                    loop_start_sec=loop_start_sec,
                    loop_end_sec=loop_end_sec,
                    loop_start_sample=loop_start_sample,
                    loop_end_sample=loop_end_sample,
                    source_sample_rate=source_sr,
                )
                loop_detail = ""
                if info["loop"] and info["sample_rate"] > 0:
                    ls = info["loop_start"]
                    le = info["loop_end"]
                    sr_out = float(info["sample_rate"])
                    loop_detail = (
                        f"\nLoop: {ls / sr_out:.3f}s -> {le / sr_out:.3f}s "
                        f"(samples {ls:,} -> {le:,})"
                    )
                self.after(0, lambda: self._set_busy(False, f"Encoded -> {os.path.basename(out_file)} ({info['summary']})", "green"))
                self.after(
                    0,
                    lambda: messagebox.showinfo(
                        "Encode Complete",
                        f"Saved PS2-compliant ADX to:\n{out_file}\n\n{info['summary']}{loop_detail}",
                    ),
                )
            except subprocess.CalledProcessError as e:
                err = (e.stderr or e.stdout or str(e))[-1000:]
                self.after(0, lambda: self._set_busy(False, "Encode failed.", "red"))
                self.after(0, lambda m=err: messagebox.showerror("FFmpeg Error", m))
            except Exception as e:
                self.after(0, lambda: self._set_busy(False, "Encode failed.", "red"))
                self.after(0, lambda m=str(e): messagebox.showerror("Encode Error", m))
            finally:
                if os.path.exists(raw_tmp):
                    try:
                        os.remove(raw_tmp)
                    except OSError:
                        pass

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # LOADING & AUTO-DETECTION
    # ------------------------------------------------------------------
    def _set_busy(self, is_busy: bool, msg: str = None, color: str = "blue"):
        self.busy = is_busy
        state = tk.DISABLED if is_busy else tk.NORMAL
        for b in self.action_buttons:
            b.config(state=state)
        if msg is not None:
            self.lbl_status.config(text=msg, fg=color)
        if not is_busy:
            self.progress["value"] = 0

    def _auto_detect_extracted_iso(self):
        try:
            for name in sorted(os.listdir(self.base_dir)):
                full = os.path.join(self.base_dir, name)
                if name.startswith("@") and os.path.isdir(full):
                    slps = os.path.join(full, "SLPS_255.99")
                    vo = os.path.join(full, "DATA", "VO.AFS")
                    if os.path.exists(slps) and os.path.exists(vo):
                        self.load_slps(slps, silent=True)
                        self.load_vo_afs(vo)
                        return
        except Exception:
            pass

    def browse_extracted_folder(self):
        if self.busy:
            return
        folder = filedialog.askdirectory(
            title="Select Extracted ISO Folder (containing SLPS_255.99 and DATA/VO.AFS)",
            initialdir=self.base_dir,
        )
        if not folder:
            return
        slps = os.path.join(folder, "SLPS_255.99")
        vo = os.path.join(folder, "DATA", "VO.AFS")
        if not os.path.exists(slps) and not os.path.exists(vo):
            messagebox.showerror("Not Found", "Neither SLPS_255.99 nor DATA/VO.AFS was found in that folder.")
            return
        if os.path.exists(slps):
            self.load_slps(slps)
        if os.path.exists(vo):
            self.load_vo_afs(vo)

    def browse_slps(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(
            title="Select SLPS_255.99",
            initialdir=self.base_dir,
            filetypes=[("PS2 Executable", "SLPS_255.99 *.99 *.elf"), ("All Files", "*.*")],
        )
        if path:
            self.load_slps(path)

    def browse_vo_afs(self):
        if self.busy:
            return
        if self.archive.dirty:
            if not messagebox.askyesno("Unsaved Changes", "Discard unsaved changes to the current VO.AFS?"):
                return
        path = filedialog.askopenfilename(
            title="Select DATA/VO.AFS",
            initialdir=self.base_dir,
            filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")],
        )
        if path:
            self.load_vo_afs(path)

    def load_slps(self, path: str, silent: bool = False):
        try:
            layout, warnings = read_slps_audio_layout(path)
            battles, hardcoded, event_voices = read_battle_ui_audio(path)

            self.slps_path = path
            self.var_slps.set(path)
            self.layout = dict(layout)
            self.disk_layout = dict(layout)
            self.layout_dirty = False

            self.battle_rows = battles
            self.hardcoded_vals = hardcoded
            self.battle_event_voices = event_voices

            bak_path = path + ".bak"
            if os.path.exists(bak_path):
                try:
                    _, _, self.stock_event_voices = read_battle_ui_audio(bak_path)
                except Exception:
                    self.stock_event_voices = [
                        {"shana": list(r["shana"]), "enemy": list(r["enemy"])} for r in event_voices
                    ]
            else:
                self.stock_event_voices = [
                    {"shana": list(r["shana"]), "enemy": list(r["enemy"])} for r in event_voices
                ]

            for k, val in hardcoded.items():
                self.hardcoded_vars[k].set(str(val))
            self.battle_dirty = False
            self.lbl_battle_dirty.config(text="")
            self._update_layout_display()
            self._refresh_battle_tree(select_idx=self.selected_battle_idx)
            self._refresh_all_hardcoded_hints()
            if self.archive.path:
                self.refresh_tree()

            if warnings:
                self.lbl_slps_state.config(text="SLPS: Bounds out of sync!", fg="darkorange")
                if not silent:
                    messagebox.showwarning(
                        "SLPS Bounds Mismatch",
                        "SLPS_255.99 loaded, but some channel/slti/addiu bounds are out of sync:\n\n"
                        + "\n".join(f"• {w}" for w in warnings[:12])
                        + "\n\nClick 'Sync SLPS Bounds Only' (or Save) to align all 19 checks cleanly.",
                    )
            else:
                tag = "Stock" if layout == VO_STOCK_LAYOUT else "Custom Layout"
                self.lbl_slps_state.config(text=f"SLPS: Loaded ({tag})", fg="darkgreen")
            self.lbl_status.config(text=f"Loaded SLPS: {os.path.basename(path)}", fg="green")
        except Exception as e:
            self.lbl_slps_state.config(text="SLPS: Error", fg="red")
            if not silent:
                messagebox.showerror("SLPS Load Error", str(e))

    def load_vo_afs(self, path: str):
        self._set_busy(True, f"Scanning {os.path.basename(path)}...", "blue")

        def worker():
            try:
                def prog(done, total):
                    pct = (done / total) * 100.0 if total else 0
                    self.after(0, lambda p=pct: self.progress.configure(value=p))

                new_arch = VOAFSArchive()
                new_arch.load(path, progress_cb=prog)
                self.after(0, lambda: self._on_vo_loaded(path, new_arch))
            except Exception as e:
                self.after(0, lambda err=e: self._on_vo_load_error(err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_vo_loaded(self, path: str, arch: VOAFSArchive):
        self.archive = arch
        self.vo_path = path
        self.var_vo.set(path)
        if len(arch.entries) != self.layout["voice_end"]:
            self.layout["voice_end"] = len(arch.entries)
            if self.slps_path:
                self.layout_dirty = True
        self._set_busy(False, f"Loaded {len(arch.entries)} tracks from {os.path.basename(path)}.", "green")
        self._update_layout_display()
        self.refresh_tree()
        self._refresh_all_battle_field_hints()
        self._refresh_all_hardcoded_hints()

    def _on_vo_load_error(self, err: Exception):
        self._set_busy(False, "Failed to load VO.AFS.", "red")
        messagebox.showerror("VO.AFS Load Error", str(err))

    # ------------------------------------------------------------------
    # SECTION LAYOUT DISPLAY & AUTOMATIC IN-MEMORY ID SHIFTING
    # ------------------------------------------------------------------
    def _update_layout_display(self):
        s = self.layout["sfx_start"]
        b = self.layout["bgsfx_start"]
        v = self.layout["voice_start"]
        e = self.layout["voice_end"]
        d_bgm = s - VO_STOCK_LAYOUT["sfx_start"]
        d_sfx = (b - s) - (VO_STOCK_LAYOUT["bgsfx_start"] - VO_STOCK_LAYOUT["sfx_start"])
        d_bg = (v - b) - (VO_STOCK_LAYOUT["voice_start"] - VO_STOCK_LAYOUT["bgsfx_start"])
        d_vo = (e - v) - (VO_STOCK_LAYOUT["voice_end"] - VO_STOCK_LAYOUT["voice_start"])

        def fmt_d(d: int) -> str:
            return f" ({d:+d})" if d != 0 else ""

        self.lbl_layout_badges.config(
            text=(
                f"BGM: 0..{s - 1} [{s}{fmt_d(d_bgm)}]   |   "
                f"SFX: {s}..{b - 1} [{b - s}{fmt_d(d_sfx)}]   |   "
                f"BGSFX: {b}..{v - 1} [{v - b}{fmt_d(d_bg)}]   |   "
                f"Voice: {v}..{e - 1} [{e - v}{fmt_d(d_vo)}]"
            )
        )

    def _shift_battle_ui_ids_for_splice(self, pos: int, delta: int):
        if delta == 0:
            return
        any_changed = False

        for row in self.battle_rows:
            for key, *_ in BATTLE_AUDIO_FIELDS:
                if row[key] >= pos:
                    row[key] = max(0, row[key] + delta)
                    any_changed = True

        for sides in self.battle_event_voices:
            for side_key in ("shana", "enemy"):
                updated = []
                for arg_va, val in sides[side_key]:
                    if val >= pos:
                        val = max(0, val + delta)
                        any_changed = True
                    updated.append((arg_va, val))
                sides[side_key] = updated

        for key, *_ in HARDCODED_AUDIO_ADDIUS:
            if self.hardcoded_vals[key] >= pos:
                self.hardcoded_vals[key] = max(0, self.hardcoded_vals[key] + delta)
                self.hardcoded_vars[key].set(str(self.hardcoded_vals[key]))
                any_changed = True

        if any_changed:
            self.battle_dirty = True
            self.lbl_battle_dirty.config(
                text="Battle/UI IDs auto-shifted for section change (will save with VO.AFS & SLPS)"
            )
            self._refresh_battle_tree(select_idx=self.selected_battle_idx)
            self._refresh_all_hardcoded_hints()

    def _swap_battle_ui_ids(self, fid_a: int, fid_b: int):
        any_changed = False

        def swp(v: int) -> int:
            nonlocal any_changed
            if v == fid_a:
                any_changed = True
                return fid_b
            if v == fid_b:
                any_changed = True
                return fid_a
            return v

        for row in self.battle_rows:
            for key, *_ in BATTLE_AUDIO_FIELDS:
                row[key] = swp(row[key])
        for sides in self.battle_event_voices:
            for side_key in ("shana", "enemy"):
                sides[side_key] = [(va, swp(v)) for va, v in sides[side_key]]
        for key, *_ in HARDCODED_AUDIO_ADDIUS:
            self.hardcoded_vals[key] = swp(self.hardcoded_vals[key])
            self.hardcoded_vars[key].set(str(self.hardcoded_vals[key]))

        if any_changed:
            self.battle_dirty = True
            self.lbl_battle_dirty.config(text="Battle/UI IDs updated for track swap (will save with VO.AFS & SLPS)")
            self._refresh_battle_tree(select_idx=self.selected_battle_idx)
            self._refresh_all_hardcoded_hints()

    def _adjust_layout_for_section_delta(self, section: str, delta: int):
        if section == "BGM":
            self.layout["sfx_start"] += delta
            self.layout["bgsfx_start"] += delta
            self.layout["voice_start"] += delta
            self.layout["voice_end"] += delta
        elif section == "SFX":
            self.layout["bgsfx_start"] += delta
            self.layout["voice_start"] += delta
            self.layout["voice_end"] += delta
        elif section == "BGSFX":
            self.layout["voice_start"] += delta
            self.layout["voice_end"] += delta
        else:  # VOICE
            self.layout["voice_end"] += delta
        self.layout_dirty = True
        self._update_layout_display()

    def _get_shifted_stock_battle_row(self, idx: int) -> Dict[str, int]:
        d_voice = self.layout["voice_start"] - VO_STOCK_LAYOUT["voice_start"]
        base = STOCK_BATTLE_VALUES[idx]
        out: Dict[str, int] = {}
        for key, _, _, _, ch_key, _ in BATTLE_AUDIO_FIELDS:
            out[key] = base[key] + (d_voice if ch_key == "VOICE" else 0)
        return out

    def _get_shifted_stock_event_row(self, idx: int) -> Dict[str, List[Tuple[int, int]]]:
        d_voice = self.layout["voice_start"] - VO_STOCK_LAYOUT["voice_start"]
        return {
            "shana": [(va, v + d_voice) for va, v in self.stock_event_voices[idx]["shana"]],
            "enemy": [(va, v + d_voice) for va, v in self.stock_event_voices[idx]["enemy"]],
        }

    def _get_shifted_stock_hardcoded(self, key: str) -> int:
        d_sfx = self.layout["sfx_start"] - VO_STOCK_LAYOUT["sfx_start"]
        for k, _, _, sv, ch_key in HARDCODED_AUDIO_ADDIUS:
            if k == key:
                return sv + (d_sfx if ch_key == "SFX" else 0)
        return 0

    # ------------------------------------------------------------------
    # VO.AFS TREEVIEW & SELECTION
    # ------------------------------------------------------------------
    def _clear_search(self):
        self.var_search.set("")
        self.refresh_tree()

    def _update_vo_summary(self):
        if not self.archive.path:
            self.lbl_vo_summary.config(text="VO.AFS: Not loaded")
            return
        total = len(self.archive.entries)
        delta = total - VO_STOCK_LAYOUT["voice_end"]
        d_str = f" ({delta:+d} vs stock)" if delta != 0 else " (stock count)"
        dirty_mark = " *" if (self.archive.dirty or self.layout_dirty) else ""
        dir_str = "Dir: Yes" if self.archive.has_dir else "Dir: No"
        self.lbl_vo_summary.config(text=f"Tracks: {total}{d_str} | {dir_str}{dirty_mark}")

    def _matches_filter(self, fid: int, entry: AudioEntry) -> bool:
        flt = self.var_filter.get()
        lbl = get_section_label(fid, self.layout)
        if flt == "BGM" and lbl != "BGM":
            return False
        elif flt == "SFX" and lbl != "SFX":
            return False
        elif flt == "BGSFX" and lbl != "BGSFX":
            return False
        elif flt == "Battle Voices" and lbl != "Battle Voice":
            return False
        elif flt == "Story Voices" and lbl != "Story Voice":
            return False
        elif flt == "Modified / Added Only" and entry.status == "Saved":
            return False

        q = self.var_search.get().strip().lower()
        if q:
            if q not in str(fid) and q not in str(fid + 1) and q not in entry.name.lower():
                return False
        return True

    def refresh_tree(self, select_fid: Optional[int] = None):
        self.tree.delete(*self.tree.get_children())
        for fid, entry in enumerate(self.archive.entries):
            if not self._matches_filter(fid, entry):
                continue
            tags = []
            if entry.status in ("Added", "Inserted"):
                tags.append("added")
            elif entry.status == "Replaced":
                tags.append("modified")
            if entry.size > 0 and not entry.adx_valid:
                tags.append("invalid")

            self.tree.insert(
                "",
                tk.END,
                iid=str(fid),
                values=(
                    fid,
                    fid + 1,
                    get_section_label(fid, self.layout),
                    entry.name,
                    format_size(entry.size),
                    entry.adx_summary,
                    get_short_script_hint(fid, self.layout),
                    entry.status,
                ),
                tags=tuple(tags),
            )

        if select_fid is not None and self.tree.exists(str(select_fid)):
            self.tree.selection_set(str(select_fid))
            self.tree.focus(str(select_fid))
            self.tree.see(str(select_fid))
        self._update_vo_summary()
        self._on_tree_select()

    def _get_selected_fids(self) -> List[int]:
        return sorted(int(iid) for iid in self.tree.selection())

    def _on_tree_select(self, event=None):
        fids = self._get_selected_fids()
        if not fids:
            self.lbl_selection_info.config(
                text="Select a track to see its exact VO.AFS index and script opcode arguments."
            )
            return
        if len(fids) > 1:
            self.lbl_selection_info.config(
                text=f"{len(fids)} tracks selected (IDs {fids[0]} .. {fids[-1]})."
            )
            return

        fid = fids[0]
        entry = self.archive.entries[fid]
        sec = get_section_key(fid, self.layout)
        if sec == "BGM":
            usage = f"Play BGM (-153): Arg1 = {fid}"
            if fid >= VO_STOCK_LAYOUT["sfx_start"]:
                usage += "  [Custom BGM — skips 21-track Gallery unlock mask safely]"
        elif sec == "SFX":
            usage = f"Play SFX (-154): Arg1 = {fid - self.layout['sfx_start']}, Arg2 = 0   (Raw VO.AFS ID = {fid})"
        elif sec == "BGSFX":
            usage = f"Play BGSFX (-157): Arg1 = {fid - self.layout['bgsfx_start']}   (Raw VO.AFS ID = {fid})"
        else:
            ch01_base = self.layout["voice_start"] + BATTLE_VOICE_BLOCK_LEN
            if fid < ch01_base:
                usage = f"Battle Voice (Ch 1)  |  Play Voice Abs (-156): Arg1 = {fid}"
            else:
                usage = (
                    f"Story Voice  |  Play Voice Abs (-156): Arg1 = {fid}  |  "
                    f"Play Voice Rel (-155): Arg1 = {fid} - ChapterBase (Ch01 base {ch01_base} -> Arg1 = {fid - ch01_base})"
                )
        loop_note = ""
        if entry.loop and entry.sample_rate > 0:
            loop_note = (
                f"  |  Loop: {entry.loop_start / float(entry.sample_rate):.3f}s -> "
                f"{entry.loop_end / float(entry.sample_rate):.3f}s "
                f"(samples {entry.loop_start:,} -> {entry.loop_end:,})"
            )
        self.lbl_selection_info.config(
            text=f"ID {fid} (DkZ #{fid + 1}) — {entry.name} ({format_size(entry.size)}) — {entry.adx_summary}{loop_note}\n{usage}"
        )

    # ------------------------------------------------------------------
    # BATTLE & UI AUDIO TAB LOGIC
    # ------------------------------------------------------------------
    def _describe_vo_id(self, fid_text: str, is_pool: bool = False) -> Tuple[str, str]:
        try:
            fid = int(fid_text.strip(), 0)
        except ValueError:
            return ("Invalid ID", "firebrick")
        if fid < 0 or fid > VO_MAX_SLTI_LIMIT:
            return ("Out of range", "firebrick")
        if not self.archive.entries:
            return (f"DkZ #{fid + 1}" + (f"..#{fid + 3}" if is_pool else ""), "gray45")
        top_id = fid + 2 if is_pool else fid
        if top_id >= len(self.archive.entries):
            return (f"Missing in VO.AFS (>={len(self.archive.entries)})", "firebrick")
        ent = self.archive.entries[fid]
        suffix = " (+2)" if is_pool else ""
        return (f"{ent.name}{suffix}", "gray35")

    def _update_battle_field_hint(self, key: str):
        is_pool = any(k == key and p for k, _, _, _, _, p in BATTLE_AUDIO_FIELDS)
        txt, fg = self._describe_vo_id(self.battle_field_vars[key].get(), is_pool=is_pool)
        self.battle_field_hints[key].config(text=txt, fg=fg)

    def _format_event_list(self, pairs: List[Tuple[int, int]]) -> str:
        return ", ".join(str(v) for _, v in pairs) if pairs else "-"

    def _update_event_field_hint(self, side_key: str):
        pairs = self.battle_event_voices[self.selected_battle_idx][side_key]
        if not pairs:
            self.event_field_hints[side_key].config(text="None in script", fg="gray45")
            return
        parts = [p.strip() for p in self.event_field_vars[side_key].get().split(",") if p.strip()]
        if len(parts) != len(pairs):
            self.event_field_hints[side_key].config(text=f"Need {len(pairs)} ID(s)", fg="firebrick")
            return
        txt, fg = self._describe_vo_id(parts[0], is_pool=False)
        if len(parts) > 1:
            txt += f" (+{len(parts) - 1} more)"
        self.event_field_hints[side_key].config(text=txt, fg=fg)

    def _parse_event_voice_input(self, idx: int, side_key: str) -> List[Tuple[int, int]]:
        orig = self.battle_event_voices[idx][side_key]
        if not orig:
            return []
        parts = [p.strip() for p in self.event_field_vars[side_key].get().split(",") if p.strip()]
        if len(parts) != len(orig):
            raise ValueError(
                f"Battle {idx} {side_key.title()} Event (-156) expects {len(orig)} comma-separated ID(s)."
            )
        vo_min, vo_max = get_channel_bounds(self.layout, "VOICE")
        updated: List[Tuple[int, int]] = []
        for (arg_va, _), tok in zip(orig, parts):
            try:
                val = int(tok, 0)
            except ValueError:
                raise ValueError(
                    f"Battle {idx} {side_key.title()} Event (-156): '{tok}' is not a valid integer."
                )
            if not (vo_min <= val < vo_max):
                raise ValueError(
                    f"Battle {idx} {side_key.title()} Event Voice ({val}) must be inside VOICE range [{vo_min} .. {vo_max - 1}]."
                )
            updated.append((arg_va, val))
        return updated

    def _refresh_all_battle_field_hints(self):
        for key, *_ in BATTLE_AUDIO_FIELDS:
            self._update_battle_field_hint(key)
        for side_key in ("shana", "enemy"):
            self._update_event_field_hint(side_key)

    def _on_hardcoded_edit(self, key: str):
        self._update_hardcoded_hint(key)
        self.battle_dirty = True
        self.lbl_battle_dirty.config(text="Unsaved Battle/UI changes (click Patch Battle & UI Audio to SLPS)")

    def _update_hardcoded_hint(self, key: str):
        txt, fg = self._describe_vo_id(self.hardcoded_vars[key].get(), is_pool=False)
        self.hardcoded_hints[key].config(text=txt, fg=fg)

    def _refresh_all_hardcoded_hints(self):
        for key, *_ in HARDCODED_AUDIO_ADDIUS:
            self._update_hardcoded_hint(key)

    def _refresh_battle_tree(self, select_idx: int = 0):
        self.battle_tree.delete(*self.battle_tree.get_children())
        for b, row in enumerate(self.battle_rows):
            vals = (
                [f"Battle {b}"]
                + [row[k] for k, *_ in BATTLE_AUDIO_FIELDS]
                + [
                    self._format_event_list(self.battle_event_voices[b]["shana"]),
                    self._format_event_list(self.battle_event_voices[b]["enemy"]),
                ]
            )
            shifted_stock = self._get_shifted_stock_battle_row(b)
            shifted_evt = self._get_shifted_stock_event_row(b)
            is_mod = any(row[k] != shifted_stock[k] for k, *_ in BATTLE_AUDIO_FIELDS) or (
                self.battle_event_voices[b] != shifted_evt
            )
            tags = ("modified",) if is_mod else ()
            self.battle_tree.insert("", tk.END, iid=str(b), values=vals, tags=tags)
        if 0 <= select_idx < BATTLE_COUNT:
            self.battle_tree.selection_set(str(select_idx))
            self.battle_tree.focus(str(select_idx))
            self._load_battle_into_editor(select_idx)

    def _on_battle_select(self, event=None):
        sel = self.battle_tree.selection()
        if not sel:
            return
        self._load_battle_into_editor(int(sel[0]))

    def _load_battle_into_editor(self, idx: int):
        self.selected_battle_idx = idx
        base_va = BATTLE_TABLE_VA + idx * BATTLE_STRIDE
        evt_va = BATTLE_EVENT_TABLE_VA + idx * BATTLE_EVENT_BATTLE_STRIDE
        self.lbl_battle_edit_hdr.config(text=f"Battle {idx} (Table @ 0x{base_va:08X} | Events @ 0x{evt_va:08X})")
        row = self.battle_rows[idx]
        for key, *_ in BATTLE_AUDIO_FIELDS:
            self.battle_field_vars[key].set(str(row[key]))
        for side_key in ("shana", "enemy"):
            pairs = self.battle_event_voices[idx][side_key]
            self.event_field_vars[side_key].set(self._format_event_list(pairs))
            self.event_field_entries[side_key].config(state=tk.NORMAL if pairs else "readonly")
        self._refresh_all_battle_field_hints()

    def apply_selected_battle_row(self):
        idx = self.selected_battle_idx
        parsed = {}
        for key, label, _, _, ch_key, is_pool in BATTLE_AUDIO_FIELDS:
            txt = self.battle_field_vars[key].get().strip()
            try:
                val = int(txt, 0)
            except ValueError:
                messagebox.showerror("Invalid ID", f"Battle {idx} {label}: '{txt}' is not a valid integer.")
                return
            ch_min, ch_max = get_channel_bounds(self.layout, ch_key)
            top_allowed = ch_max - (3 if is_pool else 1)
            if not (ch_min <= val <= top_allowed):
                messagebox.showerror(
                    "Out of Range",
                    f"Battle {idx} {label} ({val}) must be inside {ch_key} range [{ch_min} .. {top_allowed}].",
                )
                return
            parsed[key] = val

        parsed_evt: Dict[str, List[Tuple[int, int]]] = {}
        try:
            for side_key in ("shana", "enemy"):
                parsed_evt[side_key] = self._parse_event_voice_input(idx, side_key)
        except ValueError as e:
            messagebox.showerror("Invalid Event Voice ID", str(e))
            return

        self.battle_rows[idx] = parsed
        self.battle_event_voices[idx] = parsed_evt
        self.battle_dirty = True
        self.lbl_battle_dirty.config(text="Unsaved Battle/UI changes (click Patch Battle & UI Audio to SLPS)")
        self._refresh_battle_tree(select_idx=idx)
        self.lbl_status.config(text=f"Updated Battle {idx} in memory. Click 'Patch Battle & UI Audio to SLPS' to save.", fg="blue")

    def restore_selected_battle_row(self):
        idx = self.selected_battle_idx
        self.battle_rows[idx] = self._get_shifted_stock_battle_row(idx)
        self.battle_event_voices[idx] = self._get_shifted_stock_event_row(idx)
        self.battle_dirty = True
        self.lbl_battle_dirty.config(text="Unsaved Battle/UI changes (click Patch Battle & UI Audio to SLPS)")
        self._refresh_battle_tree(select_idx=idx)

    def restore_all_battle_stock(self):
        self.battle_rows = [self._get_shifted_stock_battle_row(b) for b in range(BATTLE_COUNT)]
        self.battle_event_voices = [self._get_shifted_stock_event_row(b) for b in range(BATTLE_COUNT)]
        for k, *_ in HARDCODED_AUDIO_ADDIUS:
            sv = self._get_shifted_stock_hardcoded(k)
            self.hardcoded_vals[k] = sv
            self.hardcoded_vars[k].set(str(sv))
        self.battle_dirty = True
        self.lbl_battle_dirty.config(text="Restored stock values in memory (click Patch Battle & UI Audio to SLPS)")
        self._refresh_battle_tree(select_idx=self.selected_battle_idx)
        self._refresh_all_hardcoded_hints()

    def _collect_battle_editor_fields(self):
        idx = self.selected_battle_idx
        parsed_row = {}
        for key, label, *_ in BATTLE_AUDIO_FIELDS:
            txt = self.battle_field_vars[key].get().strip()
            try:
                parsed_row[key] = int(txt, 0)
            except ValueError:
                raise ValueError(f"Battle {idx} {label}: '{txt}' is not a valid integer.")

        parsed_evt: Dict[str, List[Tuple[int, int]]] = {}
        for side_key in ("shana", "enemy"):
            parsed_evt[side_key] = self._parse_event_voice_input(idx, side_key)

        parsed_hc: Dict[str, int] = {}
        for key, label, *_ in HARDCODED_AUDIO_ADDIUS:
            txt = self.hardcoded_vars[key].get().strip()
            try:
                parsed_hc[key] = int(txt, 0)
            except ValueError:
                raise ValueError(f"{label}: '{txt}' is not a valid integer.")

        self.battle_rows[idx] = parsed_row
        self.battle_event_voices[idx] = parsed_evt
        self.hardcoded_vals = parsed_hc

    def save_battle_ui_to_slps(self):
        if self.busy:
            return
        if not self.slps_path or not os.path.exists(self.slps_path):
            messagebox.showerror("No SLPS", "Load SLPS_255.99 first.")
            return
        if self.archive.dirty or self.layout_dirty:
            messagebox.showwarning(
                "Unsaved VO.AFS Layout Changes",
                "You have unsaved VO.AFS section changes.\n\n"
                "Use 'Save VO.AFS & Sync SLPS' on the first tab so VO.AFS, SLPS bounds, "
                "and Battle/UI tables are all saved together in sync.",
            )
            return

        try:
            self._collect_battle_editor_fields()
            changed = patch_battle_ui_audio(
                self.slps_path,
                self.layout,
                self.battle_rows,
                self.hardcoded_vals,
                event_voices=self.battle_event_voices,
                make_backup=True,
            )
            self.load_slps(self.slps_path, silent=True)
            if changed:
                messagebox.showinfo("SLPS Patched", "Battle, Menu & UI audio settings were patched into SLPS_255.99.")
            else:
                messagebox.showinfo("No Changes Needed", "SLPS_255.99 already matches these Battle & UI audio IDs.")
        except Exception as e:
            messagebox.showerror("SLPS Patch Error", str(e))

    # ------------------------------------------------------------------
    # AUDIO ENTRY OPERATIONS (ADD / INSERT / REPLACE / REMOVE / EXTRACT)
    # ------------------------------------------------------------------
    def _make_entry_from_file(
        self,
        path: str,
        status: str,
        keep_name: Optional[str] = None,
        keep_meta: Optional[bytes] = None,
    ) -> AudioEntry:
        sz = os.path.getsize(path)
        with open(path, "rb") as f:
            hdr = f.read(64)
        adx = parse_adx_header(hdr)
        name = keep_name if keep_name else os.path.basename(path)[:31]
        return AudioEntry(
            name=name,
            size=sz,
            source_kind="file",
            file_path=path,
            dir_meta=keep_meta if keep_meta and len(keep_meta) == 16 else b"\x00" * 16,
            adx_summary=adx["summary"],
            adx_valid=adx["valid"],
            sample_rate=adx["sample_rate"],
            channels=adx["channels"],
            total_samples=adx["total_samples"],
            loop=adx["loop"],
            loop_start=adx["loop_start"],
            loop_end=adx["loop_end"],
            status=status,
        )

    def _convert_entry_for_section(
        self,
        entry: AudioEntry,
        sec_key: str,
        wav_loop: Optional[dict] = None,
    ) -> AudioEntry:
        """
        Converts a mismatched audio/ADX file via FFmpeg + normalize_adx_for_vo()
        into a temporary PS2-compliant ADX matching the target VO.AFS section.
        Preserves embedded WAV loop points (FL Studio cue / smpl) when provided.
        """
        expected_ch = 2 if sec_key == "BGM" else 1
        should_loop = sec_key in ("BGM", "BGSFX")
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        fd_raw, raw_tmp = tempfile.mkstemp(prefix="shana_ffraw_", suffix=".adx")
        os.close(fd_raw)
        fd_out, out_tmp = tempfile.mkstemp(prefix="shana_conv_", suffix=".adx")
        os.close(fd_out)

        l_start_smp = None
        l_end_smp = None
        src_sr = None
        if should_loop and wav_loop:
            l_start_smp = wav_loop["loop_start_sample"]
            l_end_smp = wav_loop["loop_end_sample"]
            src_sr = wav_loop["sample_rate"]

        try:
            cmd = [
                self.ffmpeg_path, "-y", "-i", os.path.normpath(entry.file_path),
                "-vn", "-c:a", "adpcm_adx", "-ac", str(expected_ch), "-ar", "48000", raw_tmp,
            ]
            subprocess.run(cmd, check=True, capture_output=True, text=True, creationflags=creation_flags)
            normalize_adx_for_vo(
                raw_tmp,
                out_tmp,
                loop=should_loop,
                loop_start_sample=l_start_smp,
                loop_end_sample=l_end_smp,
                source_sample_rate=src_sr,
            )
        except Exception:
            if os.path.exists(out_tmp):
                try:
                    os.remove(out_tmp)
                except OSError:
                    pass
            raise
        finally:
            if os.path.exists(raw_tmp):
                try:
                    os.remove(raw_tmp)
                except OSError:
                    pass

        self._temp_import_files.append(out_tmp)
        adx_name = f"{os.path.splitext(entry.name)[0][:27]}.adx"
        converted = self._make_entry_from_file(
            out_tmp,
            status=entry.status,
            keep_name=adx_name,
            keep_meta=entry.dir_meta,
        )
        converted.orig_index = entry.orig_index
        return converted

    def _validate_and_prepare_imports(
        self, entries: List[AudioEntry], sec_key: str
    ) -> Optional[List[AudioEntry]]:
        """
        Checks every imported file against the target section's PS2 requirements:
        - BGM:               Stereo (2ch), 48000 Hz, valid ADX (total_samples > 0)
        - SFX / BGSFX/VOICE: Mono (1ch),   48000 Hz, valid ADX (total_samples > 0)
        Detects embedded WAV loop markers (FL Studio cue / smpl) for BGM/BGSFX auto-conversion.
        Offers Yes (auto-convert), No (import as-is), or Cancel (abort).
        """
        expected_ch = 2 if sec_key == "BGM" else 1
        ch_label = "Stereo (2ch)" if expected_ch == 2 else "Mono (1ch)"
        is_looping_sec = sec_key in ("BGM", "BGSFX")
        use_markers = self.var_use_wav_markers.get()

        mismatched_indices: List[int] = []
        issue_lines: List[str] = []
        wav_loops: Dict[int, dict] = {}

        for idx, ent in enumerate(entries):
            reasons = []
            if not ent.adx_valid:
                reasons.append("not a valid CRI ADX")
            else:
                if ent.channels != expected_ch:
                    got_ch = "Mono" if ent.channels == 1 else ("Stereo" if ent.channels == 2 else f"{ent.channels}ch")
                    reasons.append(f"{got_ch} (expected {ch_label})")
                if ent.sample_rate != 48000:
                    reasons.append(f"{ent.sample_rate}Hz (expected 48000Hz)")
                if ent.total_samples == 0:
                    reasons.append("missing sample count (0)")
            if reasons:
                mismatched_indices.append(idx)
                loop_note = ""
                if is_looping_sec and ent.file_path:
                    wl = read_wav_loop_points(ent.file_path) if use_markers else None
                    if wl and wl["has_custom_loop"]:
                        wav_loops[idx] = wl
                        loop_note = (
                            f" -> Loop {wl['loop_start_sec']:.3f}s to {wl['loop_end_sec']:.3f}s "
                            f"({wl['source']})"
                        )
                    else:
                        loop_note = " -> Loop full track (0.000s to end)"
                issue_lines.append(f"• {ent.name}: {', '.join(reasons)}{loop_note}")

        if not mismatched_indices:
            return entries

        msg = (
            f"The following file(s) do not match the required PS2 format for the {sec_key} section "
            f"({ch_label}, 48000 Hz CRI ADX):\n\n"
            + "\n".join(issue_lines[:10])
            + (f"\n• ... and {len(issue_lines) - 10} more." if len(issue_lines) > 10 else "")
            + "\n\nWould you like to automatically convert them to the correct format?\n\n"
            "• Yes: Auto-convert with FFmpeg and import\n"
            "• No: Import original file(s) as-is (may crash on PS2)\n"
            "• Cancel: Do not import"
        )
        choice = messagebox.askyesnocancel("Audio Format Mismatch", msg)
        if choice is None:
            return None  # Cancel
        if choice is False:
            return entries  # No -> import as-is

        # Yes -> auto-convert mismatched entries
        if not os.path.exists(self.ffmpeg_path):
            messagebox.showerror(
                "Missing FFmpeg",
                f"Cannot auto-convert because ffmpeg.exe was not found at:\n{self.ffmpeg_path}\n\n"
                "Install it via the Modding Hub or convert the file manually first.",
            )
            return None

        result = list(entries)
        try:
            self.lbl_status.config(text=f"Auto-converting {len(mismatched_indices)} file(s) for {sec_key}...", fg="blue")
            self.update_idletasks()
            for idx in mismatched_indices:
                result[idx] = self._convert_entry_for_section(
                    result[idx], sec_key, wav_loop=wav_loops.get(idx)
                )
        except subprocess.CalledProcessError as e:
            err = (e.stderr or e.stdout or str(e))[-800:]
            messagebox.showerror("Conversion Failed", f"FFmpeg failed to convert the audio:\n\n{err}")
            self.lbl_status.config(text="Auto-conversion failed.", fg="red")
            return None
        except Exception as e:
            messagebox.showerror("Conversion Failed", str(e))
            self.lbl_status.config(text="Auto-conversion failed.", fg="red")
            return None

        return result

    def add_tracks_to_section(self):
        if self.busy or not self.archive.path:
            if not self.archive.path:
                messagebox.showwarning("No VO.AFS", "Load DATA/VO.AFS first.")
            return

        sec_choice = self.var_add_section.get()
        sec_key = "VOICE" if sec_choice == "Voice" else sec_choice
        _, ins_pos = get_channel_bounds(self.layout, sec_key)

        paths = filedialog.askopenfilenames(
            title=f"Select .ADX File(s) to Add to {sec_choice} Section (at ID {ins_pos})",
            filetypes=[("CRI ADX & Audio Files", "*.adx *.ADX *.wav *.WAV *.mp3 *.flac *.ogg"), ("CRI ADX Audio", "*.adx *.ADX"), ("WAV Audio", "*.wav *.WAV"), ("All Files", "*.*")],
        )
        if not paths:
            return

        new_entries = [self._make_entry_from_file(p, "Added") for p in paths]
        new_entries = self._validate_and_prepare_imports(new_entries, sec_key)
        if not new_entries:
            return

        count = len(new_entries)
        if self.layout["voice_end"] + count > VO_MAX_SLTI_LIMIT:
            messagebox.showerror("Limit Reached", f"Adding {count} track(s) would exceed the 16-bit slti limit ({VO_MAX_SLTI_LIMIT}).")
            return

        for offset, ent in enumerate(new_entries):
            self.archive.entries.insert(ins_pos + offset, ent)
        self.archive.dirty = True

        self._adjust_layout_for_section_delta(sec_key, count)
        self._shift_battle_ui_ids_for_splice(ins_pos, count)

        filter_map = {"BGM": "BGM", "SFX": "SFX", "BGSFX": "BGSFX", "VOICE": "Story Voices"}
        self.var_filter.set(filter_map.get(sec_key, FILTER_OPTIONS[0]))
        self.refresh_tree(select_fid=ins_pos)
        self.lbl_status.config(
            text=f"Added {count} track(s) to {sec_choice} at ID {ins_pos} (DkZ #{ins_pos + 1}). Remember to Save!",
            fg="blue",
        )

    def insert_track(self):
        if self.busy or not self.archive.path:
            if not self.archive.path:
                messagebox.showwarning("No VO.AFS", "Load DATA/VO.AFS first.")
            return
        fids = self._get_selected_fids()
        if len(fids) != 1:
            messagebox.showinfo("Select One Slot", "Select a single track to insert before.")
            return
        ins_idx = fids[0]
        sec_key = get_section_key(ins_idx, self.layout)

        proceed = messagebox.askyesno(
            f"Insert Inside {sec_key} Section?",
            f"Inserting before ID {ins_idx} places the new file(s) inside the {sec_key} section.\n\n"
            f"• SLPS section boundaries and Battle/UI audio tables will shift automatically.\n"
            f"• Any VN script commands (-153/-154/-157/-155) referencing tracks AFTER ID {ins_idx} inside {sec_key} "
            f"(or chapter voice bases if Voice start shifts) will need to be updated in Script Creator.\n\n"
            f"(Tip: Use 'Add .ADX...' to add at the END of {sec_key} without shifting existing {sec_key} script IDs.)\n\n"
            f"Insert before ID {ins_idx} anyway?",
        )
        if not proceed:
            return

        paths = filedialog.askopenfilenames(
            title=f"Select .ADX File(s) to Insert Before ID {ins_idx} ({sec_key})",
            filetypes=[("CRI ADX & Audio Files", "*.adx *.ADX *.wav *.WAV *.mp3 *.flac *.ogg"), ("CRI ADX Audio", "*.adx *.ADX"), ("WAV Audio", "*.wav *.WAV"), ("All Files", "*.*")],
        )
        if not paths:
            return

        new_entries = [self._make_entry_from_file(p, "Inserted") for p in paths]
        new_entries = self._validate_and_prepare_imports(new_entries, sec_key)
        if not new_entries:
            return

        count = len(new_entries)
        if self.layout["voice_end"] + count > VO_MAX_SLTI_LIMIT:
            messagebox.showerror("Limit Reached", f"Adding {count} track(s) would exceed the 16-bit slti limit ({VO_MAX_SLTI_LIMIT}).")
            return

        for offset, ent in enumerate(new_entries):
            self.archive.entries.insert(ins_idx + offset, ent)
        self.archive.dirty = True
        self._adjust_layout_for_section_delta(sec_key, count)
        self._shift_battle_ui_ids_for_splice(ins_idx, count)
        self.refresh_tree(select_fid=ins_idx)
        self.lbl_status.config(text=f"Inserted {count} track(s) into {sec_key} at ID {ins_idx}. Remember to Save!", fg="blue")

    def replace_track(self):
        if self.busy or not self.archive.path:
            if not self.archive.path:
                messagebox.showwarning("No VO.AFS", "Load DATA/VO.AFS first.")
            return
        fids = self._get_selected_fids()
        if len(fids) != 1:
            messagebox.showinfo("Select One Track", "Select a single track to replace.")
            return
        fid = fids[0]
        old = self.archive.entries[fid]

        path = filedialog.askopenfilename(
            title=f"Select Replacement .ADX for ID {fid} ({old.name})",
            filetypes=[("CRI ADX & Audio Files", "*.adx *.ADX *.wav *.WAV *.mp3 *.flac *.ogg"), ("CRI ADX Audio", "*.adx *.ADX"), ("WAV Audio", "*.wav *.WAV"), ("All Files", "*.*")],
        )
        if not path:
            return

        new_entry = self._make_entry_from_file(path, "Replaced", keep_name=old.name, keep_meta=old.dir_meta)
        new_entry.orig_index = old.orig_index
        sec_key = get_section_key(fid, self.layout)
        prepared = self._validate_and_prepare_imports([new_entry], sec_key)
        if not prepared:
            return
        new_entry = prepared[0]

        self.archive.entries[fid] = new_entry
        self.archive.dirty = True
        self.refresh_tree(select_fid=fid)
        self.lbl_status.config(text=f"Replaced ID {fid} with {os.path.basename(path)}. Remember to Save!", fg="blue")

    def remove_tracks(self):
        if self.busy or not self.archive.path:
            return
        fids = self._get_selected_fids()
        if not fids:
            messagebox.showinfo("No Selection", "Select one or more tracks to remove.")
            return

        sec_counts = {"BGM": 0, "SFX": 0, "BGSFX": 0, "VOICE": 0}
        for fid in fids:
            sec_counts[get_section_key(fid, self.layout)] += 1

        for sec_key, rm_cnt in sec_counts.items():
            c_min, c_max = get_channel_bounds(self.layout, sec_key)
            if (c_max - c_min) - rm_cnt < 1:
                messagebox.showerror("Cannot Empty Section", f"The {sec_key} section must keep at least 1 track.")
                return

        if not messagebox.askyesno(
            "Confirm Remove",
            f"Remove {len(fids)} track(s) from VO.AFS?\n\n"
            f"SLPS section bounds and Battle/UI audio tables will shift automatically.\n"
            f"(Note: Removing a track shifts later script IDs in that section, and shifting Voice start requires "
            f"updating chapter voice bases in Script Creator. To silence a track without shifting IDs, "
            f"use 'Replace...' with a silent .ADX instead.)",
        ):
            return

        for fid in reversed(fids):
            sec_key = get_section_key(fid, self.layout)
            del self.archive.entries[fid]
            self._adjust_layout_for_section_delta(sec_key, -1)
            self._shift_battle_ui_ids_for_splice(fid + 1, -1)

        self.archive.dirty = True
        next_sel = min(fids[0], len(self.archive.entries) - 1) if self.archive.entries else None
        self.refresh_tree(select_fid=next_sel)
        self.lbl_status.config(text=f"Removed {len(fids)} track(s). Remember to Save!", fg="blue")

    def move_track_in_section(self, delta: int):
        if self.busy or not self.archive.path:
            return
        fids = self._get_selected_fids()
        if len(fids) != 1:
            messagebox.showinfo("Select One Track", "Select a single track to move within its section.")
            return
        fid = fids[0]
        target = fid + delta
        if not (0 <= target < len(self.archive.entries)):
            return
        if get_section_key(fid, self.layout) != get_section_key(target, self.layout):
            messagebox.showinfo("Section Boundary", "Tracks can only be reordered within their own section.")
            return

        self.archive.entries[fid], self.archive.entries[target] = (
            self.archive.entries[target],
            self.archive.entries[fid],
        )
        self.archive.dirty = True
        self._swap_battle_ui_ids(fid, target)
        self.refresh_tree(select_fid=target)
        self.lbl_status.config(text=f"Swapped ID {fid} and ID {target}. Remember to Save!", fg="blue")

    def extract_tracks(self):
        if self.busy or not self.archive.path:
            return
        fids = self._get_selected_fids()
        if not fids:
            messagebox.showinfo("No Selection", "Select one or more tracks to extract.")
            return

        if len(fids) == 1:
            fid = fids[0]
            default_name = self.archive.entries[fid].name
            if not default_name.lower().endswith(".adx"):
                default_name += ".adx"
            out_path = filedialog.asksaveasfilename(
                title=f"Extract ID {fid} ({default_name})",
                initialfile=f"{fid:04d}_{default_name}",
                defaultextension=".adx",
                filetypes=[("CRI ADX Audio", "*.adx"), ("All Files", "*.*")],
            )
            if not out_path:
                return
            try:
                self.archive.extract_entry(fid, out_path)
                self.lbl_status.config(text=f"Extracted ID {fid} -> {os.path.basename(out_path)}", fg="green")
            except Exception as e:
                messagebox.showerror("Extract Error", str(e))
        else:
            out_dir = filedialog.askdirectory(title=f"Select Output Folder for {len(fids)} Tracks")
            if not out_dir:
                return
            try:
                for fid in fids:
                    name = self.archive.entries[fid].name
                    if not name.lower().endswith(".adx"):
                        name += ".adx"
                    out_path = os.path.join(out_dir, f"{fid:04d}_{name}")
                    self.archive.extract_entry(fid, out_path)
                self.lbl_status.config(text=f"Extracted {len(fids)} tracks to {out_dir}", fg="green")
                messagebox.showinfo("Extracted", f"Extracted {len(fids)} tracks to:\n{out_dir}")
            except Exception as e:
                messagebox.showerror("Extract Error", str(e))

    def extract_tracks_as_wav(self):
        if self.busy or not self.archive.path:
            return
        if not os.path.exists(self.vgmstream_path):
            messagebox.showerror("Missing vgmstream", f"vgmstream-cli.exe not found at:\n{self.vgmstream_path}")
            return
        fids = self._get_selected_fids()
        if not fids:
            messagebox.showinfo("No Selection", "Select one or more tracks to extract as WAV.")
            return

        if len(fids) == 1:
            fid = fids[0]
            base = os.path.splitext(self.archive.entries[fid].name)[0]
            out_path = filedialog.asksaveasfilename(
                title=f"Extract ID {fid} as WAV",
                initialfile=f"{fid:04d}_{base}.wav",
                defaultextension=".wav",
                filetypes=[("WAV Audio", "*.wav"), ("All Files", "*.*")],
            )
            if not out_path:
                return
            targets = [(fid, out_path)]
        else:
            out_dir = filedialog.askdirectory(title=f"Select Output Folder for {len(fids)} WAV Files")
            if not out_dir:
                return
            targets = [
                (fid, os.path.join(out_dir, f"{fid:04d}_{os.path.splitext(self.archive.entries[fid].name)[0]}.wav"))
                for fid in fids
            ]

        self._set_busy(True, f"Extracting {len(targets)} track(s) as WAV...", "blue")

        def worker():
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            tmp_dir = tempfile.mkdtemp(prefix="shana_wav_")
            try:
                total = len(targets)
                for i, (fid, wav_path) in enumerate(targets):
                    tmp_adx = os.path.join(tmp_dir, f"trk_{fid}.adx")
                    self.archive.extract_entry(fid, tmp_adx)
                    cmd = [self.vgmstream_path, "-i", "-o", os.path.normpath(wav_path), tmp_adx]
                    subprocess.run(cmd, check=True, capture_output=True, text=True, creationflags=creation_flags)
                    try:
                        os.remove(tmp_adx)
                    except OSError:
                        pass
                    pct = ((i + 1) / total) * 100.0
                    self.after(0, lambda p=pct: self.progress.configure(value=p))

                msg = f"Extracted {total} track(s) to WAV."
                self.after(0, lambda: self._set_busy(False, msg, "green"))
                if total == 1:
                    self.after(0, lambda: messagebox.showinfo("Extracted WAV", f"Saved WAV to:\n{targets[0][1]}"))
                else:
                    self.after(0, lambda: messagebox.showinfo("Extracted WAV", f"Saved {total} WAV files to:\n{os.path.dirname(targets[0][1])}"))
            except subprocess.CalledProcessError as e:
                err = (e.stderr or e.stdout or str(e))[-1000:]
                self.after(0, lambda: self._set_busy(False, "WAV extraction failed.", "red"))
                self.after(0, lambda m=err: messagebox.showerror("vgmstream Error", m))
            except Exception as e:
                self.after(0, lambda: self._set_busy(False, "WAV extraction failed.", "red"))
                self.after(0, lambda m=str(e): messagebox.showerror("Extract Error", m))
            finally:
                try:
                    os.rmdir(tmp_dir)
                except OSError:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # SLPS SYNC & FULL SAVE (VO.AFS + SLPS_255.99)
    # ------------------------------------------------------------------
    def sync_slps_bounds_only(self):
        if self.busy:
            return
        if not self.slps_path or not os.path.exists(self.slps_path):
            messagebox.showerror("No SLPS", "Load SLPS_255.99 first.")
            return
        if self.archive.dirty:
            messagebox.showwarning(
                "Unsaved VO.AFS",
                "VO.AFS has unsaved track additions/removals. Use 'Save VO.AFS & Sync SLPS' instead.",
            )
            return
        try:
            target = dict(self.layout)
            if self.archive.path:
                target["voice_end"] = len(self.archive.entries)
            changed = patch_slps_audio_layout(self.slps_path, target, make_backup=True)
            self.load_slps(self.slps_path, silent=True)
            if changed:
                messagebox.showinfo(
                    "SLPS Synced",
                    f"Aligned all SLPS_255.99 channel & slti/addiu bounds:\n\n"
                    f"• BGM:   0 .. {target['sfx_start'] - 1}\n"
                    f"• SFX:   {target['sfx_start']} .. {target['bgsfx_start'] - 1}\n"
                    f"• BGSFX: {target['bgsfx_start']} .. {target['voice_start'] - 1}\n"
                    f"• Voice: {target['voice_start']} .. {target['voice_end'] - 1}",
                )
            else:
                messagebox.showinfo("Already Synced", "SLPS_255.99 already matches this section layout.")
        except Exception as e:
            messagebox.showerror("SLPS Sync Error", str(e))

    def save_all(self):
        if self.busy:
            return
        if not self.archive.path:
            messagebox.showwarning("No VO.AFS", "Load DATA/VO.AFS first.")
            return

        do_patch_slps = self.var_auto_patch_slps.get()

        target_layout = dict(self.layout)
        target_layout["voice_end"] = len(self.archive.entries)
        try:
            validate_layout(target_layout)
        except ValueError as e:
            messagebox.showerror("Invalid Section Layout", str(e))
            return

        if do_patch_slps:
            if not self.slps_path or not os.path.exists(self.slps_path):
                if not messagebox.askyesno(
                    "SLPS Not Loaded",
                    "SLPS_255.99 is not loaded. Save VO.AFS without patching SLPS?",
                ):
                    return
                do_patch_slps = False
            else:
                try:
                    self._collect_battle_editor_fields()
                except ValueError as e:
                    messagebox.showerror("Invalid Battle/UI Audio Field", str(e))
                    return

        old_voice_start = self.disk_layout["voice_start"]
        delta_voice = target_layout["voice_start"] - old_voice_start

        self._set_busy(True, "Rebuilding VO.AFS... (this may take a moment for large archives)", "blue")

        def worker():
            try:
                def prog(done, total):
                    pct = (done / total) * 100.0 if total else 0
                    self.after(0, lambda p=pct: self.progress.configure(value=p))

                self.archive.save(progress_cb=prog)

                slps_bounds_changed = False
                slps_battle_changed = False

                if do_patch_slps and self.slps_path:
                    self.after(0, lambda: self.lbl_status.config(text="Patching SLPS_255.99 bounds & Battle/UI tables...", fg="blue"))
                    slps_bounds_changed = patch_slps_audio_layout(self.slps_path, target_layout, make_backup=True)
                    slps_battle_changed = patch_battle_ui_audio(
                        self.slps_path,
                        target_layout,
                        self.battle_rows,
                        self.hardcoded_vals,
                        event_voices=self.battle_event_voices,
                        make_backup=True,
                    )

                self.after(
                    0,
                    lambda: self._on_save_complete(
                        target_layout, do_patch_slps, slps_bounds_changed, slps_battle_changed, old_voice_start, delta_voice
                    ),
                )
            except Exception as e:
                self.after(0, lambda err=e: self._on_save_error(err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_save_complete(
        self,
        target_layout: Dict[str, int],
        do_patch_slps: bool,
        slps_bounds_changed: bool,
        slps_battle_changed: bool,
        old_voice_start: int,
        delta_voice: int,
    ):
        self._set_busy(False, "Save & synchronization complete.", "green")
        if self.slps_path and os.path.exists(self.slps_path):
            self.load_slps(self.slps_path, silent=True)
        else:
            self.layout = dict(target_layout)
            self.disk_layout = dict(target_layout)
            self.layout_dirty = False
            self._update_layout_display()
        self.refresh_tree()

        lines = [
            f"VO.AFS saved ({len(self.archive.entries)} total tracks).",
            "",
            "Section Layout:",
            f"• BGM:   0 .. {target_layout['sfx_start'] - 1} ({target_layout['sfx_start']} tracks)",
            f"• SFX:   {target_layout['sfx_start']} .. {target_layout['bgsfx_start'] - 1} ({target_layout['bgsfx_start'] - target_layout['sfx_start']} tracks)",
            f"• BGSFX: {target_layout['bgsfx_start']} .. {target_layout['voice_start'] - 1} ({target_layout['voice_start'] - target_layout['bgsfx_start']} tracks)",
            f"• Voice: {target_layout['voice_start']} .. {target_layout['voice_end'] - 1} ({target_layout['voice_end'] - target_layout['voice_start']} tracks)",
        ]
        if do_patch_slps:
            lines.append("")
            if slps_bounds_changed or slps_battle_changed:
                parts = []
                if slps_bounds_changed:
                    parts.append("channel/slti/addiu bounds")
                if slps_battle_changed:
                    parts.append("Battle/Menu/UI audio tables")
                lines.append("SLPS_255.99 patched: " + " + ".join(parts) + ".")
            else:
                lines.append("SLPS_255.99 was already up to date.")
        if delta_voice != 0:
            lines.append("")
            lines.append(
                f"Note: Voice section start shifted by {delta_voice:+d} "
                f"({old_voice_start} -> {target_layout['voice_start']}). "
                f"Remember to adjust your chapter voice bases in Script Creator."
            )

        messagebox.showinfo("Save Complete", "\n".join(lines))

    def _on_save_error(self, err: Exception):
        self._set_busy(False, "Save failed.", "red")
        messagebox.showerror("Save Error", str(err))

    def _on_close(self):
        if self.busy:
            messagebox.showwarning("Busy", "Please wait for the current operation to finish.")
            return
        if self.archive.dirty or self.battle_dirty or self.layout_dirty:
            parts = []
            if self.archive.dirty:
                parts.append("VO.AFS")
            if self.battle_dirty or self.layout_dirty:
                parts.append("SLPS_255.99")
            if not messagebox.askyesno("Unsaved Changes", f"You have unsaved changes to {' and '.join(parts)}. Exit anyway?"):
                return
        for p in self._temp_import_files:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        self.destroy()


if __name__ == "__main__":
    app = ShanaSoundManager()
    app.mainloop()