import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import struct
import shutil
import json
import re
import os

# ==========================================
# MASTER COMMAND DEFINITION SYSTEM (SC.AFS)
# ==========================================
class CommandDef:
    def __init__(self, opcode, name, default_args=None, is_graphics=False):
        self.opcode = opcode
        self.name = name
        self.default_args = default_args if default_args is not None else []
        self.arg_count = len(self.default_args)
        self.is_graphics = is_graphics

COMMAND_REGISTRY = [
    CommandDef(16, "Layer/Modifier", []),
    CommandDef(-4, "Anchor", []),
    CommandDef(-7, "Fade From Black", [8]),
    CommandDef(-8, "Fade To Black", [8]),
    CommandDef(-9, "Event Fade To Black", [8]),
    CommandDef(-10, "Fade From White", [8]),
    CommandDef(-11, "Fade To White", [8]),
    CommandDef(-12, "Set Timer", [120]),
    CommandDef(-13, "Wait For Timer", []),
    CommandDef(-14, "VRAM Clear", []),
    CommandDef(-15, "Unload Asset", []),
    CommandDef(-16, "Speaker ID", [1]),
    CommandDef(-18, "Show Textbox", []),
    CommandDef(-19, "Hide Textbox", []),
    CommandDef(-20, "Play Video", [0]),
    CommandDef(-23, "Start Vibration", [1]),
    CommandDef(-24, "Stop Vibration", []),
    CommandDef(-27, "Adjust Points", [1, 0]),
    CommandDef(-29, "Jump Pointer A >= B(?)", [0, 0, 0]),
    CommandDef(-33, "IF", [0, -32765, 2, 1, -1]),
    CommandDef(-34, "ELIF", [0, -32765, 2, 1, -1]),
    CommandDef(-35, "ELSE", [0]),
    CommandDef(-36, "ENDIF", [0]),
    CommandDef(-37, "Wait for SFX", []),
    CommandDef(-56, "Load Double BU", [0, 0], is_graphics=True),
    CommandDef(-63, "Load SP Sprite", [-1], is_graphics=True),
    CommandDef(-64, "Set Active Mouth/Anim", [4, -1024], is_graphics=True),
    CommandDef(-65, "Fade Out Sprite", [1], is_graphics=True),
    CommandDef(-66, "Load Graphic", [36], is_graphics=True),
    CommandDef(-67, "Load BU Sprite", [1], is_graphics=True),
    CommandDef(-68, "Load BK", [1], is_graphics=True),
    CommandDef(-74, "Seal Overlay(?)", []),
    CommandDef(-77, "Screen Shake", [1]),
    CommandDef(-78, "Stop Shake", []),
    CommandDef(-81, "Layer Parameter(?)", [0, 0]),
    CommandDef(-82, "Layer Parameter and Reset Timer(?)", [2, 130]),
    CommandDef(-83, "Don't Animate", [-1]),
    CommandDef(-86, "Fade Static", [2, 64]),
    CommandDef(-91, "Load BK w/ Wobble", [6]),
    CommandDef(-93, "Wipe Red from BK", [84]),
    CommandDef(-102, "QTE Trigger", [1]),
    CommandDef(-103, "QTE Parameters", [1, 2, 5, 5, 5, 5, 5, -1]),
    CommandDef(-104, "Sprite Jitter", [0]),
    CommandDef(-105, "Stop Jitter", []),
    CommandDef(-119, "Load Mea Overlay", []),
    CommandDef(-120, "Adjust Counter(?)", [0, 1]),
    CommandDef(-121, "Init Battle", [0]),
    CommandDef(-122, "Load BK w/ Red", [155]),
    CommandDef(-123, "Ruby Close", []),
    CommandDef(-124, "Ruby Open", [1]),
    CommandDef(-129, "Jump", [0]),
    CommandDef(-131, "Jump If One(?)", [0, 0]),
    CommandDef(-133, "Jump If Zero(?)", [0, 0]),
    CommandDef(-135, "Multi-Value Jump If One(?)", [0, 0, 0, -1]),
    CommandDef(-141, "Set Flag", [20]),
    CommandDef(-153, "Play BGM", [3]),
    CommandDef(-154, "Play SFX", [1, 0]),
    CommandDef(-155, "Play Voice Line", [1, 0]),
    CommandDef(-157, "Play BGSFX", [0]),
    CommandDef(-161, "MC Branch", [4, 0]),
]

KNOWN_CODES = {cmd.opcode: (cmd.name, cmd.arg_count) for cmd in COMMAND_REGISTRY if not cmd.is_graphics}
GRAPHICS_CODES = {cmd.opcode: cmd.name for cmd in COMMAND_REGISTRY if cmd.is_graphics}
UI_COMMAND_MAP = {f"{cmd.name} ({cmd.opcode})": (cmd.opcode, cmd.default_args) for cmd in COMMAND_REGISTRY}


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

LOCKED_OFF = 0x13FCD0    # 『？？？？？？？？』 (fixed 24-byte slot, max 11 chars + FF FF)
LOCKED_CAP = 24
ANCHOR_1_OFF = 0x13FCE8  # 『朝の鍛錬』
ANCHOR_2_OFF = 0x13FD00  # 『モテモテ悠二』
EXT_MAGIC = b"SHANALBM"  # 16-byte header: 8B magic + 4B orig_eof + 4B reserved
EXT_HDR_SIZE = 16
DEFAULT_EXT_VADDR = 0x01F00000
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
    pheaders = elf_info["pheaders"]
    if not pheaders:
        return None
    last = pheaders[-1]
    off = last["offset"]
    if last["type"] == 1 and off + EXT_HDR_SIZE <= len(data):
        if data[off : off + 8] == EXT_MAGIC:
            orig_eof = struct.unpack_from("<I", data, off + 8)[0]
            return {
                "ph_idx": last["idx"],
                "offset": off,
                "vaddr": last["vaddr"],
                "filesz": last["filesz"],
                "orig_eof": orig_eof,
            }
    return None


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
    in_orig = 0x13F000 <= foff <= 0x150000
    in_ext = ext_seg is not None and (ext_seg["offset"] + EXT_HDR_SIZE <= foff < ext_seg["offset"] + ext_seg["filesz"])
    if not (in_orig or in_ext):
        return False
    ids, _ = read_lt_string(data, foff)
    return ids is not None


def detect_album_table(data, elf_info, ext_seg=None):
    load_segs = elf_info["load_segs"]
    p1 = file_to_vaddr(ANCHOR_1_OFF, load_segs)
    p2 = file_to_vaddr(ANCHOR_2_OFF, load_segs)
    if p1 is None or p2 is None:
        raise ValueError("Anchor offsets 0x13FCE8 / 0x13FD00 are outside ELF PT_LOAD segments.")

    p1_bytes = struct.pack("<I", p1)
    p2_bytes = struct.pack("<I", p2)

    hits = []
    start = 0
    while True:
        idx = data.find(p1_bytes, start)
        if idx == -1:
            break
        if idx % 4 == 0:
            hits.append(idx)
        start = idx + 1

    found_pos = None
    found_stride = None

    for pos in hits:
        for stride in range(4, 260, 4):
            if pos + stride + 4 <= len(data) and data[pos + stride : pos + stride + 4] == p2_bytes:
                found_pos = pos
                found_stride = stride
                break
        if found_pos is not None:
            break

    if found_pos is None:
        for pos in hits:
            for stride in range(4, 260, 4):
                if pos + stride * 2 + 4 <= len(data):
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
            f"Computed RAM pointers: Entry 1 = 0x{p1:08X}, Entry 2 = 0x{p2:08X}."
        )

    table_start = found_pos
    while table_start - found_stride >= 0:
        prev_v = struct.unpack_from("<I", data, table_start - found_stride)[0]
        if is_album_str_ptr(data, load_segs, prev_v, ext_seg):
            table_start -= found_stride
        else:
            break

    table_offsets = []
    cur = table_start
    while cur + 4 <= len(data):
        v = struct.unpack_from("<I", data, cur)[0]
        if is_album_str_ptr(data, load_segs, v, ext_seg):
            table_offsets.append(cur)
            cur += found_stride
        else:
            break

    spans = {}
    for ptr_off in table_offsets:
        v = struct.unpack_from("<I", data, ptr_off)[0]
        foff = vaddr_to_file(v, load_segs)
        if 0x13F000 <= foff <= 0x150000:
            _, end_off = read_lt_string(data, foff)
            spans[foff] = end_off

    sorted_spans = sorted(spans.items())
    pool_start = sorted_spans[0][0]
    last_end = sorted_spans[-1][1]

    for i in range(len(sorted_spans) - 1):
        cur_end = sorted_spans[i][1]
        nxt_start = sorted_spans[i + 1][0]
        if nxt_start > cur_end and any(b != 0 for b in data[cur_end:nxt_start]):
            raise ValueError(f"Non-zero data found between album strings at 0x{cur_end:X}..0x{nxt_start:X}.")

    aligned_end = (last_end + 0xF) & ~0xF
    pool_end = aligned_end if (aligned_end <= len(data) and all(b == 0 for b in data[last_end:aligned_end])) else last_end

    return {
        "table_start": table_start,
        "stride": found_stride,
        "count": len(table_offsets),
        "pool_start": pool_start,
        "pool_end": pool_end,
    }


# ==========================================
# SC.AFS SCRIPT COMPILER
# ==========================================
class VridgeCompiler:
    def __init__(self, original_header=None):
        self.scene_base = 0x2880
        self.original_header = original_header
        self.opcodes = []

    def compile_script(self, node_list, output_file="custom_scene.obj"):
        if not self.original_header:
            raise Exception("No original header found! Please Import a valid .OBJ first.")

        binary = bytearray(self.original_header)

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

        with open(output_file, "wb") as f:
            f.write(binary)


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

        top_frame = tk.Frame(self)
        top_frame.pack(pady=5)
        tk.Button(top_frame, text="Load Base Template", command=self.load_template, bg="lightgreen").pack(side=tk.LEFT, padx=5)
        tk.Button(top_frame, text="Import .OBJ", command=self.import_obj, bg="lightyellow").pack(side=tk.LEFT, padx=5)

        list_frame = tk.Frame(self)
        list_frame.pack(pady=8, padx=8, fill=tk.BOTH, expand=True)
        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.listbox = tk.Listbox(list_frame, width=105, yscrollcommand=scrollbar.set, exportselection=False)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.config(command=self.listbox.yview)
        self.listbox.bind("<Double-1>", self.edit_node)
        self.listbox.bind("<Button-3>", self.show_context_menu)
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

            if val == 16:
                flush_text()
                self.nodes.append({"type": "CUSTOM", "codes": [16], "display": "[Layer/Modifier 16]"})
                i += 1
                continue

            if val in (-33, -34):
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

    def move_up(self):
        selection = self.listbox.curselection()
        if not selection or selection[0] == 0:
            return
        idx = selection[0]
        self.nodes[idx], self.nodes[idx - 1] = self.nodes[idx - 1], self.nodes[idx]
        self.refresh_listbox(idx - 1)

    def move_down(self):
        selection = self.listbox.curselection()
        if not selection or selection[0] == len(self.nodes) - 1:
            return
        idx = selection[0]
        self.nodes[idx], self.nodes[idx + 1] = self.nodes[idx + 1], self.nodes[idx]
        self.refresh_listbox(idx + 1)

    def delete_node(self):
        selection = self.listbox.curselection()
        if not selection:
            return
        idx = selection[0]
        del self.nodes[idx]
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
        cmd_win.geometry("400x250")
        cmd_win.transient(self.root)
        cmd_win.grab_set()
        cmd_win.focus_force()

        tk.Label(cmd_win, text="Select Engine Command:").pack(pady=5)

        cmd_combo = ttk.Combobox(cmd_win, values=list(UI_COMMAND_MAP.keys()), width=35, state="readonly")
        cmd_combo.pack(pady=5)
        cmd_combo.set(list(UI_COMMAND_MAP.keys())[0])

        tk.Label(cmd_win, text="Arguments (comma separated integers):").pack(pady=5)
        arg_entry = tk.Entry(cmd_win, width=40)
        arg_entry.pack(pady=5)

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
                    self.refresh_listbox(idx)
                else:
                    self.nodes.append(new_node)
                    self.refresh_listbox(len(self.nodes) - 1)

                cmd_win.destroy()
            except ValueError:
                messagebox.showerror("Error", "Arguments must be integers or hex.", parent=cmd_win)

        tk.Button(cmd_win, text="Add to Script", command=insert_command, bg="lightblue").pack(pady=10)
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

    def load_template(self):
        self.nodes.clear()
        self.listbox.delete(0, tk.END)
        template_shorts = [
            -4, -14, -8, 8, -153, 0,
            16, -19, -4, -66, 174, 16, -7, 8, -12, 120, -8, 8, -15, -8, 8, -153, 0,
        ]
        self._decode_shorts_to_nodes(template_shorts)

    def import_obj(self):
        filepath = filedialog.askopenfilename(filetypes=[("PS2 Object Files", "*.obj")], parent=self.root)
        if not filepath:
            return

        with open(filepath, "rb") as f:
            data = f.read()

        scene_base = 0x2880
        if len(data) <= scene_base:
            return

        inline_size = struct.unpack("<I", data[scene_base : scene_base + 4])[0]
        bytecode_start = scene_base + inline_size
        self.original_header = bytearray(data[:bytecode_start])

        self.jump_targets = {}
        self.mc_targets = {}

        mc_offset_rel = struct.unpack("<I", data[0x88:0x8C])[0]
        mc_offset_ptr = 0x80 + mc_offset_rel
        mc_block_count = struct.unpack("<I", data[0x8C:0x90])[0]

        if mc_offset_ptr > 0x90 and mc_block_count > 0:
            current_mc = mc_offset_ptr
            for m in range(mc_block_count):
                if current_mc >= scene_base:
                    break

                mc_id_val = struct.unpack("<I", data[current_mc : current_mc + 4])[0]

                for opt in range(7):
                    opt_pos = current_mc + 4 + (opt * 4)
                    if opt_pos + 4 <= scene_base:
                        v_rel = struct.unpack("<I", data[opt_pos : opt_pos + 4])[0]
                        if v_rel > 0:
                            idx_in_shorts = (scene_base + v_rel - bytecode_start) // 2
                            if idx_in_shorts not in self.mc_targets:
                                self.mc_targets[idx_in_shorts] = []
                            self.mc_targets[idx_in_shorts].append((m, opt, mc_id_val))
                current_mc += 32

        pointer_count = (inline_size - 4) // 4
        for ptr_idx in range(pointer_count):
            ptr_pos = scene_base + 4 + (ptr_idx * 4)
            ptr_val = struct.unpack("<i", data[ptr_pos : ptr_pos + 4])[0]
            if ptr_val > 0:
                idx_in_shorts = (scene_base + ptr_val - bytecode_start) // 2
                if idx_in_shorts not in self.jump_targets:
                    self.jump_targets[idx_in_shorts] = []
                self.jump_targets[idx_in_shorts].append(ptr_idx)

        shorts = []
        for i in range(bytecode_start, len(data), 2):
            if i + 2 <= len(data):
                shorts.append(struct.unpack("<h", data[i : i + 2])[0])

        self.nodes.clear()
        self.listbox.delete(0, tk.END)
        self._decode_shorts_to_nodes(shorts)
        print(f"Imported from {filepath} with custom kanji mapped.")

    def add_text_block(self):
        text_node = {"type": "TEXT_BLOCK", "text": "New Text", "display": "[TEXT] New Text"}
        selection = self.listbox.curselection()
        if selection:
            idx = selection[0] + 1
            self.nodes.insert(idx, text_node)
            self.refresh_listbox(idx)
        else:
            self.nodes.append(text_node)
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
            self.refresh_listbox(idx)
        else:
            self.nodes.append(new_node)
            self.refresh_listbox(len(self.nodes) - 1)

    def add_jump_anchor(self):
        idx_val = simpledialog.askinteger("Jump Anchor", "Enter Jump Index (e.g. 0, 1, 2):", parent=self.root)
        if idx_val is not None:
            new_node = {"type": "JUMP_TARGET", "ptr_index": idx_val, "display": f"=== [SCENE JUMP ANCHOR {idx_val}] ==="}
            selection = self.listbox.curselection()
            if selection:
                idx = selection[0] + 1
                self.nodes.insert(idx, new_node)
                self.refresh_listbox(idx)
            else:
                self.nodes.append(new_node)
                self.refresh_listbox(len(self.nodes) - 1)

    def compile(self):
        if not self.nodes:
            messagebox.showwarning("Warning", "There are no nodes to compile!", parent=self.root)
            return

        filepath = filedialog.asksaveasfilename(
            defaultextension=".obj",
            filetypes=[("PS2 Object Files", "*.obj"), ("All Files", "*.*")],
            title="Save Compiled Script As...",
            parent=self.root,
        )
        if not filepath:
            return

        compiler = VridgeCompiler(original_header=self.original_header)
        try:
            compiler.compile_script(self.nodes, output_file=filepath)
            messagebox.showinfo("Success", f"Compiled successfully!\nSaved to: {filepath}", parent=self.root)
        except Exception as e:
            messagebox.showerror("Compile Error", f"An error occurred:\n{str(e)}", parent=self.root)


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
                    saved_meta = json.load(mf)

            if ext_seg is not None and saved_meta is not None:
                meta = saved_meta
            else:
                try:
                    meta = detect_album_table(data, elf_info, ext_seg)
                    if saved_meta and saved_meta.get("table_start") == meta["table_start"]:
                        meta["pool_end"] = max(meta["pool_end"], saved_meta["pool_end"])
                    with open(meta_path, "w", encoding="utf-8") as mf:
                        json.dump(meta, mf, indent=2)
                except ValueError as detect_err:
                    if saved_meta is not None:
                        meta = saved_meta
                    else:
                        raise detect_err

            items = []

            locked_ids, _ = read_lt_string(data, LOCKED_OFF)
            if locked_ids is not None:
                locked_text = decode_lt_ids(locked_ids)
                items.append({
                    "is_locked": True,
                    "idx": -1,
                    "ptr_off": LOCKED_OFF,
                    "orig_text": locked_text,
                    "text": locked_text,
                })

            for i in range(meta["count"]):
                ptr_off = meta["table_start"] + i * meta["stride"]
                vaddr = struct.unpack_from("<I", data, ptr_off)[0]
                foff = vaddr_to_file(vaddr, load_segs)
                ids, _ = read_lt_string(data, foff)
                if ids is None:
                    raise ValueError(f"Entry #{i + 1} at pointer 0x{ptr_off:X} (RAM 0x{vaddr:08X}) did not decode as LT.BIN text.")
                text = decode_lt_ids(ids)
                items.append({
                    "is_locked": False,
                    "idx": i,
                    "ptr_off": ptr_off,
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
                self.ent_vaddr.delete(0, tk.END)
                self.ent_vaddr.insert(0, f"0x{ext_seg['vaddr']:08X}")

            self.refresh_listbox()
            pool_cap = meta["pool_end"] - meta["pool_start"]
            ext_note = f" | Extended Seg @ 0x{ext_seg['vaddr']:08X}" if ext_seg else ""
            self.lbl_info.config(
                text=(
                    f"Loaded {os.path.basename(path)} | Table: 0x{meta['table_start']:X} "
                    f"({meta['count']} entries) | Orig Pool: 0x{meta['pool_start']:X}-0x{meta['pool_end']:X} ({pool_cap:,}B){ext_note}"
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
            tag = " [SHANALBM EXT]" if (self.ext_seg and ph["idx"] == self.ext_seg["ph_idx"]) else ""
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
            self.lbl_entry.config(text=f"Selected: [LOCKED] @ 0x{LOCKED_OFF:X} (in-place, max 11 chars)")
        else:
            self.lbl_entry.config(text=f"Selected Entry: #{item['idx'] + 1:03d}  (Ptr @ 0x{item['ptr_off']:X})")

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
                f"The [LOCKED] text at 0x{LOCKED_OFF:X} is fixed in place (max 11 characters).\n"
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
        cap = self.meta["pool_end"] - self.meta["pool_start"]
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
        cap = self.meta["pool_end"] - self.meta["pool_start"]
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
            pool_start = self.meta["pool_start"]
            pool_end = self.meta["pool_end"]
            cap = pool_end - pool_start

            if len(ext_pool) > 0 and not self.var_extend.get():
                messagebox.showerror(
                    "Pool Overflow",
                    f"Text overflows the original {cap:,}-byte pool by {len(ext_pool):,} bytes.\n"
                    "Check 'Extend SLPS if overflow' (or shorten titles) to save.",
                    parent=self.root,
                )
                return

            e_phoff = self.elf_info["e_phoff"]
            e_phentsize = self.elf_info["e_phentsize"]
            if self.ext_seg is not None:
                orig_eof = self.ext_seg["orig_eof"]
                base_phnum = self.elf_info["e_phnum"] - 1
                base_load_segs = [s for s in self.elf_info["load_segs"] if s["idx"] != self.ext_seg["ph_idx"]]
                out_data = bytearray(self.slps_data[:orig_eof])
                old_ph_off = e_phoff + base_phnum * e_phentsize
                out_data[old_ph_off : old_ph_off + e_phentsize] = b"\x00" * e_phentsize
                struct.pack_into("<H", out_data, 0x2C, base_phnum)
            else:
                orig_eof = len(self.slps_data)
                base_phnum = self.elf_info["e_phnum"]
                base_load_segs = list(self.elf_info["load_segs"])
                out_data = bytearray(self.slps_data)

            if locked_blob is not None:
                out_data[LOCKED_OFF : LOCKED_OFF + LOCKED_CAP] = locked_blob + b"\x00" * (LOCKED_CAP - len(locked_blob))

            out_data[pool_start:pool_end] = orig_pool + b"\x00" * (cap - len(orig_pool))

            ext_vaddr = None
            if len(ext_pool) > 0:
                try:
                    ext_vaddr = int(self.ent_vaddr.get().strip(), 0)
                except ValueError:
                    raise ValueError("Overflow RAM address must be a valid hex address (e.g. 0x01F00000).")

                if ext_vaddr % 16 != 0:
                    raise ValueError("Overflow RAM address must be 16-byte aligned (end in 0).")
                if not (0x00100000 <= ext_vaddr < 0x01FC0000):
                    raise ValueError("Overflow RAM address must be between 0x00100000 and 0x01FC0000.")

                ext_blob = EXT_MAGIC + struct.pack("<II", orig_eof, 0) + ext_pool
                if len(ext_blob) % 16 != 0:
                    ext_blob += b"\x00" * (16 - (len(ext_blob) % 16))

                for seg in base_load_segs:
                    seg_start = seg["vaddr"]
                    seg_end = seg["vaddr"] + seg["memsz"]
                    if not (ext_vaddr + len(ext_blob) <= seg_start or ext_vaddr >= seg_end):
                        raise ValueError(
                            f"Overflow RAM 0x{ext_vaddr:08X} overlaps existing ELF segment "
                            f"0x{seg_start:08X}..0x{seg_end:08X}."
                        )

                new_ph_off = e_phoff + base_phnum * e_phentsize
                min_p_offset = min(seg["offset"] for seg in base_load_segs if seg["offset"] > 0)
                if new_ph_off + e_phentsize > min_p_offset or any(b != 0 for b in out_data[new_ph_off : new_ph_off + e_phentsize]):
                    raise ValueError(
                        f"No free 32-byte slot in the ELF Program Header table at 0x{new_ph_off:X} "
                        f"(first segment starts at 0x{min_p_offset:X})."
                    )

                ext_file_off = (len(out_data) + 0xF) & ~0xF
                if ext_file_off > len(out_data):
                    out_data.extend(b"\x00" * (ext_file_off - len(out_data)))
                out_data.extend(ext_blob)

                struct.pack_into(
                    "<8I", out_data, new_ph_off,
                    1, ext_file_off, ext_vaddr, ext_vaddr,
                    len(ext_blob), len(ext_blob), 4, 0x10,
                )
                struct.pack_into("<H", out_data, 0x2C, base_phnum + 1)

            for item in self.items:
                if item["is_locked"]:
                    continue
                which, rel_off = ptr_map[item["idx"]]
                if which == "orig":
                    new_vaddr = file_to_vaddr(pool_start + rel_off, base_load_segs)
                else:
                    new_vaddr = ext_vaddr + EXT_HDR_SIZE + rel_off
                struct.pack_into("<I", out_data, item["ptr_off"], new_vaddr)

            bak_path = self.slps_path + ".bak"
            if not os.path.exists(bak_path):
                shutil.copy2(self.slps_path, bak_path)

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
                    f"SLPS file size unchanged ({len(out_data):,} bytes)."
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


if __name__ == "__main__":
    app = VridgeEditor()
    app.mainloop()