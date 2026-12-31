import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import struct
import shutil
import json
import re
import os
from datetime import datetime

# ==========================================
# MASTER COMMAND DEFINITION SYSTEM (SC.AFS)
# ==========================================
class CommandDef:
    def __init__(self, opcode, name, default_args=None, description="", is_graphics=False):
        self.opcode = opcode
        self.name = name
        self.default_args = default_args if default_args is not None else []
        self.arg_count = len(self.default_args)
        self.description = description
        self.is_graphics = is_graphics

COMMAND_REGISTRY = [
    CommandDef(16, "Layer/Modifier", []),
    CommandDef(-4, "Anchor", []),
    CommandDef(-7, "Fade From Black", [8], "Fades from black, with Arg1 fade speed (higher is faster)."),
    CommandDef(-8, "Fade To Black", [8], "Fades to black, with Arg1 fade speed (higher is faster)."),
    CommandDef(-9, "Event Fade To Black", [8], "Fades to black, with Arg1 fade speed (higher is faster), along with audio and text overlays."),
    CommandDef(-10, "Fade From White", [8], "Fades from white, with Arg1 fade speed (higher is faster)."),
    CommandDef(-11, "Fade To White", [8], "Fades to white, with Arg1 fade speed (higher is faster)."),
    CommandDef(-12, "Wait For Frames", [120], "Waits for Arg1 frames."),
    CommandDef(-13, "Wait For SFX Unskippable", []),
    CommandDef(-14, "Disable Skip", []),
    CommandDef(-15, "Enable Skip", []),
    CommandDef(-16, "Speaker ID", [1], "Sets the speaker ID to Arg1, and puts text in the nameplate until -1 is hit."),
    CommandDef(-18, "Show Textbox", []),
    CommandDef(-19, "Hide Textbox", []),
    CommandDef(-20, "Play Video", [0], "Plays Video ID Arg1"),
    CommandDef(-23, "Start Vibration", [1], "Vibrates controller by intensity Arg1 (0-255)"),
    CommandDef(-24, "Stop Vibration", []),
    CommandDef(-27, "Adjust Points", [1, 0], "Adjusts Arg1's points by Arg2 (23 slots 1-23).  Max == 100"),
    CommandDef(-29, "Compare Points and Jump", [1, 2, 1], "Jumps to Arg3 if Arg1 >= Arg2"),
    CommandDef(-32, "Jump To Chapter or EOF", [1], "NOTE: Don't use this unless you've patched your ISO to allow more than 8 script files.\nUSAGE: 0 is EOF, 1-N is the chapter idx."),
    CommandDef(-33, "IF", [0, -32765, 2, 1, -1], "Block ID Arg1, If Arg2 is Arg3 to Arg4 (if Arg5 is -1, end check, otherwise continue.)"),
    CommandDef(-34, "ELIF", [0, -32765, 2, 1, -1], "Block ID Arg1, Elif Arg2 is Arg3 to Arg4 (if Arg5 is -1, end check, otherwise continue.)"),
    CommandDef(-35, "ELSE", [0], "Block ID Arg1, else"),
    CommandDef(-36, "ENDIF", [0], "Block ID Arg1, End if"),
    CommandDef(-37, "Wait for SFX Skippable", []),
    CommandDef(-56, "Load Double BU", [0, 0, 16], "Loads Arg1 to the left and Arg2 to the right, with Arg3 fade speed."),
    CommandDef(-63, "Load SP Sprite", [-1, 16], "Loads SP ID Arg1 with Arg2 fade speed.\nIf Arg1 is -1, it unloads."),
    CommandDef(-64, "Update Sprite Layer/Anim", [4, -1024, 16], "Loads Sprite ID Arg2 on to Arg1 Layer, with Arg3 fade speed.\nIf Arg2 is -1024, It does it by cached ID."),
    CommandDef(-65, "Fade Out Sprite", [1, 16], "Fades out Sprite ID Arg1, with Arg2 fade speed."),
    CommandDef(-66, "Load Event CG", [36, 16], "Fades out sprites, then loads BK ID Arg1, with Arg2 fade speed."),
    CommandDef(-67, "Load BU Sprite", [1, 16], "Loads BU ID Arg1 with Arg2 fade speed.\nIf Arg1 is -1, it unloads."),
    CommandDef(-68, "Load BK", [1, 16], "Loads BK ID Arg 1, with Arg2 fade speed."),
    CommandDef(-74, "Seal Overlay Update", []),
    CommandDef(-77, "Screen Shake", [1], "Shakes the screen by Arg1 shake type/intensity."),
    CommandDef(-78, "Stop Shake", []),
    CommandDef(-81, "Layer Parameter", [0, 0], "Sets Layer ID Arg1 (Slots 0, 2-8) with parameter Arg2."),
    CommandDef(-82, "Layer Parameter and Reset Timer", [2, 130], "Resets Layer's timer and sets Layer ID Arg1 (0, 2-8) with parameter Arg2."),
    CommandDef(-83, "Sprite Mouth Anim Control", [-1], "Sets lip-sync control to Mode ID Arg1 (-1 == Don't Animate)."),
    CommandDef(-86, "Fade Static", [2, 64], "Loads static Mode Arg1 (0 == off, > 0 == active) with Arg2 opacity."),
    CommandDef(-91, "Load BK w/ Wobble", [6, 16], "Loads BK ID Arg1 with Wobble at Arg2 fade speed."),
    CommandDef(-93, "Wipe Red from BK", [84, 16], "Loads BK ID Arg1 and clears Seal effect at Agr2 fade speed."),
    CommandDef(-102, "QTE Trigger", [1], "Triggers a QTE with ID Arg1"),
    CommandDef(-103, "QTE Parameters", [1, 2, 5, 5, 5, 5, 5, -1], "Jump to Arg1 if successful, otherwise Arg2, with any combination of buttons until -1 is reached (IDs 4-15, 6 total)."),
    CommandDef(-104, "Unused Flag Set", [0], "If Arg1 is 1, it sets it. If it's 0, it makes a new line."),
    CommandDef(-105, "Unused Flag Clear", [], "Also resets the textbox opacity."),
    CommandDef(-119, "Load Mea Overlay", []),
    CommandDef(-120, "Adjust Counter", [0, 1], "Adjusts Arg1's counter by Arg2 (8 slots 0-7).  Max == 10000"),
    CommandDef(-121, "Init Battle", [0]),
    CommandDef(-122, "Load BK w/ Red", [155], "Loads BK ID Arg1 with Seal effect."),
    CommandDef(-123, "Ruby Close", []),
    CommandDef(-124, "Ruby Open", [1]),
    CommandDef(-129, "Jump", [0], "Jumps to Arg1 (Beginning of script jump pointers). Unconditional."),
    CommandDef(-131, "Jump If Flag == One", [0, 0], "Jumps to Arg2 if the flag idx in Arg1 is one (32 total 0-31)."),
    CommandDef(-133, "Jump If Flag == Zero", [0, 0], "Jumps to Arg2 if the flag idx in Arg1 is zero (32 total 0-31)."),
    CommandDef(-135, "Jump If Multi-Flag == One", [0, 0, 0, -1], "Jumps to the last Arg if all flags listed are one (32 total 0-31)."),
    CommandDef(-141, "Set Flag", [1], "Sets Arg1 Flag to 1 (32 total 0-31)."),
    CommandDef(-143, "Clear Flag", [1], "Sets Arg1 Flag to 0 (32 total 0-31)."),
    CommandDef(-153, "Play BGM", [3], "Plays BGM Arg1."),
    CommandDef(-154, "Play SFX", [1, 0], "Plays SFX Arg1 (0-47, -1 = none). Arg2 is unused and may break if >= 2."),
    CommandDef(-155, "Play Voice Line Relative", [1, 0], "Plays Voice Line ID Arg1. Arg2 is unused.\nLocked to the chapter."),
    CommandDef(-156, "Play Voice Line Global", [1, 0], "Plays Voice Line ID Arg1. Arg2 is unused.\nFor all voice lines."),
    CommandDef(-157, "Play BGSFX", [0], "Plays Background SFX Arg1."),
    CommandDef(-161, "MC Branch", [4, 0], "Starts a multiple choice branch for text at Scene Jump Arg1 and MC Anchor Arg2."),
]

KNOWN_CODES = {cmd.opcode: (cmd.name, cmd.arg_count) for cmd in COMMAND_REGISTRY if not cmd.is_graphics}
GRAPHICS_CODES = {cmd.opcode: cmd.name for cmd in COMMAND_REGISTRY if cmd.is_graphics}
UI_COMMAND_MAP = {f"{cmd.name} ({cmd.opcode})": (cmd.opcode, cmd.default_args) for cmd in COMMAND_REGISTRY}
UI_COMMAND_DESC = {f"{cmd.name} ({cmd.opcode})": cmd.description for cmd in COMMAND_REGISTRY}
OPCODE_DESC = {cmd.opcode: cmd.description for cmd in COMMAND_REGISTRY if cmd.description}

VOICE_DISABLED_SENTINEL = b"voice_not_exist\x00"
VOICE_SECTIONS_FILE = "voice_sections.json"

# Optional: you can hardcode your 8 chapter bases here, or click "Scan SC.AFS" in the UI
DEFAULT_VOICE_PRESETS = [
    ("Keep Imported Header", None),
    ("Disabled (voice_not_exist)", "DISABLED"),
    ("Raw VO.AFS Index (Base 0)", 0),
    ("First Voice Slot (Base 279)", 279),
]


# ==========================================
# SHARED VRIDGE LT.BIN DICTIONARY
# ==========================================
MASTER_SYMBOLS = (
    " 、。，．・：；？！゛゜´｀¨＾￣＿ヽヾゝゞ〃仝々〆〇ー—‐／＼" #32
    "～∥｜…‥‘’“”（）〔〕［］｛｝〈〉《》「」『』【】＋－±×÷" #64
    "＝≠＜＞≦≧∞∴♂♀°′″℃￥＄￠￡％＃＆＊＠§☆★○●◎◇◆□" #96
    "■△▲▽▼※〒→←↑↓〓∈∋⊆⊇⊂⊃∪∩∧∨¬⇒⇔∀∃∠⊥⌒∂∇" #128
    "≡≒≪≫√∽∝∵∫∬Å‰♯♭♪†‡¶0123456789ABCD" #160
    "EFGHIJKLMNOPQRSTUVWXYZabcdefghij" #192
    "klmnopqrstuvwxyzぁあぃいぅうぇえぉおかがきぎくぐ" #224
    "けげこごさざしじすずせぜそぞただちぢっつづてでとどなにぬねのはば" #256
    "ぱひびぴふぶぷへべぺほぼぽまみむめもゃやゅゆょよらりるれろゎわゐ" #288
    "ゑをんァアィイゥウェエォオカガキギクグケゲコゴサザシジスズセゼソ" #320
    "ゾタダチヂッツヅテデトドナニヌネノハバパヒビピフブプヘベペホボポ" #352
    "マミムメモャヤュユョヨラリルレロヮワヰヱヲンヴヵヶΑΒΓΔΕΖΗ" #384
    "ΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩαβγδεζηθικλμνξο" #416
    "πρστυφχψωАБВГДЕЁЖЗИЙКЛМНОПРСТУФХ" #448
    "ЦЧШЩЪЫЬЭЮЯабвгдеёжзийклмнопрстуф" #480
    "хцчшщъыьэюя" #491
)

ID_TO_CHAR = {i: char for i, char in enumerate(MASTER_SYMBOLS)}

KANJI_BASE_ID = 491
for ku in range(16, 85):
    for ten in range(1, 95):
        current_id = KANJI_BASE_ID + ((ku - 16) * 94) + (ten - 1)
        euc_bytes = bytes([ku + 0xA0, ten + 0xA0])
        try:
            ID_TO_CHAR[current_id] = euc_bytes.decode("euc-jp")
        except UnicodeDecodeError:
            pass

# Manual override for custom developer glyphs crammed into empty JIS slots
CUSTOM_KANJI = {
    3456: "―",
    3457: "憑",
    3458: "刹",
    3459: "嗅",
    3460: "櫃",
    3461: "憫",
    3462: "饅",
    3463: "栞",
    3464: "躙",
    3468: "蛮",
    3470: "滲",
    3471: "痒",
    3474: "贄",
    3475: "騙",
    3476: "睨",
    3477: "碌",
    3478: "笊",
    3481: "瞞",
    3482: "舐",
    3483: "藉",
    3484: "嗜",
    3485: "蜃",
    3487: "贅",
    3489: "蹂",
    3490: "躊",
    3491: "躇",
    3492: "咆",
    3493: "軋",
    3498: "磔",
}
for _cid, _c in CUSTOM_KANJI.items():
    ID_TO_CHAR[_cid] = _c

CHAR_TO_ID = {v: k for k, v in ID_TO_CHAR.items()}


# ==========================================
# ALBUM TEXT (SLPS) CONSTANTS & ELF HELPERS
# ==========================================
ALBUM_ASCII_FALLBACKS = {
    ",": "，", ".": "．", "!": "！", "?": "？", ":": "：", ";": "；",
    "(": "（", ")": "）", "[": "［", "]": "］", "{": "｛", "}": "｝",
    "-": "－", "+": "＋", "/": "／", "\\": "＼", "~": "～", "'": "’",
    '"': "”", "&": "＆", "%": "％", "#": "＃", "*": "＊", "@": "＠",
    "=": "＝", "<": "＜", ">": "＞", "|": "｜", "_": "＿", "$": "＄",
}

STOCK_PH0_DELTA = 0x00100000 - 0x80  # Converts legacy stock file offsets -> RAM VAs
LOCKED_VA = 0x0023FC50    # 『？？？？？？？？』 (fixed 24-byte slot, max 11 chars + FF FF)
LOCKED_CAP = 24
ANCHOR_1_VA = 0x0023FC68  # 『朝の鍛錬』
ANCHOR_2_VA = 0x0023FC80  # 『モテモテ悠二』
EXT_MAGIC = b"SHANALBM"   # 16-byte header: 8B magic + 4B orig_eof + 4B reserved
EXT_HDR_SIZE = 16
DEFAULT_EXT_VADDR = 0x01EE0000  # Safely above SHSP (0x01E80000) and below 1 MB stack (0x01F00000)
STACK_BOTTOM_VA = 0x01F00000
META_FILENAME = "album_table_meta.json"


def parse_elf_info(data):
    if data[:4] != b"\x7fELF":
        raise ValueError("Selected file is not a valid PS2 ELF (SLPS) executable.")
    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_phentsize = struct.unpack_from("<H", data, 0x2A)[0]
    e_phnum = struct.unpack_from("<H", data, 0x2C)[0]
    pheaders = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        fields = struct.unpack_from("<8I", data, off)
        pheaders.append({
            "idx": i,
            "type": fields[0],
            "offset": fields[1],
            "vaddr": fields[2],
            "paddr": fields[3],
            "filesz": fields[4],
            "memsz": fields[5],
            "flags": fields[6],
            "align": fields[7],
        })
    load_segs = [ph for ph in pheaders if ph["type"] == 1 and ph["filesz"] > 0]
    if not load_segs:
        raise ValueError("No PT_LOAD segments found in ELF header.")
    return {
        "e_phoff": e_phoff,
        "e_phentsize": e_phentsize,
        "e_phnum": e_phnum,
        "pheaders": pheaders,
        "load_segs": load_segs,
    }


def find_existing_ext_segment(data, elf_info):
    for ph in elf_info["pheaders"]:
        off = ph["offset"]
        if ph["type"] == 1 and ph["filesz"] >= EXT_HDR_SIZE and off + EXT_HDR_SIZE <= len(data):
            if data[off : off + 8] == EXT_MAGIC:
                orig_eof = struct.unpack_from("<I", data, off + 8)[0]
                return {
                    "ph_idx": ph["idx"],
                    "offset": off,
                    "vaddr": ph["vaddr"],
                    "filesz": ph["filesz"],
                    "orig_eof": orig_eof,
                }
    return None


def ensure_phdr_room(data: bytearray):
    """Shifts segment payloads by 0x80-byte multiples if needed to fit one more PH at e_phoff."""
    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_shoff = struct.unpack_from("<I", data, 0x20)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    e_shentsize, e_shnum = struct.unpack_from("<HH", data, 0x2E)

    ph_offsets = []
    for i in range(e_phnum):
        _, p_off, _, _, p_filesz, _, _, _ = struct.unpack_from("<8I", data, e_phoff + i * e_phentsize)
        if p_off > 0 and p_filesz > 0:
            ph_offsets.append(p_off)
    min_seg_off = min(ph_offsets) if ph_offsets else 0x80
    needed_end = e_phoff + (e_phnum + 1) * e_phentsize

    if needed_end <= min_seg_off:
        return 0

    shift = (((needed_end - min_seg_off) + 0x7F) // 0x80) * 0x80
    data[min_seg_off:min_seg_off] = b"\x00" * shift

    for i in range(e_phnum):
        ph_pos = e_phoff + i * e_phentsize
        p_off = struct.unpack_from("<I", data, ph_pos + 4)[0]
        if p_off >= min_seg_off:
            struct.pack_into("<I", data, ph_pos + 4, p_off + shift)

    if e_shoff >= min_seg_off:
        e_shoff += shift
        struct.pack_into("<I", data, 0x20, e_shoff)
    if e_shoff > 0 and e_shnum > 0:
        for j in range(e_shnum):
            sh_pos = e_shoff + j * e_shentsize
            if sh_pos + 0x14 <= len(data):
                sh_off = struct.unpack_from("<I", data, sh_pos + 0x10)[0]
                if sh_off >= min_seg_off:
                    struct.pack_into("<I", data, sh_pos + 0x10, sh_off + shift)

    return shift


def file_to_vaddr(file_off, load_segs):
    for seg in load_segs:
        if seg["offset"] <= file_off < seg["offset"] + seg["filesz"]:
            return seg["vaddr"] + (file_off - seg["offset"])
    return None


def vaddr_to_file(vaddr, load_segs):
    for seg in load_segs:
        if seg["vaddr"] <= vaddr < seg["vaddr"] + seg["filesz"]:
            return seg["offset"] + (vaddr - seg["vaddr"])
    return None


def read_mips_lui_addiu(data, load_segs, lui_va, addiu_va):
    hi = struct.unpack_from("<I", data, vaddr_to_file(lui_va, load_segs))[0] & 0xFFFF
    lo = struct.unpack_from("<I", data, vaddr_to_file(addiu_va, load_segs))[0] & 0xFFFF
    slo = lo - 0x10000 if (lo & 0x8000) else lo
    return ((hi << 16) + slo) & 0xFFFFFFFF


def patch_mips_lui_addiu(data: bytearray, load_segs, lui_va, addiu_va, target_val):
    lo = target_val & 0xFFFF
    hi = ((target_val >> 16) + (1 if lo >= 0x8000 else 0)) & 0xFFFF
    hi_off = vaddr_to_file(lui_va, load_segs)
    lo_off = vaddr_to_file(addiu_va, load_segs)
    w_hi = (struct.unpack_from("<I", data, hi_off)[0] & 0xFFFF0000) | hi
    w_lo = (struct.unpack_from("<I", data, lo_off)[0] & 0xFFFF0000) | lo
    struct.pack_into("<I", data, hi_off, w_hi)
    struct.pack_into("<I", data, lo_off, w_lo)


def cap_crt0_heap_top(data: bytearray, load_segs, top_vaddr: int):
    """Caps crt0 InitHeap ($a1) so heap never grows into top_vaddr; never loosens a tighter cap."""
    cur_base = read_mips_lui_addiu(data, load_segs, 0x001001D0, 0x001001D8)
    cur_size = read_mips_lui_addiu(data, load_segs, 0x001001D4, 0x001001DC)
    if top_vaddr <= cur_base:
        return
    max_size = top_vaddr - cur_base
    if cur_size == 0xFFFFFFFF or cur_size > max_size:
        patch_mips_lui_addiu(data, load_segs, 0x001001D4, 0x001001DC, max_size)


def normalize_album_meta(meta: dict) -> dict:
    """Migrates legacy file-offset album_table_meta.json entries to RAM virtual addresses."""
    if not meta:
        return None
    if "table_va" in meta:
        return meta
    if "table_start" in meta and "pool_start" in meta and "pool_end" in meta:
        return {
            "table_va": meta["table_start"] + STOCK_PH0_DELTA,
            "stride": meta["stride"],
            "count": meta["count"],
            "pool_start_va": meta["pool_start"] + STOCK_PH0_DELTA,
            "pool_end_va": meta["pool_end"] + STOCK_PH0_DELTA,
        }
    return None


def read_lt_string(data, file_off, max_chars=80):
    if file_off is None or file_off < 0 or file_off + 2 > len(data) or (file_off % 2) != 0:
        return None, None
    ids = []
    pos = file_off
    for _ in range(max_chars):
        if pos + 2 > len(data):
            return None, None
        val = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        if val == 0xFFFF:
            return ids, pos
        if val >= 7000:
            return None, None
        ids.append(val)
    return None, None


def decode_lt_ids(ids):
    return "".join(ID_TO_CHAR.get(cid, f"<{cid}>") for cid in ids)


def encode_lt_text(text):
    out = bytearray()
    i = 0
    while i < len(text):
        if text[i] == "<":
            close = text.find(">", i + 1)
            if close != -1 and text[i + 1 : close].isdigit():
                out.extend(struct.pack("<H", int(text[i + 1 : close])))
                i = close + 1
                continue
        ch = text[i]
        if ch in CHAR_TO_ID:
            out.extend(struct.pack("<H", CHAR_TO_ID[ch]))
        elif ch in ALBUM_ASCII_FALLBACKS and ALBUM_ASCII_FALLBACKS[ch] in CHAR_TO_ID:
            out.extend(struct.pack("<H", CHAR_TO_ID[ALBUM_ASCII_FALLBACKS[ch]]))
        else:
            raise ValueError(f"Unsupported character for LT.BIN font: '{ch}' (U+{ord(ch):04X})")
        i += 1
    out.extend(struct.pack("<H", 0xFFFF))
    return bytes(out)


def is_album_str_ptr(data, load_segs, vaddr, ext_seg=None):
    foff = vaddr_to_file(vaddr, load_segs)
    if foff is None:
        return False
    in_orig = 0x0023E000 <= vaddr <= 0x00250000
    in_ext = ext_seg is not None and (ext_seg["offset"] + EXT_HDR_SIZE <= foff < ext_seg["offset"] + ext_seg["filesz"])
    if not (in_orig or in_ext):
        return False
    ids, _ = read_lt_string(data, foff)
    return ids is not None


def detect_album_table(data, elf_info, ext_seg=None):
    load_segs = elf_info["load_segs"]
    ph0 = next((s for s in load_segs if s["vaddr"] <= ANCHOR_1_VA < s["vaddr"] + s["filesz"]), None)
    if ph0 is None or vaddr_to_file(ANCHOR_2_VA, load_segs) is None:
        raise ValueError("Anchor RAM addresses 0x0023FC68 / 0x0023FC80 are outside ELF PT_LOAD segments.")

    p1_bytes = struct.pack("<I", ANCHOR_1_VA)
    p2_bytes = struct.pack("<I", ANCHOR_2_VA)
    ph0_start = ph0["offset"]
    ph0_end = ph0["offset"] + ph0["filesz"]

    hits = []
    start = ph0_start
    while True:
        idx = data.find(p1_bytes, start, ph0_end)
        if idx == -1:
            break
        if (idx - ph0_start) % 4 == 0:
            hits.append(idx)
        start = idx + 1

    found_pos = None
    found_stride = None

    for pos in hits:
        for stride in range(4, 260, 4):
            if pos + stride + 4 <= ph0_end and data[pos + stride : pos + stride + 4] == p2_bytes:
                found_pos = pos
                found_stride = stride
                break
        if found_pos is not None:
            break

    if found_pos is None:
        for pos in hits:
            for stride in range(4, 260, 4):
                if pos + stride * 2 + 4 <= ph0_end:
                    v1 = struct.unpack_from("<I", data, pos + stride)[0]
                    v2 = struct.unpack_from("<I", data, pos + stride * 2)[0]
                    if is_album_str_ptr(data, load_segs, v1, ext_seg) and is_album_str_ptr(data, load_segs, v2, ext_seg):
                        found_pos = pos
                        found_stride = stride
                        break
            if found_pos is not None:
                break

    if found_pos is None:
        raise ValueError(
            f"Could not auto-locate the Album pointer table.\n"
            f"Expected RAM pointers: Entry 1 = 0x{ANCHOR_1_VA:08X}, Entry 2 = 0x{ANCHOR_2_VA:08X}."
        )

    table_start = found_pos
    while table_start - found_stride >= ph0_start:
        prev_v = struct.unpack_from("<I", data, table_start - found_stride)[0]
        if is_album_str_ptr(data, load_segs, prev_v, ext_seg):
            table_start -= found_stride
        else:
            break

    table_offsets = []
    cur = table_start
    while cur + 4 <= ph0_end:
        v = struct.unpack_from("<I", data, cur)[0]
        if is_album_str_ptr(data, load_segs, v, ext_seg):
            table_offsets.append(cur)
            cur += found_stride
        else:
            break

    spans = {}
    for ptr_off in table_offsets:
        v = struct.unpack_from("<I", data, ptr_off)[0]
        if 0x0023E000 <= v <= 0x00250000:
            foff = vaddr_to_file(v, load_segs)
            if foff is not None:
                _, end_off = read_lt_string(data, foff)
                spans[foff] = end_off

    if not spans:
        raise ValueError("Could not locate any original pool strings to measure pool bounds.")

    sorted_spans = sorted(spans.items())
    pool_start = sorted_spans[0][0]
    last_end = sorted_spans[-1][1]

    for i in range(len(sorted_spans) - 1):
        cur_end = sorted_spans[i][1]
        nxt_start = sorted_spans[i + 1][0]
        if nxt_start > cur_end and any(b != 0 for b in data[cur_end:nxt_start]):
            raise ValueError(f"Non-zero data found between album strings at 0x{cur_end:X}..0x{nxt_start:X}.")

    aligned_end = (last_end + 0xF) & ~0xF
    pool_end = aligned_end if (aligned_end <= ph0_end and all(b == 0 for b in data[last_end:aligned_end])) else last_end

    table_va = file_to_vaddr(table_start, load_segs)
    pool_start_va = file_to_vaddr(pool_start, load_segs)
    pool_end_va = pool_start_va + (pool_end - pool_start)

    return {
        "table_va": table_va,
        "stride": found_stride,
        "count": len(table_offsets),
        "pool_start_va": pool_start_va,
        "pool_end_va": pool_end_va,
    }


# ==========================================
# CRI AFS ARCHIVE HELPER (REUSABLE)
# ==========================================
def align_2048(val):
    return (val + 0x7FF) & ~0x7FF


def format_file_size(num_bytes):
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


class AFSArchive:
    """
    Lightweight CRI AFS archive reader/writer with 2048-byte sector alignment,
    optional Shift-JIS filename directory preservation, one-time .bak backup,
    and atomic .tmp replacement.
    """
    def __init__(self, afs_path=None):
        self.path = None
        self.entries = []  # list of dicts: {"name", "offset", "size", "dir_meta"}
        self.has_dir = False
        self.dir_ptr_mode = "none"
        if afs_path:
            self.load(afs_path)

    def load(self, afs_path):
        file_size = os.path.getsize(afs_path)
        has_dir = False
        dir_ptr_mode = "none"
        entries = []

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
                    dir_names.append(name or f"file_{i:04d}.obj")
                    dir_metas.append(rec[32:48])
            else:
                dir_names = [f"file_{i:04d}.obj" for i in range(file_count)]
                dir_metas = [b"\x00" * 16 for _ in range(file_count)]

            for i, (off, sz) in enumerate(raw_toc):
                entries.append({
                    "name": dir_names[i],
                    "offset": off,
                    "size": sz,
                    "dir_meta": dir_metas[i],
                })

        self.path = afs_path
        self.entries = entries
        self.has_dir = has_dir
        self.dir_ptr_mode = dir_ptr_mode

    def read_entry(self, idx):
        if not self.path or not (0 <= idx < len(self.entries)):
            raise IndexError(f"AFS entry index {idx} out of range.")
        ent = self.entries[idx]
        if ent["size"] == 0:
            return b""
        with open(self.path, "rb") as f:
            f.seek(ent["offset"])
            data = f.read(ent["size"])
        if len(data) != ent["size"]:
            raise IOError(f"Unexpected EOF reading AFS entry #{idx} ({ent['name']}).")
        return data

    def suggest_next_filename(self, default_ext=".obj"):
        """Generates a sensible next filename for an appended AFS entry based on existing names."""
        existing_lower = {ent["name"].lower() for ent in self.entries}
        next_idx = len(self.entries)

        if self.entries:
            last_name = self.entries[-1]["name"]
            stem, ext = os.path.splitext(last_name)
            ext = ext or default_ext
            m = re.search(r"(\d+)(?!.*\d)", stem)
            if m:
                prefix = stem[: m.start()]
                num_str = m.group(1)
                suffix = stem[m.end() :]
                num = int(num_str) + 1
                width = len(num_str)
                for _ in range(1000):
                    cand = f"{prefix}{num:0{width}d}{suffix}{ext}"
                    if cand.lower() not in existing_lower and len(cand.encode("shift_jis", errors="replace")) <= 31:
                        return cand
                    num += 1
            else:
                num = next_idx + 1
                for _ in range(1000):
                    cand = f"{stem}_{num:02d}{ext}"
                    if cand.lower() not in existing_lower and len(cand.encode("shift_jis", errors="replace")) <= 31:
                        return cand
                    num += 1

        num = next_idx + 1
        while True:
            cand = f"sc_{num:02d}{default_ext}"
            if cand.lower() not in existing_lower:
                return cand
            num += 1

    def _build_dir_meta(self, size):
        now = datetime.now()
        return struct.pack(
            "<HHHHHHI",
            now.year,
            now.month,
            now.day,
            now.hour,
            now.minute,
            now.second,
            size,
        )

    def _write_archive(self, target_entries, payload_overrides, make_backup=True):
        if not self.path or not os.path.exists(self.path):
            raise ValueError("No AFS archive is currently loaded.")

        if make_backup:
            bak_path = self.path + ".bak"
            if not os.path.exists(bak_path):
                shutil.copy2(self.path, bak_path)

        tmp_path = self.path + ".tmp"
        file_count = len(target_entries)
        header_raw_size = 8 + (file_count + 1) * 8
        header_size = align_2048(header_raw_size)

        toc_offsets = []
        cur_pos = header_size

        try:
            with open(self.path, "rb") as src, open(tmp_path, "wb") as dst:
                dst.write(b"\x00" * header_size)

                for i, ent in enumerate(target_entries):
                    if i in payload_overrides:
                        payload = bytes(payload_overrides[i])
                        written = len(payload)
                        if written == 0:
                            toc_offsets.append((0, 0))
                        else:
                            entry_off = cur_pos
                            dst.write(payload)
                            pad = align_2048(written) - written
                            if pad > 0:
                                dst.write(b"\x00" * pad)
                            toc_offsets.append((entry_off, written))
                            cur_pos = entry_off + written + pad
                    else:
                        if ent["size"] == 0:
                            toc_offsets.append((0, 0))
                        else:
                            entry_off = cur_pos
                            src.seek(ent["offset"])
                            rem = ent["size"]
                            written = 0
                            while rem > 0:
                                buf = src.read(min(1024 * 1024, rem))
                                if not buf:
                                    raise IOError(f"Unexpected EOF reading AFS entry #{i} ({ent['name']}).")
                                dst.write(buf)
                                written += len(buf)
                                rem -= len(buf)
                            pad = align_2048(written) - written
                            if pad > 0:
                                dst.write(b"\x00" * pad)
                            toc_offsets.append((entry_off, written))
                            cur_pos = entry_off + written + pad

                dir_off, dir_sz = 0, 0
                if self.has_dir:
                    dir_off = cur_pos
                    dir_buf = bytearray()
                    for i, ent in enumerate(target_entries):
                        enc_name = ent["name"].encode("shift_jis", errors="replace")[:31]
                        name_field = enc_name.ljust(32, b"\x00")
                        meta = bytearray(ent["dir_meta"] if len(ent["dir_meta"]) == 16 else b"\x00" * 16)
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
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            raise

        os.replace(tmp_path, self.path)
        updated_entries = []
        for i, ent in enumerate(target_entries):
            off, sz = toc_offsets[i]
            meta = bytearray(ent["dir_meta"] if len(ent["dir_meta"]) == 16 else b"\x00" * 16)
            struct.pack_into("<I", meta, 12, sz)
            updated_entries.append({
                "name": ent["name"],
                "offset": off,
                "size": sz,
                "dir_meta": bytes(meta),
            })
        self.entries = updated_entries

    def replace_entry_and_save(self, target_idx, new_bytes, make_backup=True):
        if not (0 <= target_idx < len(self.entries)):
            raise IndexError(f"AFS entry index {target_idx} out of range.")
        target_entries = [dict(e) for e in self.entries]
        self._write_archive(target_entries, {target_idx: new_bytes}, make_backup=make_backup)

    def append_entry_and_save(self, new_name, new_bytes, make_backup=True):
        clean_name = (new_name or "").strip()
        if not clean_name:
            clean_name = self.suggest_next_filename(".obj")
        if len(clean_name.encode("shift_jis", errors="replace")) > 31:
            raise ValueError("AFS filename must be 31 bytes or fewer (Shift-JIS).")

        payload = bytes(new_bytes)
        new_idx = len(self.entries)
        target_entries = [dict(e) for e in self.entries]
        target_entries.append({
            "name": clean_name,
            "offset": 0,
            "size": len(payload),
            "dir_meta": self._build_dir_meta(len(payload)),
        })
        self._write_archive(target_entries, {new_idx: payload}, make_backup=make_backup)
        return new_idx


# ==========================================
# SC.AFS SCRIPT COMPILER
# ==========================================
class VridgeCompiler:
    def __init__(self, original_header=None):
        self.scene_base = 0x2880
        self.original_header = original_header
        self.opcodes = []

    def compile_bytes(self, node_list, voice_base=None):
        if not self.original_header:
            raise Exception("No original header found! Please Import a valid .OBJ or .AFS first.")

        self.opcodes = []
        binary = bytearray(self.original_header)

        if voice_base == "DISABLED":
            binary[0x00:0x10] = VOICE_DISABLED_SENTINEL
        elif isinstance(voice_base, int):
            if not (0 <= voice_base <= 4165):
                raise ValueError(f"Voice base {voice_base} is out of range (0..4165).")
            binary[0x00:0x10] = struct.pack("<H", voice_base) + b"\x00" * 14

        max_ptr_index = -1
        for node in node_list:
            if node["type"] == "JUMP_TARGET" and node["ptr_index"] > max_ptr_index:
                max_ptr_index = node["ptr_index"]

        if max_ptr_index >= 0:
            required_inline_size = 4 + ((max_ptr_index + 1) * 4)
            required_buffer_size = self.scene_base + required_inline_size
            if len(binary) < required_buffer_size:
                binary.extend(b"\x00" * (required_buffer_size - len(binary)))
            struct.pack_into("<I", binary, self.scene_base, required_inline_size)

        current_offset = len(binary)

        speaker_offsets = []
        mc_tables = {}
        mc_count = 0

        for node in node_list:
            if node["type"] == "JUMP_TARGET":
                ptr_loc = self.scene_base + 4 + (node["ptr_index"] * 4)
                struct.pack_into("<i", binary, ptr_loc, current_offset - self.scene_base)
                continue

            elif node["type"] == "MC_ANCHOR":
                mc_idx = node["mc_block"]
                opt_idx = node["mc_opt"]

                if mc_idx not in mc_tables:
                    mc_tables[mc_idx] = {"id": node["mc_id_val"], "opts": {}}

                mc_tables[mc_idx]["opts"][opt_idx] = current_offset - self.scene_base
                if mc_idx >= mc_count:
                    mc_count = mc_idx + 1
                continue

            elif node["type"] == "CHOICE":
                seq = [-32753, 1, 2, 3]
                self.opcodes.extend(seq)
                current_offset += len(seq) * 2

            elif node["type"] == "CUSTOM":
                seq = node["codes"]
                if len(seq) > 0 and seq[0] == -16:
                    speaker_offsets.append(current_offset)
                self.opcodes.extend(seq)
                current_offset += len(seq) * 2

            elif node["type"] in ["DIALOGUE", "TEXT_BLOCK"]:
                seq = []
                if node["type"] == "DIALOGUE":
                    speaker_offsets.append(current_offset)
                    seq.extend([-16, node["speaker_id"]])

                ASCII_FALLBACK = {
                    ".": 4, ",": 3, "?": 8, "!": 9,
                    ":": 6, ";": 7, "'": 12, "-": 27, '"': 39,
                    "(": 41, ")": 42,
                }

                text = node["text"]
                i = 0
                while i < len(text):
                    if text[i : i + 2] == "\\p":
                        seq.extend([-2, -5])
                        i += 2
                    elif text[i : i + 2] == "\\i":
                        seq.extend([-2, -3])
                        i += 2
                    elif text[i : i + 2] == "\\n":
                        seq.append(-2)
                        i += 2
                    elif text[i : i + 2] == "\\c":
                        seq.append(-5)
                        i += 2
                    elif text[i : i + 4] == "<-1>":
                        seq.append(-1)
                        i += 4
                        continue
                    elif text[i] == "<":
                        end = text.find(">", i)
                        if end != -1:
                            tag_content = text[i + 1 : end]
                            try:
                                parts = [int(n.strip()) for n in tag_content.split(",")]
                                for p in parts:
                                    if p == -16:
                                        speaker_offsets.append(current_offset + len(seq) * 2)
                                    seq.append(p)
                                i = end + 1
                                continue
                            except ValueError:
                                pass
                        seq.append(CHAR_TO_ID.get(text[i], 0))
                        i += 1
                    elif text[i] in ASCII_FALLBACK:
                        seq.append(ASCII_FALLBACK[text[i]])
                        i += 1
                    else:
                        seq.append(CHAR_TO_ID.get(text[i], 0))
                        i += 1

                self.opcodes.extend(seq)
                current_offset += len(seq) * 2

        struct.pack_into("<I", binary, 0x80, 0x10)
        struct.pack_into("<I", binary, 0x84, len(speaker_offsets))

        mc_offset = 0x90 + (len(speaker_offsets) * 4)
        mc_offset = (mc_offset + 15) & ~15
        struct.pack_into("<I", binary, 0x88, mc_offset - 0x80)
        struct.pack_into("<I", binary, 0x8C, mc_count)

        for i in range(0x90, self.scene_base):
            if i < len(binary):
                binary[i] = 0

        ptr_offset = 0x90
        for offset in speaker_offsets:
            struct.pack_into("<I", binary, ptr_offset, offset - self.scene_base)
            ptr_offset += 4

        ptr_offset = mc_offset
        for mc_index in range(mc_count):
            if mc_index in mc_tables:
                mc_id = mc_tables[mc_index]["id"]
                opts = mc_tables[mc_index]["opts"]
            else:
                mc_id = 0
                opts = {}

            struct.pack_into("<I", binary, ptr_offset, mc_id)

            for opt_id in range(7):
                opt_val = opts.get(opt_id, 0)
                struct.pack_into("<I", binary, ptr_offset + 4 + (opt_id * 4), opt_val)

            ptr_offset += 32

        for op in self.opcodes:
            binary.extend(struct.pack("<h", op))

        return bytes(binary)

    def compile_script(self, node_list, output_file="custom_scene.obj", voice_base=None):
        binary = self.compile_bytes(node_list, voice_base=voice_base)
        with open(output_file, "wb") as f:
            f.write(binary)
        return binary


# ==========================================
# TAB 1: SC SCRIPT EDITING
# ==========================================
class SCScriptTab(tk.Frame):
    def __init__(self, parent, root):
        super().__init__(parent)
        self.root = root
        self.nodes = []
        self.original_header = None
        self.find_win = None
        self.last_find_query = ""
        self.afs_archive = None
        self.afs_entry_idx = None
        self.is_custom_script = False
        self.current_source_name = None
        self.dirty = False
        self._loading_script = False

        top_frame = tk.Frame(self)
        top_frame.pack(pady=5)
        tk.Button(top_frame, text="Load Base Template", command=self.load_template, bg="lightgreen").pack(side=tk.LEFT, padx=5)
        tk.Button(top_frame, text="Import .OBJ", command=self.import_obj, bg="lightyellow").pack(side=tk.LEFT, padx=5)
        tk.Button(top_frame, text="Import .AFS", command=self.import_afs, bg="lightsteelblue").pack(side=tk.LEFT, padx=5)

        # Collapsible AFS file selector bar (shown only when an .AFS archive is loaded)
        self.afs_frame = tk.Frame(self, relief=tk.GROOVE, borderwidth=1, padx=8, pady=4, bg="#eef4fb")
        self.lbl_afs_name = tk.Label(self.afs_frame, text="", font=("Segoe UI", 9, "bold"), fg="navy", bg="#eef4fb")
        self.lbl_afs_name.pack(side=tk.LEFT, padx=(0, 10))
        tk.Label(self.afs_frame, text="Script File:", bg="#eef4fb").pack(side=tk.LEFT, padx=(0, 4))
        self.cbo_afs_files = ttk.Combobox(self.afs_frame, state="readonly", width=40)
        self.cbo_afs_files.pack(side=tk.LEFT, padx=(0, 8))
        self.cbo_afs_files.bind("<<ComboboxSelected>>", self._on_afs_file_selected)
        tk.Button(self.afs_frame, text="Close AFS", command=self.close_afs, bg="#f5dcdc").pack(side=tk.LEFT)

        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        self.voice_presets = list(DEFAULT_VOICE_PRESETS)

        self.voice_frame = tk.Frame(self)
        voice_frame = self.voice_frame
        voice_frame.pack(pady=(2, 4))
        tk.Label(voice_frame, text="Voice Section:").pack(side=tk.LEFT, padx=(0, 4))
        self.cbo_voice = ttk.Combobox(voice_frame, state="readonly", width=30)
        self.cbo_voice.pack(side=tk.LEFT, padx=4)
        self.cbo_voice.bind("<<ComboboxSelected>>", self._on_voice_preset_selected)

        tk.Label(voice_frame, text="Base ID:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_voice_base = tk.Entry(voice_frame, width=8, justify="center")
        self.ent_voice_base.pack(side=tk.LEFT, padx=2)
        self.ent_voice_base.bind("<KeyRelease>", self._on_voice_entry_edit)
        tk.Label(voice_frame, text="+ Offset:").pack(side=tk.LEFT, padx=(6, 2))
        self.ent_voice_offset = tk.Entry(voice_frame, width=6, justify="center")
        self.ent_voice_offset.insert(0, "0")
        self.ent_voice_offset.pack(side=tk.LEFT, padx=2)
        self.ent_voice_offset.bind("<KeyRelease>", lambda e: self._mark_dirty())

        tk.Button(voice_frame, text="Scan SC.AFS...", command=self.scan_sc_afs_voices, bg="lavender").pack(side=tk.LEFT, padx=6)
        self.lbl_voice_loaded = tk.Label(voice_frame, text="Imported: None", fg="gray40")
        self.lbl_voice_loaded.pack(side=tk.LEFT, padx=(6, 0))

        self._load_saved_voice_presets()

        list_frame = tk.Frame(self)
        list_frame.pack(pady=8, padx=8, fill=tk.BOTH, expand=True)
        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.listbox = tk.Listbox(list_frame, width=105, yscrollcommand=scrollbar.set, exportselection=False)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.config(command=self.listbox.yview)
        self.listbox.bind("<Double-1>", self.edit_node)
        self.listbox.bind("<Button-3>", self.show_context_menu)
        self._hover_delay_ms = 250  # 1.5 seconds (adjust to taste)
        self._hover_after_id = None
        self._hover_idx = None
        self._hover_pos = (0, 0)
        self._hover_tip = None

        self.listbox.bind("<Motion>", self._on_listbox_motion)
        self.listbox.bind("<Leave>", self._hide_hover_tooltip)
        self.listbox.bind("<ButtonPress>", self._hide_hover_tooltip)
        self.listbox.bind("<MouseWheel>", self._hide_hover_tooltip)
        self._build_context_menu()

        manage_frame = tk.Frame(self)
        manage_frame.pack(pady=5)
        tk.Button(manage_frame, text="Move Up", command=self.move_up).pack(side=tk.LEFT, padx=5)
        tk.Button(manage_frame, text="Move Down", command=self.move_down).pack(side=tk.LEFT, padx=5)
        tk.Button(manage_frame, text="Delete Node", command=self.delete_node, bg="lightcoral").pack(side=tk.LEFT, padx=5)

        btn_frame = tk.Frame(self)
        btn_frame.pack(pady=5)
        tk.Button(btn_frame, text="Add Text Block", command=self.add_text_block, bg="lightcyan").pack(side=tk.LEFT, padx=3)
        tk.Button(btn_frame, text="Add Game Command", command=self.open_command_builder, bg="wheat").pack(side=tk.LEFT, padx=3)
        tk.Button(btn_frame, text="Add MC Anchor", command=self.add_mc_anchor, bg="thistle").pack(side=tk.LEFT, padx=3)
        tk.Button(btn_frame, text="Add Jump Anchor", command=self.add_jump_anchor).pack(side=tk.LEFT, padx=3)
        tk.Button(btn_frame, text="Jump to Speaker ID", command=self.jump_to_dialogue_id, bg="moccasin").pack(side=tk.LEFT, padx=3)
        tk.Button(btn_frame, text="Find Command", command=self.open_find_dialog, bg="palegreen").pack(side=tk.LEFT, padx=3)

        tk.Button(self, text="Compile .OBJ", command=self.compile, bg="lightblue").pack(pady=10)

    def _format_custom_display(self, codes):
        if not codes:
            return "[RAW] []"
        opcode = codes[0]
        args = codes[1:]

        formatted_args = []
        for idx, arg in enumerate(args):
            if opcode in (-33, -34) and idx >= 2 and (idx - 2) % 4 == 0:
                op_map = {2: "=="}
                formatted_args.append(op_map.get(arg, f"Op_{arg}"))
            elif arg <= -32000:
                hex_val = f"0x{arg & 0xFFFF:04X}"
                flag_id = arg & 0x7FFF
                formatted_args.append(f"Flag_{flag_id} ({hex_val})")
            elif arg <= -10000:
                hex_val = f"0x{arg & 0xFFFF:04X}"
                temp_id = arg & 0x0FFF
                formatted_args.append(f"TempFlag_{temp_id} ({hex_val})")
            else:
                formatted_args.append(str(arg))

        args_str = "[" + ", ".join(formatted_args) + "]"

        if opcode <= -32753:
            return f"[FLAG/CHOICE BRANCH] {opcode}"
        elif opcode in KNOWN_CODES:
            name, _ = KNOWN_CODES[opcode]
            return f"[{name}] Args: {args_str}"
        elif opcode in GRAPHICS_CODES:
            name = GRAPHICS_CODES[opcode]
            return f"[{name}] Args: {args_str}"
        else:
            return f"[RAW] {codes}"

    def _load_saved_voice_presets(self):
        self.voice_presets = list(DEFAULT_VOICE_PRESETS)
        cfg_path = os.path.join(self.base_dir, VOICE_SECTIONS_FILE)
        if os.path.exists(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                for entry in saved:
                    self.voice_presets.append((entry["label"], entry["value"]))
            except Exception:
                pass
        self.voice_presets.append(("Custom Base ID", "CUSTOM"))
        self.cbo_voice["values"] = [lbl for lbl, _ in self.voice_presets]
        self.cbo_voice.current(0)  # Defaults to Base 279
        self._on_voice_preset_selected()

    def _mark_dirty(self):
        if not self._loading_script and self.nodes:
            self.dirty = True

    def _on_voice_preset_selected(self, event=None):
        idx = self.cbo_voice.current()
        if idx < 0 or idx >= len(self.voice_presets):
            return
        if event is not None:
            self._mark_dirty()
        _, val = self.voice_presets[idx]
        self.ent_voice_base.config(state=tk.NORMAL)
        if val is None:
            self.ent_voice_base.delete(0, tk.END)
            self.ent_voice_base.insert(0, "Keep")
        elif val == "DISABLED":
            self.ent_voice_base.delete(0, tk.END)
            self.ent_voice_base.insert(0, "OFF")
        elif isinstance(val, int):
            self.ent_voice_base.delete(0, tk.END)
            self.ent_voice_base.insert(0, str(val))
        elif val == "CUSTOM":
            if self.ent_voice_base.get().strip() in ("Keep", "OFF", ""):
                self.ent_voice_base.delete(0, tk.END)
                self.ent_voice_base.insert(0, "279")

    def _on_voice_entry_edit(self, event=None):
        txt = self.ent_voice_base.get().strip()
        if txt not in ("Keep", "OFF"):
            # Automatically switch dropdown to "Custom Base ID" when user types a number
            self.cbo_voice.current(len(self.voice_presets) - 1)
        self._mark_dirty()

    def _get_selected_voice_base(self):
        idx = self.cbo_voice.current()
        if idx < 0 or idx >= len(self.voice_presets):
            return None
        _, val = self.voice_presets[idx]

        offset_txt = self.ent_voice_offset.get().strip() if hasattr(self, "ent_voice_offset") else "0"
        offset = int(offset_txt, 0) if offset_txt else 0

        if val is None:
            txt = self.ent_voice_base.get().strip()
            if txt.lower() not in ("", "keep"):
                base = int(txt, 0) + offset
            elif offset != 0:
                if not self.original_header or self.original_header[0x00:0x10] == VOICE_DISABLED_SENTINEL:
                    raise ValueError("Cannot apply + Offset to an imported header without a numeric base.")
                base = struct.unpack_from("<H", self.original_header, 0)[0] + offset
            else:
                return None
        elif val == "DISABLED":
            return "DISABLED"
        elif isinstance(val, int):
            base = val + offset
        else:
            txt = self.ent_voice_base.get().strip()
            if txt.upper() in ("OFF", "DISABLED"):
                return "DISABLED"
            base = int(txt, 0) + offset

        if not (0 <= base <= 4165):
            raise ValueError(f"Computed Voice Base ({base}) must be between 0 and 4165.")
        return base

    def scan_sc_afs_voices(self):
        afs_path = filedialog.askopenfilename(
            title="Select DATA/SC.AFS to read Chapter Voice Bases",
            filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")],
            parent=self.root,
        )
        if not afs_path:
            return
        try:
            with open(afs_path, "rb") as f:
                if f.read(4) != b"AFS\x00":
                    raise ValueError("Selected file is not a valid AFS archive.")
                file_count, = struct.unpack("<I", f.read(4))
                entries = [struct.unpack("<II", f.read(8)) for _ in range(file_count)]

                scanned = []
                for i, (off, sz) in enumerate(entries):
                    if sz < 16:
                        continue
                    f.seek(off)
                    hdr = f.read(16)
                    if hdr == VOICE_DISABLED_SENTINEL:
                        scanned.append({"label": f"Chapter {i + 1} (Disabled)", "value": "DISABLED"})
                    else:
                        base_val = struct.unpack_from("<H", hdr, 0)[0]
                        scanned.append({"label": f"Chapter {i + 1} (Base {base_val} / 0x{base_val:04X})", "value": base_val})

            cfg_path = os.path.join(self.base_dir, VOICE_SECTIONS_FILE)
            with open(cfg_path, "w", encoding="utf-8") as out:
                json.dump(scanned, out, indent=2)

            self._load_saved_voice_presets()
            summary = "\n".join(f"• {e['label']}" for e in scanned)
            messagebox.showinfo(
                "Voice Sections Loaded",
                f"Loaded {len(scanned)} chapter voice bases from SC.AFS and saved to {VOICE_SECTIONS_FILE}:\n\n{summary}",
                parent=self.root,
            )
        except Exception as e:
            messagebox.showerror("Scan Error", str(e), parent=self.root)

    def _decode_shorts_to_nodes(self, shorts):
        i = 0
        text_buffer = []

        def flush_text():
            if text_buffer:
                preview = ""
                idx = 0
                while idx < len(text_buffer):
                    v = text_buffer[idx]
                    if v == -2 and idx + 1 < len(text_buffer) and text_buffer[idx + 1] == -5:
                        preview += "\\p"; idx += 2
                    elif v == -2 and idx + 1 < len(text_buffer) and text_buffer[idx + 1] == -3:
                        preview += "\\i"; idx += 2
                    elif v == -2:
                        preview += "\\n"; idx += 1
                    elif v == -5:
                        preview += "\\c"; idx += 1
                    elif v == -1:
                        preview += "<-1>"; idx += 1
                    elif v in ID_TO_CHAR:
                        preview += ID_TO_CHAR[v]; idx += 1
                    else:
                        preview += f"<{v}>"; idx += 1

                self.nodes.append({"type": "TEXT_BLOCK", "text": preview, "display": f"[TEXT] {preview}"})
                text_buffer.clear()

        while i < len(shorts):
            if hasattr(self, "mc_targets") and i in self.mc_targets:
                flush_text()
                for mc_info in self.mc_targets[i]:
                    m_idx, opt_idx, mc_id_val = mc_info
                    hex_str = format(mc_id_val, "02X")
                    self.nodes.append({
                        "type": "MC_ANCHOR",
                        "mc_block": m_idx,
                        "mc_opt": opt_idx,
                        "mc_id_val": mc_id_val,
                        "display": f"=== [MC ANCHOR - Menu {m_idx}, Opt {opt_idx} | ID: 0x{hex_str}] ===",
                    })
                del self.mc_targets[i]

            if hasattr(self, "jump_targets") and i in self.jump_targets:
                flush_text()
                for ptr_idx in self.jump_targets[i]:
                    self.nodes.append({
                        "type": "JUMP_TARGET",
                        "ptr_index": ptr_idx,
                        "display": f"=== [SCENE JUMP ANCHOR {ptr_idx + 1}] ===",
                    })
                del self.jump_targets[i]

            val = shorts[i]

            if val <= -32753:
                flush_text()
                self.nodes.append({"type": "CUSTOM", "codes": [val], "display": f"[FLAG/CHOICE BRANCH] {val}"})
                i += 1
                continue

            if val in (-33, -34, -103, -135):
                flush_text()
                code_chunk = [val]
                step = 1
                while i + step < len(shorts):
                    arg_val = shorts[i + step]
                    code_chunk.append(arg_val)
                    step += 1
                    if arg_val == -1:
                        break
                self.nodes.append({"type": "CUSTOM", "codes": code_chunk, "display": self._format_custom_display(code_chunk)})
                i += step
                continue

            if val in GRAPHICS_CODES:
                flush_text()
                name = GRAPHICS_CODES[val]
                args = []
                offset = 1
                while i + offset < len(shorts):
                    next_val = shorts[i + offset]
                    if next_val in KNOWN_CODES or next_val in GRAPHICS_CODES or next_val <= -32753 or next_val in [-2, -5]:
                        break
                    args.append(next_val)
                    offset += 1
                self.nodes.append({"type": "CUSTOM", "codes": [val] + args, "display": f"[{name}] Args: {args}"})
                i += offset
                continue

            if val in KNOWN_CODES:
                flush_text()
                name, arg_count = KNOWN_CODES[val]
                code_chunk = [val]
                for step in range(arg_count):
                    if i + 1 + step < len(shorts):
                        code_chunk.append(shorts[i + 1 + step])
                self.nodes.append({"type": "CUSTOM", "codes": code_chunk, "display": self._format_custom_display(code_chunk)})
                i += 1 + arg_count
            else:
                text_buffer.append(val)
                i += 1

        flush_text()
        self.refresh_listbox()

    def refresh_listbox(self, index_to_select=None):
        current_scroll = self.listbox.yview()
        self.listbox.delete(0, tk.END)
        for node in self.nodes:
            self.listbox.insert(tk.END, node.get("display", f"[{node['type']}]"))

        self.listbox.yview_moveto(current_scroll[0])
        if index_to_select is not None:
            self.listbox.selection_set(index_to_select)
            self.listbox.activate(index_to_select)

    def _on_listbox_motion(self, event):
        if not self.nodes:
            self._hide_hover_tooltip()
            return

        idx = self.listbox.nearest(event.y)
        bbox = self.listbox.bbox(idx)
        # Ignore empty space below the last row
        if not bbox or not (bbox[1] <= event.y <= bbox[1] + bbox[3]):
            self._hide_hover_tooltip()
            return

        self._hover_pos = (event.x_root, event.y_root)

        # Staying on the same row: keep any pending timer or active tooltip
        if idx == self._hover_idx:
            return

        self._hide_hover_tooltip()

        if 0 <= idx < len(self.nodes):
            node = self.nodes[idx]
            if node["type"] == "CUSTOM" and node.get("codes"):
                desc = OPCODE_DESC.get(node["codes"][0], "").strip()
                if desc:
                    self._hover_idx = idx
                    self._hover_after_id = self.after(
                        self._hover_delay_ms,
                        lambda i=idx: self._show_hover_tooltip(i),
                    )

    def _show_hover_tooltip(self, idx):
        self._hover_after_id = None
        if idx != self._hover_idx or not (0 <= idx < len(self.nodes)):
            return

        node = self.nodes[idx]
        if node["type"] != "CUSTOM" or not node.get("codes"):
            return

        opcode = node["codes"][0]
        desc = OPCODE_DESC.get(opcode, "").strip()
        if not desc:
            return

        is_warning = "WARNING" in desc.upper()
        bg_color = "#FFF2F2" if is_warning else "#FFFFE0"
        fg_color = "#B00020" if is_warning else "#222222"

        tip = tk.Toplevel(self.root)
        tip.wm_overrideredirect(True)
        tip.wm_attributes("-topmost", True)
        x, y = self._hover_pos
        tip.wm_geometry(f"+{x + 16}+{y + 18}")

        lbl = tk.Label(
            tip,
            text=desc,
            justify=tk.LEFT,
            bg=bg_color,
            fg=fg_color,
            relief=tk.SOLID,
            borderwidth=1,
            padx=8,
            pady=5,
            wraplength=380,
        )
        lbl.pack()
        self._hover_tip = tip

    def _hide_hover_tooltip(self, event=None):
        if self._hover_after_id is not None:
            self.after_cancel(self._hover_after_id)
            self._hover_after_id = None
        if self._hover_tip is not None:
            self._hover_tip.destroy()
            self._hover_tip = None
        self._hover_idx = None

    def move_up(self):
        selection = self.listbox.curselection()
        if not selection or selection[0] == 0:
            return
        idx = selection[0]
        self.nodes[idx], self.nodes[idx - 1] = self.nodes[idx - 1], self.nodes[idx]
        self._mark_dirty()
        self.refresh_listbox(idx - 1)

    def move_down(self):
        selection = self.listbox.curselection()
        if not selection or selection[0] == len(self.nodes) - 1:
            return
        idx = selection[0]
        self.nodes[idx], self.nodes[idx + 1] = self.nodes[idx + 1], self.nodes[idx]
        self._mark_dirty()
        self.refresh_listbox(idx + 1)

    def delete_node(self):
        selection = self.listbox.curselection()
        if not selection:
            return
        idx = selection[0]
        del self.nodes[idx]
        self._mark_dirty()
        next_idx = min(idx, len(self.nodes) - 1)
        self.refresh_listbox(next_idx if self.nodes else None)

    def _build_context_menu(self):
        self.context_menu = tk.Menu(self, tearoff=0)

        above_menu = tk.Menu(self.context_menu, tearoff=0)
        above_menu.add_command(label="Text Block", command=lambda: self._insert_above(self.add_text_block))
        above_menu.add_command(label="Game Command...", command=lambda: self._insert_above(self.open_command_builder))
        above_menu.add_command(label="Jump Anchor...", command=lambda: self._insert_above(self.add_jump_anchor))
        above_menu.add_command(label="MC Anchor...", command=lambda: self._insert_above(self.add_mc_anchor))
        self.context_menu.add_cascade(label="Insert Above", menu=above_menu)

        below_menu = tk.Menu(self.context_menu, tearoff=0)
        below_menu.add_command(label="Text Block", command=self.add_text_block)
        below_menu.add_command(label="Game Command...", command=self.open_command_builder)
        below_menu.add_command(label="Jump Anchor...", command=self.add_jump_anchor)
        below_menu.add_command(label="MC Anchor...", command=self.add_mc_anchor)
        self.context_menu.add_cascade(label="Insert Below", menu=below_menu)

        self.context_menu.add_separator()
        self.context_menu.add_command(label="Duplicate Node", command=self.duplicate_node)
        self.context_menu.add_command(label="Edit Node", command=lambda: self.edit_node(None))
        self.context_menu.add_command(label="Delete Node", command=self.delete_node)

    def show_context_menu(self, event):
        if self.nodes:
            idx = self.listbox.nearest(event.y)
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(idx)
            self.listbox.activate(idx)
        self.context_menu.tk_popup(event.x_root, event.y_root)

    def _insert_above(self, insert_func):
        selection = self.listbox.curselection()
        if not selection:
            insert_func()
            return
        idx = selection[0]
        if idx > 0:
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(idx - 1)
            insert_func()
        else:
            old_len = len(self.nodes)
            insert_func()
            added = len(self.nodes) - old_len
            if added > 0:
                new_items = self.nodes[1 : 1 + added]
                del self.nodes[1 : 1 + added]
                for item in reversed(new_items):
                    self.nodes.insert(0, item)
                self.refresh_listbox(0)

    def duplicate_node(self):
        selection = self.listbox.curselection()
        if not selection:
            return
        idx = selection[0]
        new_node = dict(self.nodes[idx])
        if "codes" in new_node:
            new_node["codes"] = list(new_node["codes"])
        self.nodes.insert(idx + 1, new_node)
        self._mark_dirty()
        self.refresh_listbox(idx + 1)

    def edit_node(self, event):
        selection = self.listbox.curselection()
        if not selection:
            return
        idx = selection[0]
        node = self.nodes[idx]

        edit_win = tk.Toplevel(self.root)
        edit_win.title("Edit Node")
        edit_win.transient(self.root)
        edit_win.grab_set()
        edit_win.focus_force()

        if node["type"] == "JUMP_TARGET":
            edit_win.geometry("300x120")
            tk.Label(edit_win, text="Jump Pointer Index:").pack(pady=5)
            entry = tk.Entry(edit_win)
            entry.insert(0, str(node["ptr_index"]))
            entry.pack(pady=5)

            def save_jump():
                try:
                    new_idx = int(entry.get())
                    self.nodes[idx]["ptr_index"] = new_idx
                    self.nodes[idx]["display"] = f"=== [SCENE JUMP ANCHOR {new_idx}] ==="
                    self._mark_dirty()
                    self.refresh_listbox(idx)
                    edit_win.destroy()
                except ValueError:
                    messagebox.showerror("Error", "Must be an integer.", parent=edit_win)

            tk.Button(edit_win, text="Save", command=save_jump).pack(pady=5)

        elif node["type"] == "MC_ANCHOR":
            edit_win.geometry("300x220")
            tk.Label(edit_win, text="Menu Block Index (e.g. 0, 1):").pack(pady=2)
            ent_block = tk.Entry(edit_win)
            ent_block.insert(0, str(node["mc_block"]))
            ent_block.pack()

            tk.Label(edit_win, text="Option Index (0 to 6):").pack(pady=2)
            ent_opt = tk.Entry(edit_win)
            ent_opt.insert(0, str(node["mc_opt"]))
            ent_opt.pack()

            tk.Label(edit_win, text="Menu ID in Hex (e.g. 0C, 04):").pack(pady=2)
            ent_id = tk.Entry(edit_win)
            ent_id.insert(0, format(node["mc_id_val"], "X"))
            ent_id.pack()

            def save_mc():
                try:
                    b_idx = int(ent_block.get().strip())
                    o_idx = int(ent_opt.get().strip())
                    id_val = int(ent_id.get().strip(), 16)

                    self.nodes[idx]["mc_block"] = b_idx
                    self.nodes[idx]["mc_opt"] = o_idx
                    self.nodes[idx]["mc_id_val"] = id_val
                    hex_str = format(id_val, "02X")
                    self.nodes[idx]["display"] = f"=== [MC ANCHOR - Menu {b_idx}, Opt {o_idx} | ID: 0x{hex_str}] ==="
                    self._mark_dirty()
                    self.refresh_listbox(idx)
                    edit_win.destroy()
                except ValueError:
                    messagebox.showerror(
                        "Error",
                        "Invalid syntax. Ensure Block/Opt are numbers and ID is valid Hex (e.g. 0C).",
                        parent=edit_win,
                    )

            tk.Button(edit_win, text="Save", command=save_mc).pack(pady=5)

        elif node["type"] == "CUSTOM":
            edit_win.geometry("450x150")
            tk.Label(edit_win, text="Edit Raw Integers (comma separated):").pack(pady=5)
            entry = tk.Entry(edit_win, width=60)
            formatted_codes = [
                f"0x{c & 0xFFFF:04X}" if c <= -10000 else str(c)
                for c in node["codes"]
            ]
            entry.insert(0, ", ".join(formatted_codes))
            entry.pack(pady=5)

            def save_custom():
                try:
                    new_codes = []
                    for x in entry.get().split(","):
                        val = int(x.strip(), 0)
                        if val > 32767:
                            val -= 65536
                        new_codes.append(val)
                    self.nodes[idx]["codes"] = new_codes
                    self.nodes[idx]["display"] = self._format_custom_display(new_codes)
                    self._mark_dirty()
                    self.refresh_listbox(idx)
                    edit_win.destroy()
                except ValueError:
                    messagebox.showerror("Syntax Error", "Must be comma-separated integers or hex (e.g. 0x8003).", parent=edit_win)

            tk.Button(edit_win, text="Save", command=save_custom).pack(pady=5)

        elif node["type"] in ["DIALOGUE", "TEXT_BLOCK"]:
            edit_win.geometry("500x320")

            if node["type"] == "DIALOGUE":
                tk.Label(edit_win, text="Speaker ID:").pack()
                speaker_entry = tk.Entry(edit_win)
                speaker_entry.insert(0, str(node["speaker_id"]))
                speaker_entry.pack()

            tk.Label(edit_win, text="Text String (Use \\n, \\p, \\i, \\c, and <-1>):").pack(pady=5)

            text_entry = tk.Text(edit_win, width=60, height=8, wrap=tk.WORD)
            text_entry.insert("1.0", node["text"])
            text_entry.pack(pady=5, padx=10)

            char_count_label = tk.Label(edit_win, text="Visual Characters Selected: 0 / 22", fg="blue")
            char_count_label.pack(pady=2)

            def update_count(event=None):
                try:
                    selected_text = text_entry.get(tk.SEL_FIRST, tk.SEL_LAST)
                    visual_text = re.sub(r"(<[^>]+>|\\n|\\p|\\i|\\c)", "", selected_text)
                    count = len(visual_text)

                    id_info = ""
                    if len(selected_text) == 1:
                        char_id = CHAR_TO_ID.get(selected_text, None)
                        if char_id is not None:
                            id_info = f"  |  LT.bin ID: {char_id}"
                        else:
                            id_info = "  |  LT.bin ID: Custom/Unknown"

                    if count > 22:
                        char_count_label.config(text=f"Visual Characters Selected: {count} / 22{id_info}", fg="red")
                    else:
                        char_count_label.config(text=f"Visual Characters Selected: {count} / 22{id_info}", fg="blue")
                except tk.TclError:
                    char_count_label.config(text="Visual Characters Selected: 0 / 22", fg="blue")

            text_entry.bind("<<Selection>>", update_count)
            text_entry.bind("<KeyRelease>", update_count)
            text_entry.bind("<ButtonRelease>", update_count)

            def save_text():
                try:
                    updated_text = text_entry.get("1.0", tk.END).strip("\n")

                    if node["type"] == "DIALOGUE":
                        self.nodes[idx]["speaker_id"] = int(speaker_entry.get())
                        self.nodes[idx]["text"] = updated_text
                        self.nodes[idx]["display"] = f"Dialogue [Speaker {self.nodes[idx]['speaker_id']}]: {updated_text}"
                    else:
                        self.nodes[idx]["text"] = updated_text
                        self.nodes[idx]["display"] = f"[TEXT] {updated_text}"

                    self._mark_dirty()
                    self.refresh_listbox(idx)
                    edit_win.destroy()
                except ValueError:
                    messagebox.showerror("Error", "Check your syntax.", parent=edit_win)

            tk.Button(edit_win, text="Save", command=save_text).pack(pady=5)

        else:
            edit_win.geometry("400x150")
            tk.Label(edit_win, text="This node type has no editable parameters yet.").pack(pady=20)

    def open_command_builder(self):
        cmd_win = tk.Toplevel(self.root)
        cmd_win.title("Add Game Command")
        cmd_win.geometry("460x350")
        cmd_win.transient(self.root)
        cmd_win.grab_set()
        cmd_win.focus_force()

        tk.Label(cmd_win, text="Select Engine Command:").pack(pady=(8, 4))

        cmd_combo = ttk.Combobox(cmd_win, values=list(UI_COMMAND_MAP.keys()), width=44, state="readonly")
        cmd_combo.pack(pady=4)
        cmd_combo.set(list(UI_COMMAND_MAP.keys())[0])

        desc_frame = tk.LabelFrame(cmd_win, text="Command Description", padx=8, pady=6)
        desc_frame.pack(fill=tk.BOTH, expand=True, padx=14, pady=(8, 6))

        desc_label = tk.Label(
            desc_frame,
            text="",
            justify=tk.LEFT,
            anchor="nw",
            wraplength=405,
            fg="#333333",
        )
        desc_label.pack(fill=tk.BOTH, expand=True)

        tk.Label(cmd_win, text="Arguments (comma separated integers):").pack(pady=(4, 2))
        arg_entry = tk.Entry(cmd_win, width=47)
        arg_entry.pack(pady=4)

        def update_default_args(event):
            selected = cmd_combo.get()
            if selected in UI_COMMAND_MAP:
                _, def_args = UI_COMMAND_MAP[selected]
                arg_entry.delete(0, tk.END)
                formatted_defs = [
                    f"0x{a & 0xFFFF:04X}" if a <= -32000 else str(a)
                    for a in def_args
                ]
                arg_entry.insert(0, ", ".join(formatted_defs))

                desc_text = UI_COMMAND_DESC.get(selected, "").strip()
                if not desc_text:
                    desc_label.config(text="No description available for this command.", fg="gray")
                elif "WARNING" in desc_text.upper():
                    desc_label.config(text=desc_text, fg="#B00020")
                else:
                    desc_label.config(text=desc_text, fg="#222222")

        cmd_combo.bind("<<ComboboxSelected>>", update_default_args)
        update_default_args(None)

        def insert_command():
            selected = cmd_combo.get()
            if not selected:
                return
            opcode_val, _ = UI_COMMAND_MAP[selected]

            try:
                args = []
                for x in arg_entry.get().split(","):
                    if x.strip():
                        val = int(x.strip(), 0)
                        if val > 32767:
                            val -= 65536
                        args.append(val)

                full_codes = [opcode_val] + args
                new_node = {
                    "type": "CUSTOM",
                    "codes": full_codes,
                    "display": self._format_custom_display(full_codes),
                }

                selection = self.listbox.curselection()
                if selection:
                    idx = selection[0] + 1
                    self.nodes.insert(idx, new_node)
                    self._mark_dirty()
                    self.refresh_listbox(idx)
                else:
                    self.nodes.append(new_node)
                    self._mark_dirty()
                    self.refresh_listbox(len(self.nodes) - 1)

                cmd_win.destroy()
            except ValueError:
                messagebox.showerror("Error", "Arguments must be integers or hex.", parent=cmd_win)

        tk.Button(cmd_win, text="Add to Script", command=insert_command, bg="lightblue").pack(pady=(6, 10))
        self.root.wait_window(cmd_win)

    def jump_to_dialogue_id(self):
        target_id = simpledialog.askinteger("Jump to Speaker ID", "Enter Speaker ID to find:", parent=self.root)
        if target_id is None:
            return

        found_idx = -1
        for idx, node in enumerate(self.nodes):
            if node["type"] == "DIALOGUE" and node.get("speaker_id") == target_id:
                found_idx = idx
                break
            elif node["type"] == "CUSTOM" and len(node["codes"]) >= 2 and node["codes"][0] == -16 and node["codes"][1] == target_id:
                found_idx = idx
                break

        if found_idx != -1:
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(found_idx)
            self.listbox.activate(found_idx)
            self.listbox.see(found_idx)
        else:
            messagebox.showinfo("Not Found", f"No dialogue block found with Speaker ID {target_id}.", parent=self.root)

    def _get_matching_indices(self, query):
        query = query.strip()
        if not query:
            return []

        if query in UI_COMMAND_MAP:
            target_opcode, _ = UI_COMMAND_MAP[query]
            return [
                idx for idx, node in enumerate(self.nodes)
                if node["type"] == "CUSTOM" and node.get("codes") and node["codes"][0] == target_opcode
            ]

        query_lower = query.lower()
        try:
            num_query = int(query, 0)
        except ValueError:
            num_query = None

        matches = []
        for idx, node in enumerate(self.nodes):
            display_text = node.get("display", "")
            if query_lower in display_text.lower():
                matches.append(idx)
            elif num_query is not None and node["type"] == "CUSTOM" and num_query in node.get("codes", []):
                matches.append(idx)
        return matches

    def _select_node_index(self, idx):
        self.listbox.selection_clear(0, tk.END)
        self.listbox.selection_set(idx)
        self.listbox.activate(idx)
        self.listbox.see(idx)

    def find_step(self, direction=1, query=None):
        if query is None:
            query = self.last_find_query
        if not query.strip():
            return None

        self.last_find_query = query
        matches = self._get_matching_indices(query)
        if not matches:
            return (0, 0, False)

        selection = self.listbox.curselection()
        current_idx = selection[0] if selection else -1
        wrapped = False

        if direction >= 0:
            next_matches = [m for m in matches if m > current_idx]
            if next_matches:
                target = next_matches[0]
            else:
                target = matches[0]
                wrapped = True
        else:
            prev_matches = [m for m in matches if m < current_idx]
            if prev_matches:
                target = prev_matches[-1]
            else:
                target = matches[-1]
                wrapped = True

        self._select_node_index(target)
        return (matches.index(target) + 1, len(matches), wrapped)

    def open_find_dialog(self):
        if self.find_win and self.find_win.winfo_exists():
            self.find_win.lift()
            return

        self.find_win = tk.Toplevel(self.root)
        self.find_win.title("Find Command")
        self.find_win.geometry("400x145")
        self.find_win.transient(self.root)

        tk.Label(self.find_win, text="Select a command or type any opcode / flag / text:").pack(pady=(8, 4))

        self.find_combo = ttk.Combobox(self.find_win, values=list(UI_COMMAND_MAP.keys()), width=42)
        self.find_combo.pack(pady=4)
        if self.last_find_query:
            self.find_combo.set(self.last_find_query)

        status_label = tk.Label(self.find_win, text="", fg="gray")
        status_label.pack(pady=2)

        def run_find(direction=1):
            query = self.find_combo.get()
            result = self.find_step(direction, query)
            if result is None:
                status_label.config(text="Enter or select a command first.", fg="red")
                return
            pos, total, wrapped = result
            if total == 0:
                status_label.config(text="No matches found.", fg="red")
            else:
                wrap_note = " (wrapped)" if wrapped else ""
                status_label.config(text=f"Match {pos} of {total}{wrap_note}", fg="blue")

        def update_preview(event=None):
            query = self.find_combo.get().strip()
            if not query:
                status_label.config(text="", fg="gray")
                return
            count = len(self._get_matching_indices(query))
            if count == 0:
                status_label.config(text="0 matches found.", fg="red")
            else:
                status_label.config(text=f"{count} match(es) in script.", fg="gray")

        btn_row = tk.Frame(self.find_win)
        btn_row.pack(pady=6)
        tk.Button(btn_row, text="Find Previous", command=lambda: run_find(-1), width=14).pack(side=tk.LEFT, padx=5)
        tk.Button(btn_row, text="Find Next", command=lambda: run_find(1), bg="lightblue", width=14).pack(side=tk.LEFT, padx=5)

        self.find_combo.bind("<<ComboboxSelected>>", update_preview)
        self.find_combo.bind("<KeyRelease>", update_preview)

    def _confirm_discard_changes(self, action_desc="switch files"):
        if not self.dirty:
            return True
        src = self.current_source_name or "the current script"
        return messagebox.askyesno(
            "Unsaved Changes",
            f"You have unsaved changes to {src}.\n\nDo you want to {action_desc} and discard those changes?",
            parent=self.root,
        )

    def _format_afs_dropdown_items(self):
        if not self.afs_archive:
            return []
        return [
            f"[{i:02d}] {ent['name']} ({format_file_size(ent['size'])})"
            for i, ent in enumerate(self.afs_archive.entries)
        ]

    def _refresh_afs_dropdown(self, select_idx=None):
        if not self.afs_archive:
            self.cbo_afs_files["values"] = []
            self.cbo_afs_files.set("")
            return
        afs_name = os.path.basename(self.afs_archive.path)
        count = len(self.afs_archive.entries)
        self.lbl_afs_name.config(text=f"AFS: {afs_name} ({count} file{'s' if count != 1 else ''})")
        items = self._format_afs_dropdown_items()
        self.cbo_afs_files["values"] = items
        if select_idx is not None and 0 <= select_idx < len(items):
            self.cbo_afs_files.current(select_idx)

    def _clear_afs_state(self):
        self.afs_archive = None
        self.afs_entry_idx = None
        self.is_custom_script = False
        self.cbo_afs_files["values"] = []
        self.cbo_afs_files.set("")
        self.afs_frame.pack_forget()

    def close_afs(self):
        if not self.afs_archive:
            return
        if not self._confirm_discard_changes("close the AFS archive"):
            return
        self._clear_afs_state()
        self.dirty = False

    def _load_obj_bytes(self, data, source_label):
        scene_base = 0x2880
        if len(data) <= scene_base + 4:
            raise ValueError(
                f"'{source_label}' is too small ({len(data):,} bytes) to be a valid SC.AFS script .OBJ."
            )

        inline_size = struct.unpack_from("<I", data, scene_base)[0]
        bytecode_start = scene_base + inline_size
        if inline_size < 4 or bytecode_start > len(data):
            raise ValueError(
                f"'{source_label}' does not have a valid SC.AFS script header "
                f"(inline table size: 0x{inline_size:X})."
            )

        self._loading_script = True
        try:
            self.original_header = bytearray(data[:bytecode_start])

            if data[0x00:0x10] == VOICE_DISABLED_SENTINEL:
                self.lbl_voice_loaded.config(text="Imported: Disabled", fg="firebrick")
            else:
                imp_base = struct.unpack_from("<H", data, 0)[0]
                self.lbl_voice_loaded.config(text=f"Imported: Base {imp_base} (0x{imp_base:04X})", fg="darkblue")
            self.cbo_voice.current(0)
            self._on_voice_preset_selected()
            self.ent_voice_offset.delete(0, tk.END)
            self.ent_voice_offset.insert(0, "0")

            self.jump_targets = {}
            self.mc_targets = {}

            mc_offset_rel = struct.unpack_from("<I", data, 0x88)[0]
            mc_offset_ptr = 0x80 + mc_offset_rel
            mc_block_count = struct.unpack_from("<I", data, 0x8C)[0]

            if mc_offset_ptr > 0x90 and mc_block_count > 0:
                current_mc = mc_offset_ptr
                for m in range(mc_block_count):
                    if current_mc + 4 > scene_base:
                        break

                    mc_id_val = struct.unpack_from("<I", data, current_mc)[0]

                    for opt in range(7):
                        opt_pos = current_mc + 4 + (opt * 4)
                        if opt_pos + 4 <= scene_base:
                            v_rel = struct.unpack_from("<I", data, opt_pos)[0]
                            if v_rel > 0:
                                idx_in_shorts = (scene_base + v_rel - bytecode_start) // 2
                                if idx_in_shorts not in self.mc_targets:
                                    self.mc_targets[idx_in_shorts] = []
                                self.mc_targets[idx_in_shorts].append((m, opt, mc_id_val))
                    current_mc += 32

            pointer_count = (inline_size - 4) // 4
            for ptr_idx in range(pointer_count):
                ptr_pos = scene_base + 4 + (ptr_idx * 4)
                ptr_val = struct.unpack_from("<i", data, ptr_pos)[0]
                if ptr_val > 0:
                    idx_in_shorts = (scene_base + ptr_val - bytecode_start) // 2
                    if idx_in_shorts not in self.jump_targets:
                        self.jump_targets[idx_in_shorts] = []
                    self.jump_targets[idx_in_shorts].append(ptr_idx)

            shorts = []
            for i in range(bytecode_start, len(data), 2):
                if i + 2 <= len(data):
                    shorts.append(struct.unpack_from("<h", data, i)[0])

            self.nodes.clear()
            self.listbox.delete(0, tk.END)
            self._decode_shorts_to_nodes(shorts)
            self.current_source_name = source_label
            self.is_custom_script = False
            self.dirty = False
            print(f"Imported from {source_label} with custom kanji mapped.")
        finally:
            self._loading_script = False

    def load_template(self):
        if self.nodes and not self._confirm_discard_changes("load the base template"):
            return
        self.nodes.clear()
        self.listbox.delete(0, tk.END)
        template_shorts = [
            -4, -14, -8, 8, -153, -1, -68, -1, 16,
            -63, -1, 16, -19, -4, -66, 174, 16,
            -7, 8, -12, 120, -8, 8, -15, -8, 8, -153, -1,
        ]
        self._decode_shorts_to_nodes(template_shorts)
        self.is_custom_script = True
        self.current_source_name = "Base Template (New Custom Script)"
        self.dirty = True

    def import_obj(self):
        if not self._confirm_discard_changes("import a standalone .OBJ"):
            return
        filepath = filedialog.askopenfilename(
            filetypes=[("PS2 Object Files", "*.obj"), ("All Files", "*.*")],
            parent=self.root,
        )
        if not filepath:
            return

        try:
            with open(filepath, "rb") as f:
                data = f.read()
            self._load_obj_bytes(data, os.path.basename(filepath))
            # Detach AFS mode when a standalone .OBJ is loaded so Compile won't overwrite an AFS slot
            if self.afs_archive is not None:
                self._clear_afs_state()
        except Exception as e:
            messagebox.showerror("Import Error", str(e), parent=self.root)

    def import_afs(self):
        if not self._confirm_discard_changes("import an .AFS archive"):
            return
        afs_path = filedialog.askopenfilename(
            title="Select AFS Archive (e.g. DATA/SC.AFS)",
            filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")],
            parent=self.root,
        )
        if not afs_path:
            return

        try:
            archive = AFSArchive(afs_path)
            if not archive.entries:
                raise ValueError("Selected AFS archive contains no files.")
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e), parent=self.root)
            return

        # Find the first valid script entry to load initially
        loaded_idx = None
        first_err = None
        for idx in range(len(archive.entries)):
            ent = archive.entries[idx]
            try:
                data = archive.read_entry(idx)
                label = f"{os.path.basename(afs_path)} -> [{idx:02d}] {ent['name']}"
                self._load_obj_bytes(data, label)
                loaded_idx = idx
                break
            except Exception as err:
                if first_err is None:
                    first_err = err

        if loaded_idx is None:
            messagebox.showerror(
                "No Script Files Found",
                f"Loaded {os.path.basename(afs_path)} ({len(archive.entries)} entries), "
                f"but none could be parsed as valid SC.AFS script .OBJ files.\n\nFirst error: {first_err}",
                parent=self.root,
            )
            return

        self.afs_archive = archive
        self.afs_entry_idx = loaded_idx
        self._refresh_afs_dropdown(select_idx=loaded_idx)
        if not self.afs_frame.winfo_ismapped():
            self.afs_frame.pack(pady=(2, 4), padx=8, fill=tk.X, before=self.voice_frame)

    def _on_afs_file_selected(self, event=None):
        if not self.afs_archive:
            return
        new_idx = self.cbo_afs_files.current()
        if new_idx < 0 or new_idx >= len(self.afs_archive.entries):
            return
        if new_idx == self.afs_entry_idx and not self.is_custom_script:
            return

        ent = self.afs_archive.entries[new_idx]
        if not self._confirm_discard_changes(f"switch to [{new_idx:02d}] {ent['name']}"):
            if self.afs_entry_idx is not None:
                self.cbo_afs_files.current(self.afs_entry_idx)
            return

        try:
            data = self.afs_archive.read_entry(new_idx)
            label = f"{os.path.basename(self.afs_archive.path)} -> [{new_idx:02d}] {ent['name']}"
            self._load_obj_bytes(data, label)
            self.afs_entry_idx = new_idx
        except Exception as e:
            messagebox.showerror("AFS Entry Load Error", str(e), parent=self.root)
            if self.afs_entry_idx is not None:
                self.cbo_afs_files.current(self.afs_entry_idx)

    def add_text_block(self):
        text_node = {"type": "TEXT_BLOCK", "text": "New Text", "display": "[TEXT] New Text"}
        selection = self.listbox.curselection()
        if selection:
            idx = selection[0] + 1
            self.nodes.insert(idx, text_node)
            self._mark_dirty()
            self.refresh_listbox(idx)
        else:
            self.nodes.append(text_node)
            self._mark_dirty()
            self.refresh_listbox(len(self.nodes) - 1)

    def add_mc_anchor(self):
        block_str = simpledialog.askstring("MC Anchor", "Enter Menu Block Index (e.g. 0, 1):", parent=self.root)
        if block_str is None:
            return
        opt_str = simpledialog.askstring("MC Anchor", "Enter Option Index (0 to 6):", parent=self.root)
        if opt_str is None:
            return

        try:
            mc_idx = int(block_str.strip())
            opt_idx = int(opt_str.strip())
        except ValueError:
            messagebox.showerror("Error", "Invalid format. Ensure Block/Opt are numbers.", parent=self.root)
            return

        id_val = None
        for node in self.nodes:
            if node["type"] == "MC_ANCHOR" and node["mc_block"] == mc_idx:
                id_val = node["mc_id_val"]
                break

        if id_val is None:
            hex_str = simpledialog.askstring("MC Anchor", f"Enter Menu ID in Hex for Menu {mc_idx} (e.g. 0C, 04):", parent=self.root)
            if hex_str is None:
                return
            try:
                id_val = int(hex_str.strip(), 16)
            except ValueError:
                messagebox.showerror("Error", "Invalid Hex ID format (e.g. 0C).", parent=self.root)
                return

        display_hex = format(id_val, "02X")
        new_node = {
            "type": "MC_ANCHOR",
            "mc_block": mc_idx,
            "mc_opt": opt_idx,
            "mc_id_val": id_val,
            "display": f"=== [MC ANCHOR - Menu {mc_idx}, Opt {opt_idx} | ID: 0x{display_hex}] ===",
        }
        selection = self.listbox.curselection()
        if selection:
            idx = selection[0] + 1
            self.nodes.insert(idx, new_node)
            self._mark_dirty()
            self.refresh_listbox(idx)
        else:
            self.nodes.append(new_node)
            self._mark_dirty()
            self.refresh_listbox(len(self.nodes) - 1)

    def add_jump_anchor(self):
        idx_val = simpledialog.askinteger("Jump Anchor", "Enter Jump Index (e.g. 0, 1, 2):", parent=self.root)
        if idx_val is not None:
            new_node = {"type": "JUMP_TARGET", "ptr_index": idx_val, "display": f"=== [SCENE JUMP ANCHOR {idx_val}] ==="}
            selection = self.listbox.curselection()
            if selection:
                idx = selection[0] + 1
                self.nodes.insert(idx, new_node)
                self._mark_dirty()
                self.refresh_listbox(idx)
            else:
                self.nodes.append(new_node)
                self._mark_dirty()
                self.refresh_listbox(len(self.nodes) - 1)

    def _prompt_afs_compile_dialog(self, compiled_bytes):
        """
        Prompts the user before modifying a loaded AFS archive, offering:
          - Replace the currently selected AFS slot
          - Append as a new file at the end of the AFS (e.g. for >8 chapters)
          - Export as a standalone .OBJ file
          - Cancel
        Returns (action, append_filename).
        """
        afs = self.afs_archive
        afs_name = os.path.basename(afs.path)
        new_sz = len(compiled_bytes)
        next_idx = len(afs.entries)
        suggested_name = afs.suggest_next_filename(".obj")
        can_replace = self.afs_entry_idx is not None and 0 <= self.afs_entry_idx < len(afs.entries)

        default_choice = "append" if (self.is_custom_script or not can_replace) else "replace"
        result = {"action": "cancel", "name": suggested_name}

        dlg = tk.Toplevel(self.root)
        dlg.title("Save Compiled Script (AFS Loaded)")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        container = tk.Frame(dlg, padx=14, pady=12)
        container.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            container,
            text=f"Archive: {afs_name}  ({len(afs.entries)} files)  |  Compiled size: {new_sz:,} B",
            font=("Segoe UI", 9, "bold"),
            fg="navy",
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))

        choice_var = tk.StringVar(value=default_choice)

        if can_replace:
            ent = afs.entries[self.afs_entry_idx]
            old_sz = ent["size"]
            tk.Radiobutton(
                container,
                text=(
                    f"Replace existing slot [{self.afs_entry_idx:02d}] {ent['name']}  "
                    f"({old_sz:,} B -> {new_sz:,} B, {new_sz - old_sz:+,} B)"
                ),
                variable=choice_var,
                value="replace",
                anchor="w",
            ).pack(fill=tk.X, pady=2)

        tk.Radiobutton(
            container,
            text=f"Append as new file at end of AFS (New Slot [{next_idx:02d}] — Chapter {next_idx + 1})",
            variable=choice_var,
            value="append",
            anchor="w",
        ).pack(fill=tk.X, pady=(6, 2))

        name_row = tk.Frame(container, padx=22)
        name_row.pack(fill=tk.X, pady=(0, 6))
        tk.Label(name_row, text="New Filename:").pack(side=tk.LEFT, padx=(0, 6))
        ent_name = tk.Entry(name_row, width=28)
        ent_name.insert(0, suggested_name)
        ent_name.pack(side=tk.LEFT)
        if not afs.has_dir:
            tk.Label(name_row, text="(headerless AFS: index only)", fg="gray45").pack(side=tk.LEFT, padx=(6, 0))

        tk.Radiobutton(
            container,
            text="Export as a standalone .OBJ file instead...",
            variable=choice_var,
            value="export",
            anchor="w",
        ).pack(fill=tk.X, pady=(2, 6))

        notes = []
        if not os.path.exists(afs.path + ".bak"):
            notes.append("• A one-time .bak backup will be created before modifying the AFS.")
        if next_idx >= 8:
            notes.append("• Appending past 8 chapters requires the >8-chapter SLPS patch to load in-game.")
        if notes:
            tk.Label(
                container,
                text="\n".join(notes),
                fg="gray35",
                justify=tk.LEFT,
                anchor="w",
            ).pack(fill=tk.X, pady=(4, 8))

        def update_name_state(*_):
            if choice_var.get() == "append" and afs.has_dir:
                ent_name.config(state=tk.NORMAL)
            else:
                ent_name.config(state=tk.DISABLED)

        choice_var.trace_add("write", update_name_state)
        update_name_state()

        def on_confirm():
            act = choice_var.get()
            fname = ent_name.get().strip()
            if act == "append" and afs.has_dir:
                if not fname:
                    messagebox.showerror("Missing Filename", "Please enter a filename for the new AFS entry.", parent=dlg)
                    return
                if len(fname.encode("shift_jis", errors="replace")) > 31:
                    messagebox.showerror("Filename Too Long", "AFS filenames must be 31 bytes or fewer.", parent=dlg)
                    return
            result["action"] = act
            result["name"] = fname or suggested_name
            dlg.destroy()

        def on_cancel():
            result["action"] = "cancel"
            dlg.destroy()

        btn_row = tk.Frame(container)
        btn_row.pack(fill=tk.X, pady=(6, 0))
        tk.Button(btn_row, text="Cancel", width=12, command=on_cancel).pack(side=tk.RIGHT, padx=(6, 0))
        tk.Button(btn_row, text="Confirm", width=14, bg="lightgreen", font=("Segoe UI", 9, "bold"), command=on_confirm).pack(side=tk.RIGHT)

        dlg.protocol("WM_DELETE_WINDOW", on_cancel)
        dlg.bind("<Return>", lambda e: on_confirm())
        dlg.bind("<Escape>", lambda e: on_cancel())
        dlg.focus_force()
        self.root.wait_window(dlg)
        return result["action"], result["name"]

    def compile(self):
        if not self.nodes:
            messagebox.showwarning("Warning", "There are no nodes to compile!", parent=self.root)
            return

        try:
            voice_base = self._get_selected_voice_base()
        except ValueError as e:
            messagebox.showerror("Invalid Voice Base", str(e), parent=self.root)
            return

        compiler = VridgeCompiler(original_header=self.original_header)
        try:
            compiled_bytes = compiler.compile_bytes(self.nodes, voice_base=voice_base)
        except Exception as e:
            messagebox.showerror("Compile Error", f"An error occurred:\n{str(e)}", parent=self.root)
            return

        default_save_name = ""
        if self.afs_archive is not None:
            action, append_name = self._prompt_afs_compile_dialog(compiled_bytes)
            if action == "cancel":
                return
            if action == "replace":
                ent = self.afs_archive.entries[self.afs_entry_idx]
                try:
                    self.afs_archive.replace_entry_and_save(
                        self.afs_entry_idx, compiled_bytes, make_backup=True
                    )
                    self._refresh_afs_dropdown(select_idx=self.afs_entry_idx)
                    self.is_custom_script = False
                    self.current_source_name = (
                        f"{os.path.basename(self.afs_archive.path)} -> [{self.afs_entry_idx:02d}] {ent['name']}"
                    )
                    self.dirty = False
                    messagebox.showinfo(
                        "AFS Updated",
                        f"Compiled and reinserted successfully!\n\n"
                        f"Archive: {self.afs_archive.path}\n"
                        f"Slot: [{self.afs_entry_idx:02d}] {ent['name']} ({len(compiled_bytes):,} bytes)",
                        parent=self.root,
                    )
                except Exception as e:
                    messagebox.showerror("AFS Save Error", f"Failed to update AFS archive:\n{str(e)}", parent=self.root)
                return
            if action == "append":
                try:
                    new_idx = self.afs_archive.append_entry_and_save(
                        append_name, compiled_bytes, make_backup=True
                    )
                    new_ent = self.afs_archive.entries[new_idx]
                    self.afs_entry_idx = new_idx
                    self.is_custom_script = False
                    self.current_source_name = (
                        f"{os.path.basename(self.afs_archive.path)} -> [{new_idx:02d}] {new_ent['name']}"
                    )
                    self._refresh_afs_dropdown(select_idx=new_idx)
                    self.dirty = False
                    extra_note = (
                        "\n\nNote: This archive now has more than 8 script slots — make sure your ISO/SLPS is patched for >8 chapters."
                        if len(self.afs_archive.entries) > 8
                        else ""
                    )
                    messagebox.showinfo(
                        "Appended to AFS",
                        f"Compiled and appended new file to AFS successfully!\n\n"
                        f"Archive: {self.afs_archive.path}\n"
                        f"New Slot: [{new_idx:02d}] {new_ent['name']} ({len(compiled_bytes):,} bytes)\n"
                        f"Total Files: {len(self.afs_archive.entries)}{extra_note}",
                        parent=self.root,
                    )
                except Exception as e:
                    messagebox.showerror("AFS Append Error", f"Failed to append to AFS archive:\n{str(e)}", parent=self.root)
                return
            # action == "export"
            if self.is_custom_script or self.afs_entry_idx is None:
                default_save_name = append_name or self.afs_archive.suggest_next_filename(".obj")
            else:
                default_save_name = self.afs_archive.entries[self.afs_entry_idx]["name"]

        filepath = filedialog.asksaveasfilename(
            defaultextension=".obj",
            initialfile=default_save_name,
            filetypes=[("PS2 Object Files", "*.obj"), ("All Files", "*.*")],
            title="Save Compiled Script As...",
            parent=self.root,
        )
        if not filepath:
            return

        try:
            with open(filepath, "wb") as f:
                f.write(compiled_bytes)
            self.dirty = False
            messagebox.showinfo("Success", f"Compiled successfully!\nSaved to: {filepath}", parent=self.root)
        except Exception as e:
            messagebox.showerror("Save Error", f"An error occurred:\n{str(e)}", parent=self.root)


# ==========================================
# TAB 2: ALBUM TEXT EDITING (SLPS)
# ==========================================
class AlbumTextTab(tk.Frame):
    def __init__(self, parent, root):
        super().__init__(parent)
        self.root = root
        self.base_dir = os.path.dirname(os.path.abspath(__file__))

        self.slps_path = None
        self.slps_data = None
        self.elf_info = None
        self.ext_seg = None
        self.meta = None
        self.items = []
        self.current_idx = None

        self.setup_ui()

    def setup_ui(self):
        top = tk.Frame(self, padx=10, pady=8)
        top.pack(fill=tk.X)

        tk.Button(top, text="Open SLPS_255.99", command=self.load_slps, bg="lightblue", font=("Arial", 9, "bold")).pack(side=tk.LEFT, padx=(0, 8))
        tk.Button(top, text="ELF Layout", command=self.show_elf_layout).pack(side=tk.LEFT, padx=4)

        self.var_dedup = tk.BooleanVar(value=True)
        tk.Checkbutton(top, text="Share duplicate strings", variable=self.var_dedup, command=self.update_pool_status).pack(side=tk.LEFT, padx=10)

        self.var_extend = tk.BooleanVar(value=True)
        tk.Checkbutton(top, text="Extend SLPS if overflow", variable=self.var_extend, command=self.update_pool_status).pack(side=tk.LEFT, padx=6)

        tk.Label(top, text="Overflow RAM:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_vaddr = tk.Entry(top, width=11, font=("Consolas", 9))
        self.ent_vaddr.insert(0, f"0x{DEFAULT_EXT_VADDR:08X}")
        self.ent_vaddr.pack(side=tk.LEFT, padx=(0, 8))

        tk.Button(top, text="Save & Patch SLPS", command=self.save_slps, bg="lightgreen", font=("Arial", 9, "bold")).pack(side=tk.RIGHT)

        self.lbl_info = tk.Label(self, text="Open SLPS_255.99 to load Album titles.", fg="gray", anchor="w", padx=12)
        self.lbl_info.pack(fill=tk.X)

        body = tk.Frame(self, padx=10, pady=6)
        body.pack(fill=tk.BOTH, expand=True)

        left = tk.Frame(body)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        scroll = tk.Scrollbar(left)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.listbox = tk.Listbox(left, yscrollcommand=scroll.set, font=("Meiryo", 10), exportselection=False)
        self.listbox.pack(fill=tk.BOTH, expand=True)
        scroll.config(command=self.listbox.yview)
        self.listbox.bind("<<ListboxSelect>>", self.on_select)

        right = tk.Frame(body, width=360, padx=12)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)

        self.lbl_entry = tk.Label(right, text="Selected Entry: None", font=("Arial", 10, "bold"), anchor="w")
        self.lbl_entry.pack(fill=tk.X, pady=(0, 8))

        tk.Label(right, text="Loaded / Original Text:", anchor="w").pack(fill=tk.X)
        self.txt_orig = tk.Text(right, height=3, font=("Meiryo", 10), state=tk.DISABLED, bg="#f0f0f0")
        self.txt_orig.pack(fill=tk.X, pady=(2, 10))

        tk.Label(right, text="Edited Title (ASCII punctuation auto-maps to LT.BIN):", anchor="w").pack(fill=tk.X)
        self.ent_edit = tk.Entry(right, font=("Meiryo", 11))
        self.ent_edit.pack(fill=tk.X, pady=(2, 6))
        self.ent_edit.bind("<Return>", lambda e: self.apply_current_edit(advance=True))
        self.ent_edit.bind("<KeyRelease>", self._on_edit_key)

        btn_row = tk.Frame(right)
        btn_row.pack(fill=tk.X, pady=4)
        tk.Button(btn_row, text="Apply Entry", command=lambda: self.apply_current_edit(advance=False), bg="khaki", width=16).pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(btn_row, text="Apply & Next", command=lambda: self.apply_current_edit(advance=True), bg="lightyellow", width=16).pack(side=tk.LEFT)

        self.lbl_entry_bytes = tk.Label(right, text="Length: 0 / 15 chars", fg="gray", anchor="w")
        self.lbl_entry_bytes.pack(fill=tk.X, pady=(8, 4))

        tk.Button(right, text="Strip 『』 From All Entries", command=self.strip_all_brackets).pack(fill=tk.X, pady=(16, 4))

        self.lbl_pool = tk.Label(self, text="String Pool: 0 / 0 bytes", font=("Consolas", 10, "bold"), anchor="w", padx=12, pady=6)
        self.lbl_pool.pack(fill=tk.X)

    def _format_list_label(self, item):
        if item["is_locked"]:
            return f"[LOCKED]  {item['text']}"
        return f"#{item['idx'] + 1:03d}  {item['text']}"

    def load_slps(self):
        path = filedialog.askopenfilename(title="Select SLPS_255.99", filetypes=[("All Files", "*.*")], parent=self.root)
        if not path:
            return
        try:
            with open(path, "rb") as f:
                data = bytearray(f.read())
            elf_info = parse_elf_info(data)
            ext_seg = find_existing_ext_segment(data, elf_info)
            load_segs = elf_info["load_segs"]

            meta_path = os.path.join(self.base_dir, META_FILENAME)
            saved_meta = None
            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as mf:
                    saved_meta = normalize_album_meta(json.load(mf))

            if ext_seg is not None and saved_meta is not None:
                meta = saved_meta
            else:
                try:
                    meta = detect_album_table(data, elf_info, ext_seg)
                    if saved_meta and saved_meta.get("table_va") == meta["table_va"]:
                        meta["pool_end_va"] = max(meta["pool_end_va"], saved_meta["pool_end_va"])
                    with open(meta_path, "w", encoding="utf-8") as mf:
                        json.dump(meta, mf, indent=2)
                except ValueError as detect_err:
                    if saved_meta is not None:
                        meta = saved_meta
                    else:
                        raise detect_err

            items = []

            locked_foff = vaddr_to_file(LOCKED_VA, load_segs)
            locked_ids, _ = read_lt_string(data, locked_foff)
            if locked_ids is not None:
                locked_text = decode_lt_ids(locked_ids)
                items.append({
                    "is_locked": True,
                    "idx": -1,
                    "ptr_va": LOCKED_VA,
                    "orig_text": locked_text,
                    "text": locked_text,
                })

            for i in range(meta["count"]):
                ptr_va = meta["table_va"] + i * meta["stride"]
                ptr_foff = vaddr_to_file(ptr_va, load_segs)
                if ptr_foff is None:
                    raise ValueError(f"Album pointer #{i + 1} at RAM 0x{ptr_va:08X} is outside ELF PT_LOAD segments.")
                vaddr = struct.unpack_from("<I", data, ptr_foff)[0]
                foff = vaddr_to_file(vaddr, load_segs)
                ids, _ = read_lt_string(data, foff)
                if ids is None:
                    raise ValueError(f"Entry #{i + 1} at pointer RAM 0x{ptr_va:08X} (-> 0x{vaddr:08X}) did not decode as LT.BIN text.")
                text = decode_lt_ids(ids)
                items.append({
                    "is_locked": False,
                    "idx": i,
                    "ptr_va": ptr_va,
                    "orig_text": text,
                    "text": text,
                })

            self.slps_path = path
            self.slps_data = data
            self.elf_info = elf_info
            self.ext_seg = ext_seg
            self.meta = meta
            self.items = items
            self.current_idx = None

            if ext_seg is not None:
                # Auto-migrate legacy 0x01F00000 placement out of the 1 MB stack zone on next save
                display_va = DEFAULT_EXT_VADDR if ext_seg["vaddr"] >= STACK_BOTTOM_VA else ext_seg["vaddr"]
                self.ent_vaddr.delete(0, tk.END)
                self.ent_vaddr.insert(0, f"0x{display_va:08X}")
            else:
                self.ent_vaddr.delete(0, tk.END)
                self.ent_vaddr.insert(0, f"0x{DEFAULT_EXT_VADDR:08X}")

            self.refresh_listbox()
            pool_cap = meta["pool_end_va"] - meta["pool_start_va"]
            ext_note = f" | Extended Seg @ 0x{ext_seg['vaddr']:08X}" if ext_seg else ""
            self.lbl_info.config(
                text=(
                    f"Loaded {os.path.basename(path)} | Table: 0x{meta['table_va']:08X} "
                    f"({meta['count']} entries) | Orig Pool: 0x{meta['pool_start_va']:08X}-0x{meta['pool_end_va']:08X} ({pool_cap:,}B){ext_note}"
                ),
                fg="darkblue",
            )
            self.update_pool_status()
            if self.items:
                self.listbox.selection_set(0)
                self.on_select()
        except Exception as e:
            messagebox.showerror("Load Error", str(e), parent=self.root)

    def show_elf_layout(self):
        if not self.elf_info:
            messagebox.showinfo("ELF Layout", "Open SLPS_255.99 first.", parent=self.root)
            return
        lines = [
            f"File size: {len(self.slps_data):,} bytes (0x{len(self.slps_data):X})",
            f"Program Headers: {self.elf_info['e_phnum']} @ 0x{self.elf_info['e_phoff']:X}\n",
        ]
        for ph in self.elf_info["pheaders"]:
            tag = ""
            off = ph["offset"]
            if ph["type"] == 1 and ph["filesz"] >= 8 and off + 8 <= len(self.slps_data):
                sig = self.slps_data[off : off + 8]
                if sig == EXT_MAGIC:
                    tag = " [SHANALBM EXT]"
                elif sig[:4] == b"SHSP":
                    tag = " [SHSP SPRITES]"
                elif sig[:4] == b"SHCH":
                    tag = " [SHCH CHAPTERS]"
            ram_end = ph["vaddr"] + ph["memsz"]
            lines.append(
                f"PH #{ph['idx']} (type={ph['type']}){tag}:\n"
                f"  File: 0x{ph['offset']:X} .. 0x{ph['offset'] + ph['filesz']:X} ({ph['filesz']:,} B)\n"
                f"  RAM : 0x{ph['vaddr']:08X} .. 0x{ram_end:08X} (memsz 0x{ph['memsz']:X})"
            )
        messagebox.showinfo("SLPS ELF Layout", "\n".join(lines), parent=self.root)

    def refresh_listbox(self):
        self.listbox.delete(0, tk.END)
        for item in self.items:
            self.listbox.insert(tk.END, self._format_list_label(item))

    def on_select(self, event=None):
        sel = self.listbox.curselection()
        if not sel:
            return
        list_idx = sel[0]
        self.current_idx = list_idx
        item = self.items[list_idx]

        if item["is_locked"]:
            self.lbl_entry.config(text=f"Selected: [LOCKED] @ RAM 0x{LOCKED_VA:08X} (in-place, max 11 chars)")
        else:
            self.lbl_entry.config(text=f"Selected Entry: #{item['idx'] + 1:03d}  (Ptr @ RAM 0x{item['ptr_va']:08X})")

        self.txt_orig.config(state=tk.NORMAL)
        self.txt_orig.delete("1.0", tk.END)
        self.txt_orig.insert("1.0", item["orig_text"])
        self.txt_orig.config(state=tk.DISABLED)

        self.ent_edit.delete(0, tk.END)
        self.ent_edit.insert(0, item["text"])
        self._update_entry_size_label(item)

    def _on_edit_key(self, event=None):
        if self.current_idx is None:
            return
        item = self.items[self.current_idx]
        self._update_entry_size_label(item, text_override=self.ent_edit.get())

    def _update_entry_size_label(self, item, text_override=None):
        text = item["text"] if text_override is None else text_override
        try:
            byte_len = len(encode_lt_text(text))
            char_cnt = byte_len // 2 - 1
            visible_cnt = len(text.replace(" ", ""))
            if item["is_locked"]:
                color = "red" if byte_len > LOCKED_CAP else "blue"
                self.lbl_entry_bytes.config(
                    text=f"Locked slot: {byte_len} / {LOCKED_CAP} bytes ({char_cnt} / 11 chars)",
                    fg=color,
                )
            else:
                color = "red" if char_cnt > 15 else "blue"
                self.lbl_entry_bytes.config(
                    text=f"Length: {char_cnt} / 15 chars ({visible_cnt} visible, {byte_len} bytes)",
                    fg=color,
                )
        except ValueError as e:
            self.lbl_entry_bytes.config(text=str(e), fg="red")

    def apply_current_edit(self, advance=False):
        if self.current_idx is None:
            return
        item = self.items[self.current_idx]
        new_text = self.ent_edit.get()
        try:
            encoded = encode_lt_text(new_text)
        except ValueError as e:
            messagebox.showerror("Invalid Character", str(e), parent=self.root)
            return

        if item["is_locked"] and len(encoded) > LOCKED_CAP:
            messagebox.showerror(
                "Locked Placeholder Too Long",
                f"The [LOCKED] text at RAM 0x{LOCKED_VA:08X} is fixed in place (max 11 characters).\n"
                f"Your text is {len(encoded)//2 - 1} characters.",
                parent=self.root,
            )
            return

        item["text"] = new_text
        self.listbox.delete(self.current_idx)
        self.listbox.insert(self.current_idx, self._format_list_label(item))
        self._update_entry_size_label(item)
        self.update_pool_status()

        next_idx = self.current_idx + 1 if (advance and self.current_idx + 1 < len(self.items)) else self.current_idx
        self.listbox.selection_clear(0, tk.END)
        self.listbox.selection_set(next_idx)
        self.listbox.see(next_idx)
        self.on_select()

    def strip_all_brackets(self):
        if not self.items:
            return
        for item in self.items:
            t = item["text"]
            if t.startswith("『") and t.endswith("』"):
                item["text"] = t[1:-1]
        self.refresh_listbox()
        self.update_pool_status()
        if self.current_idx is not None:
            self.listbox.selection_set(self.current_idx)
            self.on_select()

    def build_packed_pools(self):
        cap = self.meta["pool_end_va"] - self.meta["pool_start_va"]
        orig_pool = bytearray()
        ext_pool = bytearray()
        ptr_map = {}
        seen = {}
        dedup = self.var_dedup.get()

        for item in self.items:
            if item["is_locked"]:
                continue
            blob = encode_lt_text(item["text"])
            if dedup and blob in seen:
                ptr_map[item["idx"]] = seen[blob]
                continue
            if len(orig_pool) + len(blob) <= cap:
                loc = ("orig", len(orig_pool))
                orig_pool.extend(blob)
            else:
                loc = ("ext", len(ext_pool))
                ext_pool.extend(blob)
            if dedup:
                seen[blob] = loc
            ptr_map[item["idx"]] = loc

        return orig_pool, ext_pool, ptr_map

    def update_pool_status(self):
        if not self.meta or not self.items:
            return
        cap = self.meta["pool_end_va"] - self.meta["pool_start_va"]
        try:
            orig_pool, ext_pool, _ = self.build_packed_pools()
            total = len(orig_pool) + len(ext_pool)
            if len(ext_pool) == 0:
                self.lbl_pool.config(
                    text=f"String Pool: {total:,} / {cap:,} bytes used ({cap - total:,} bytes free — fits in original pool)",
                    fg="darkgreen",
                )
            elif self.var_extend.get():
                self.lbl_pool.config(
                    text=(
                        f"String Pool: {len(orig_pool):,} / {cap:,} B in orig + "
                        f"{len(ext_pool):,} B spilled into appended ELF segment (total {total:,} B)"
                    ),
                    fg="darkorange",
                )
            else:
                self.lbl_pool.config(
                    text=f"String Pool: {total:,} / {cap:,} bytes (OVERFLOW by {total - cap:,} B — enable 'Extend SLPS' or shorten titles)",
                    fg="red",
                )
        except ValueError as e:
            self.lbl_pool.config(text=f"Encoding error: {e}", fg="red")

    def save_slps(self):
        if not self.slps_path or not self.meta:
            messagebox.showerror("Error", "Load SLPS_255.99 first.", parent=self.root)
            return
        try:
            locked_item = next((it for it in self.items if it["is_locked"]), None)
            locked_blob = None
            if locked_item is not None:
                locked_blob = encode_lt_text(locked_item["text"])
                if len(locked_blob) > LOCKED_CAP:
                    raise ValueError("[LOCKED] text exceeds its fixed 24-byte slot (max 11 characters).")

            orig_pool, ext_pool, ptr_map = self.build_packed_pools()
            pool_start_va = self.meta["pool_start_va"]
            pool_end_va = self.meta["pool_end_va"]
            cap = pool_end_va - pool_start_va

            if len(ext_pool) > 0 and not self.var_extend.get():
                messagebox.showerror(
                    "Pool Overflow",
                    f"Text overflows the original {cap:,}-byte pool by {len(ext_pool):,} bytes.\n"
                    "Check 'Extend SLPS if overflow' (or shorten titles) to save.",
                    parent=self.root,
                )
                return

            # Always re-read disk bytes so we never clobber edits from other tools (SHSP, SHCH, TextPatcher, BattleManager)
            with open(self.slps_path, "rb") as f:
                out_data = bytearray(f.read())

            bak_path = self.slps_path + ".bak"
            if not os.path.exists(bak_path):
                with open(bak_path, "wb") as bf:
                    bf.write(out_data)

            elf_info = parse_elf_info(out_data)
            ext_seg = find_existing_ext_segment(out_data, elf_info)

            ext_vaddr = None
            if len(ext_pool) > 0:
                try:
                    ext_vaddr = int(self.ent_vaddr.get().strip(), 0)
                except ValueError:
                    raise ValueError("Overflow RAM address must be a valid hex address (e.g. 0x01EE0000).")

                if ext_vaddr % 16 != 0:
                    raise ValueError("Overflow RAM address must be 16-byte aligned (end in 0).")

                orig_eof_marker = ext_seg["orig_eof"] if ext_seg else len(out_data)
                ext_blob = EXT_MAGIC + struct.pack("<II", orig_eof_marker, 0) + ext_pool
                if len(ext_blob) % 16 != 0:
                    ext_blob += b"\x00" * (16 - (len(ext_blob) % 16))

                if not (0x00100000 <= ext_vaddr and ext_vaddr + len(ext_blob) <= STACK_BOTTOM_VA):
                    raise ValueError(
                        f"Overflow RAM 0x{ext_vaddr:08X}..0x{ext_vaddr + len(ext_blob):08X} must stay "
                        f"between 0x00100000 and 0x{STACK_BOTTOM_VA:08X} (below the 1 MB PS2 stack)."
                    )

                for seg in elf_info["pheaders"]:
                    if seg["type"] != 1 or seg["memsz"] == 0:
                        continue
                    if ext_seg is not None and seg["idx"] == ext_seg["ph_idx"]:
                        continue
                    seg_start = seg["vaddr"]
                    seg_end = seg["vaddr"] + seg["memsz"]
                    if not (ext_vaddr + len(ext_blob) <= seg_start or ext_vaddr >= seg_end):
                        raise ValueError(
                            f"Overflow RAM 0x{ext_vaddr:08X} overlaps existing ELF segment "
                            f"PH#{seg['idx']} (0x{seg_start:08X}..0x{seg_end:08X})."
                        )

                if ext_seg is None:
                    # Make room for a new PH without breaking PS2 0x80 alignment
                    ensure_phdr_room(out_data)
                    elf_info = parse_elf_info(out_data)
                    e_phoff = elf_info["e_phoff"]
                    e_phentsize = elf_info["e_phentsize"]
                    e_phnum = elf_info["e_phnum"]
                    new_ph_off = e_phoff + e_phnum * e_phentsize

                    ext_file_off = (len(out_data) + 0x7F) & ~0x7F
                    if ext_file_off > len(out_data):
                        out_data.extend(b"\x00" * (ext_file_off - len(out_data)))
                    out_data.extend(ext_blob)

                    struct.pack_into(
                        "<8I", out_data, new_ph_off,
                        1, ext_file_off, ext_vaddr, ext_vaddr,
                        len(ext_blob), len(ext_blob), 4, 0x80,
                    )
                    struct.pack_into("<H", out_data, 0x2C, e_phnum + 1)
                else:
                    # Update existing SHANALBM PH in-place (never truncates segments appended after it)
                    ph_off = elf_info["e_phoff"] + ext_seg["ph_idx"] * elf_info["e_phentsize"]
                    if ext_seg["offset"] + ext_seg["filesz"] == len(out_data):
                        out_data[ext_seg["offset"] :] = ext_blob
                        ext_file_off = ext_seg["offset"]
                        new_filesz = len(ext_blob)
                    elif len(ext_blob) <= ext_seg["filesz"]:
                        padded = ext_blob + b"\x00" * (ext_seg["filesz"] - len(ext_blob))
                        out_data[ext_seg["offset"] : ext_seg["offset"] + ext_seg["filesz"]] = padded
                        ext_file_off = ext_seg["offset"]
                        new_filesz = ext_seg["filesz"]
                    else:
                        ext_file_off = (len(out_data) + 0x7F) & ~0x7F
                        if ext_file_off > len(out_data):
                            out_data.extend(b"\x00" * (ext_file_off - len(out_data)))
                        out_data.extend(ext_blob)
                        new_filesz = len(ext_blob)

                    struct.pack_into(
                        "<8I", out_data, ph_off,
                        1, ext_file_off, ext_vaddr, ext_vaddr,
                        new_filesz, new_filesz, 4, 0x80,
                    )

                elf_info = parse_elf_info(out_data)
                if ext_vaddr >= 0x01000000:
                    cap_crt0_heap_top(out_data, elf_info["load_segs"], ext_vaddr)
            elif ext_seg is not None:
                # Everything fits back in the original pool: only pop PH if safely at EOF & last PH
                is_last_ph = ext_seg["ph_idx"] == (elf_info["e_phnum"] - 1)
                at_eof = (ext_seg["offset"] + ext_seg["filesz"]) == len(out_data)
                if is_last_ph and at_eof:
                    other_end = max(
                        (ph["offset"] + ph["filesz"] for ph in elf_info["pheaders"]
                         if ph["idx"] != ext_seg["ph_idx"] and ph["filesz"] > 0),
                        default=0,
                    )
                    trunc_at = ext_seg["orig_eof"] if (other_end <= ext_seg["orig_eof"] <= ext_seg["offset"]) else ext_seg["offset"]
                    del out_data[trunc_at:]
                    ph_off = elf_info["e_phoff"] + ext_seg["ph_idx"] * elf_info["e_phentsize"]
                    out_data[ph_off : ph_off + elf_info["e_phentsize"]] = b"\x00" * elf_info["e_phentsize"]
                    struct.pack_into("<H", out_data, 0x2C, elf_info["e_phnum"] - 1)
                else:
                    # Keep PH slot intact (non-destructive) so other segments aren't disturbed
                    clear_len = ext_seg["filesz"] - EXT_HDR_SIZE
                    if clear_len > 0:
                        out_data[ext_seg["offset"] + EXT_HDR_SIZE : ext_seg["offset"] + ext_seg["filesz"]] = b"\x00" * clear_len
                elf_info = parse_elf_info(out_data)

            # Resolve all PH[0] targets dynamically via updated PT_LOAD headers
            load_segs = elf_info["load_segs"]
            if locked_blob is not None:
                locked_foff = vaddr_to_file(LOCKED_VA, load_segs)
                out_data[locked_foff : locked_foff + LOCKED_CAP] = locked_blob + b"\x00" * (LOCKED_CAP - len(locked_blob))

            pool_start_foff = vaddr_to_file(pool_start_va, load_segs)
            out_data[pool_start_foff : pool_start_foff + cap] = orig_pool + b"\x00" * (cap - len(orig_pool))

            for item in self.items:
                if item["is_locked"]:
                    continue
                which, rel_off = ptr_map[item["idx"]]
                if which == "orig":
                    new_vaddr = pool_start_va + rel_off
                else:
                    new_vaddr = ext_vaddr + EXT_HDR_SIZE + rel_off
                ptr_foff = vaddr_to_file(item["ptr_va"], load_segs)
                struct.pack_into("<I", out_data, ptr_foff, new_vaddr)

            with open(self.slps_path, "wb") as f:
                f.write(out_data)

            self.slps_data = out_data
            self.elf_info = parse_elf_info(out_data)
            self.ext_seg = find_existing_ext_segment(out_data, self.elf_info)
            for item in self.items:
                item["orig_text"] = item["text"]
            self.on_select()
            self.update_pool_status()

            if len(ext_pool) > 0:
                msg = (
                    f"Patched all titles and EXTENDED {os.path.basename(self.slps_path)}!\n\n"
                    f"Original pool: {len(orig_pool):,} / {cap:,} bytes\n"
                    f"Appended PT_LOAD: {len(ext_pool):,} bytes @ RAM 0x{ext_vaddr:08X}\n"
                    f"New SLPS size: {len(out_data):,} bytes"
                )
            else:
                msg = (
                    f"Patched all titles inside original pool ({len(orig_pool):,} / {cap:,} bytes).\n"
                    f"SLPS size: {len(out_data):,} bytes."
                )
            messagebox.showinfo("Saved", msg, parent=self.root)
        except Exception as e:
            messagebox.showerror("Save Error", str(e), parent=self.root)


# ==========================================
# MAIN TABBED WINDOW
# ==========================================
class VridgeEditor(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana Script Creator")
        self.geometry("920x630")

        try:
            import ctypes
            myappid = "shana.script.creator"
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        except Exception:
            pass

        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "margery.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        self.sc_tab = SCScriptTab(self.notebook, self)
        self.album_tab = AlbumTextTab(self.notebook, self)

        self.notebook.add(self.sc_tab, text="SC Editing")
        self.notebook.add(self.album_tab, text="Album Text Editing")
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _on_close(self):
        if self.sc_tab.dirty:
            if not self.sc_tab._confirm_discard_changes("exit"):
                return
        self.destroy()


if __name__ == "__main__":
    app = VridgeEditor()
    app.mainloop()