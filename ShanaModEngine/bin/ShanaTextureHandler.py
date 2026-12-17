import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from PIL import Image, ImageTk
import struct
import os
import json

# ==========================================
# CORE VRIDGE ALGORITHMS & HELPERS
# ==========================================

def swizzle_index(p: int) -> int:
    """Standard PS2 8bpp Palette Swizzling"""
    return (p & 231) + ((p & 8) << 1) + ((p & 16) >> 1)

def decompress_vridge_lzss(comp_data, expected_size):
    out = bytearray()
    window = bytearray(4096)
    dict_pos = 0xFEE
    pos = 4 
    
    while len(out) < expected_size and pos < len(comp_data):
        flags = comp_data[pos]
        pos += 1
        for bit in range(8):
            if len(out) >= expected_size: break
            if flags & (1 << bit):
                if pos >= len(comp_data): break
                c = comp_data[pos]
                pos += 1
                out.append(c)
                window[dict_pos] = c
                dict_pos = (dict_pos + 1) % 4096
            else:
                if pos + 1 >= len(comp_data): break
                b1 = comp_data[pos]
                b2 = comp_data[pos+1]
                pos += 2
                offset = b1 | ((b2 & 0xF0) << 4)
                match_len = (b2 & 0x0F) + 3
                for _ in range(match_len):
                    c = window[offset]
                    out.append(c)
                    window[dict_pos] = c
                    dict_pos = (dict_pos + 1) % 4096
                    offset = (offset + 1) % 4096
                    if len(out) >= expected_size: break
    return bytes(out)

def compress_vridge_lzss(data: bytes) -> bytes:
    out = bytearray()
    window = bytearray(4096)
    window_valid = [False] * 4096 
    dict_pos = 0xFEE 
    i = 0
    size = len(data)
    
    while i < size:
        flags = 0
        tokens = bytearray()
        for bit in range(8):
            if i >= size: break
            best_len = 0
            best_loc = 0
            if i + 3 <= size:
                max_len = min(18, size - i)
                search_window = window + window[:18] 
                valid_window = window_valid + window_valid[:18]
                for try_len in range(max_len, 2, -1):
                    target = data[i:i+try_len]
                    pos = search_window.find(target)
                    while pos != -1 and pos < 4096:
                        if all(valid_window[pos : pos + try_len]):
                            if (dict_pos - pos) % 4096 >= try_len:
                                best_len = try_len
                                best_loc = pos
                                break
                        pos = search_window.find(target, pos + 1)
                    if best_len > 0: break
            
            if best_len >= 3:
                b1 = best_loc & 0xFF
                b2 = ((best_loc >> 4) & 0xF0) | (best_len - 3)
                tokens.append(b1)
                tokens.append(b2)
                for b in range(best_len):
                    window[dict_pos] = data[i + b]
                    window_valid[dict_pos] = True
                    dict_pos = (dict_pos + 1) % 4096
                i += best_len
            else:
                flags |= (1 << bit)
                tokens.append(data[i])
                window[dict_pos] = data[i]
                window_valid[dict_pos] = True
                dict_pos = (dict_pos + 1) % 4096
                i += 1
        out.append(flags)
        out.extend(tokens)
    return bytes(out)

def get_2bpp_index(color_value):
    """Safely snaps grayscale values to the PS2 font's 4-color palette"""
    if color_value < 42: return 0        
    elif color_value < 128: return 1     
    elif color_value < 212: return 2     
    else: return 3                       

def decode_character_obj_atlas(data: bytes):
    """Decodes palette, MAP header metadata, and RGBA VRAM atlas directly from a SP/BU .obj."""
    if len(data) < 0x1808 or data[0x400:0x404] != b"MAP\x00":
        raise ValueError("Selected .obj does not contain a valid MAP header at 0x400.")

    num_tiles = struct.unpack_from("<H", data, 0x406)[0]
    tile_w, tile_h = struct.unpack_from("<HH", data, 0x408)
    dest_rows, dest_cols = struct.unpack_from("<HH", data, 0x40C)
    anchor_1a, vram_w, vram_h = struct.unpack_from("<HHH", data, 0x41A)
    base_y_offset = struct.unpack_from("<H", data, 0x422)[0] // 16

    if vram_w <= 0 or tile_w <= 0 or tile_h <= 0:
        raise ValueError(f"Invalid MAP dimensions (VRAM W={vram_w}, Tile={tile_w}x{tile_h}).")

    pal_data = data[0:1024]
    pal_bytes = []
    for i in range(256):
        r, g, b, a = struct.unpack_from("<BBBB", pal_data, swizzle_index(i) * 4)
        pc_a = min(255, round((a / 128.0) * 255.0))
        pal_bytes.append(bytes((r, g, b, pc_a)))

    table_base = 0x1800
    num_sections = struct.unpack_from("<I", data, table_base)[0]
    full_pixels = bytearray()
    for i in range(num_sections):
        part_off_rel = struct.unpack_from("<I", data, table_base + 4 + i * 4)[0]
        part_off_abs = table_base + part_off_rel
        uncomp_size = struct.unpack_from("<I", data, part_off_abs)[0]
        full_pixels.extend(decompress_vridge_lzss(data[part_off_abs:], uncomp_size))

    height = max(vram_h, len(full_pixels) // vram_w)
    needed = vram_w * height
    if len(full_pixels) < needed:
        full_pixels.extend(b"\x00" * (needed - len(full_pixels)))

    rgba_buf = b"".join(pal_bytes[idx] for idx in full_pixels[:needed])
    atlas = Image.frombytes("RGBA", (vram_w, height), rgba_buf)

    meta = {
        "num_tiles": num_tiles,
        "tile_w": tile_w,
        "tile_h": tile_h,
        "dest_rows": dest_rows,
        "dest_cols": dest_cols,
        "anchor_1a": anchor_1a,
        "vram_w": vram_w,
        "vram_h": height,
        "base_y_offset": base_y_offset,
    }
    return atlas, meta

SLPS_SPRITE_EXT_MAGIC = b"SHSP"
SLPS_SPRITE_EXT_VADDR = 0x01E80000  # High EE RAM (safe above heap, below 32MB stack)
SLPS_MAX_POSES = 512
SLPS_MAX_SPRITES = 512

SLPS_SPRITE_META = {
    "BU": {
        "stock_poses": 88,
        "stock_sprites": 152,
        "sec_xrefs": [(0x001B1AC8, 0x001B1AD0)],
        "sub_xrefs": [(0x001B1E04, 0x001B1E0C)],
        "t44_xrefs": [
            (0x001AE500, 0x001AE508),
            (0x001AE668, 0x001AE670),
            (0x001B1AE4, 0x001B1AEC),
            (0x001B1DF4, 0x001B1DFC),
        ],
        "cap_sites": [0x001AD998, 0x001B186C, 0x001B1DE4, 0x001BD120],
    },
    "SP": {
        "stock_poses": 81,
        "stock_sprites": 136,
        "sec_xrefs": [(0x001B1ABC, 0x001B1AF4)],
        "sub_xrefs": [(0x001B1EA8, 0x001B1EB0)],
        "t44_xrefs": [
            (0x001AE428, 0x001AE430),
            (0x001AE5B8, 0x001AE5C0),
            (0x001B1ADC, 0x001B1AFC),
            (0x001B1E98, 0x001B1EA0),
        ],
        "cap_sites": [
            0x001AC3B0, 0x001ACC0C, 0x001ACC18, 0x001AD9A4, 0x001AD9B0,
            0x001B187C, 0x001B1E88, 0x001BD010, 0x001BD090,
        ],
    },
}

def ensure_sprite_tables_relocated(data: bytearray):
    """One-time hardware-safe ELF PT_LOAD expansion keeping e_phoff at 0x34."""
    segs = parse_elf_load_segs(data)
    if find_sprite_ext_header(data, segs) is not None:
        return

    bu_info = get_slps_sprite_table_info(data, "BU")
    sp_info = get_slps_sprite_table_info(data, "SP")

    # 1. Build new segment payload BEFORE shifting ELF file offsets
    off_bu_sec = 0x40
    off_bu_sub = off_bu_sec + SLPS_MAX_POSES * 4
    off_bu_t44 = off_bu_sub + SLPS_MAX_POSES * 4
    off_sp_sec = off_bu_t44 + SLPS_MAX_SPRITES * 44
    off_sp_sub = off_sp_sec + SLPS_MAX_POSES * 4
    off_sp_t44 = off_sp_sub + SLPS_MAX_POSES * 4
    seg_size = (off_sp_t44 + SLPS_MAX_SPRITES * 44 + 0x7F) & ~0x7F

    blob = bytearray(seg_size)
    struct.pack_into(
        "<4s4H", blob, 0x00, SLPS_SPRITE_EXT_MAGIC,
        bu_info["pose_count"], sp_info["pose_count"],
        bu_info["sprite_count"], sp_info["sprite_count"],
    )
    blob[off_bu_sec:off_bu_sec + bu_info["pose_count"] * 4] = data[bu_info["sec_foff"]:bu_info["sec_foff"] + bu_info["pose_count"] * 4]
    blob[off_bu_sub:off_bu_sub + bu_info["pose_count"] * 4] = data[bu_info["sub_foff"]:bu_info["sub_foff"] + bu_info["pose_count"] * 4]
    blob[off_bu_t44:off_bu_t44 + bu_info["sprite_count"] * 44] = data[bu_info["t44_foff"]:bu_info["t44_foff"] + bu_info["sprite_count"] * 44]

    blob[off_sp_sec:off_sp_sec + sp_info["pose_count"] * 4] = data[sp_info["sec_foff"]:sp_info["sec_foff"] + sp_info["pose_count"] * 4]
    blob[off_sp_sub:off_sp_sub + sp_info["pose_count"] * 4] = data[sp_info["sub_foff"]:sp_info["sub_foff"] + sp_info["pose_count"] * 4]
    blob[off_sp_t44:off_sp_t44 + sp_info["sprite_count"] * 44] = data[sp_info["t44_foff"]:sp_info["t44_foff"] + sp_info["sprite_count"] * 44]

    # 2. Make room right after existing program headers (keeps e_phoff at 0x34)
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

    if needed_end > min_seg_off:
        # Shift file payloads by a multiple of 0x80 (128B) so PS2 alignment stays intact
        shift = (((needed_end - min_seg_off) + 0x7F) // 0x80) * 0x80
        data[min_seg_off:min_seg_off] = b"\x00" * shift

        # Bump p_offset on every existing program header
        for i in range(e_phnum):
            ph_pos = e_phoff + i * e_phentsize
            p_off = struct.unpack_from("<I", data, ph_pos + 4)[0]
            if p_off >= min_seg_off:
                struct.pack_into("<I", data, ph_pos + 4, p_off + shift)

        # Bump section header table offsets if present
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

    # 3. Append new segment aligned to 0x80 (128B) and write its PT_LOAD at e_phoff
    if len(data) % 0x80:
        data.extend(b"\x00" * (0x80 - (len(data) % 0x80)))
    new_seg_foff = len(data)
    data.extend(blob)

    new_phdr = struct.pack(
        "<8I",
        1,                      # p_type = PT_LOAD
        new_seg_foff,           # p_offset (128B aligned)
        SLPS_SPRITE_EXT_VADDR,  # p_vaddr = 0x01E80000
        SLPS_SPRITE_EXT_VADDR,  # p_paddr = 0x01E80000
        seg_size,               # p_filesz
        seg_size,               # p_memsz
        6,                      # p_flags = PF_R | PF_W
        0x80,                   # p_align = 128B PS2 EE standard
    )
    data[e_phoff + e_phnum * e_phentsize : e_phoff + (e_phnum + 1) * e_phentsize] = new_phdr
    struct.pack_into("<H", data, 0x2C, e_phnum + 1)

    # 4. Repoint all 12 MIPS lui/addiu table references using updated segment offsets
    new_segs = parse_elf_load_segs(data)
    repoints = [
        ("BU", "sec_xrefs", SLPS_SPRITE_EXT_VADDR + off_bu_sec),
        ("BU", "sub_xrefs", SLPS_SPRITE_EXT_VADDR + off_bu_sub),
        ("BU", "t44_xrefs", SLPS_SPRITE_EXT_VADDR + off_bu_t44),
        ("SP", "sec_xrefs", SLPS_SPRITE_EXT_VADDR + off_sp_sec),
        ("SP", "sub_xrefs", SLPS_SPRITE_EXT_VADDR + off_sp_sub),
        ("SP", "t44_xrefs", SLPS_SPRITE_EXT_VADDR + off_sp_t44),
    ]
    for stype, key, target_va in repoints:
        for lui_va, addiu_va in SLPS_SPRITE_META[stype][key]:
            patch_mips_lui_addiu(data, new_segs, lui_va, addiu_va, target_va)
    # Cap SetupHeap() at SLPS_SPRITE_EXT_VADDR (0x01E80000) so malloc/sbrk never overlaps our segment
    # Replace the hardcoded 0x00352B80 line with:
    cur_heap_base = read_mips_lui_addiu(data, new_segs, 0x001001D0, 0x001001D8)
    patch_mips_lui_addiu(data, new_segs, 0x001001D4, 0x001001DC, SLPS_SPRITE_EXT_VADDR - cur_heap_base)

def parse_elf_load_segs(data: bytes):
    if len(data) < 0x34 or data[:4] != b"\x7fELF":
        raise ValueError("Not a valid PS2 ELF file.")
    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    segs = []
    for i in range(e_phnum):
        p_type, p_off, p_vaddr, _, p_filesz, p_memsz, _, _ = struct.unpack_from("<8I", data, e_phoff + i * e_phentsize)
        if p_type == 1:
            segs.append((p_vaddr, p_off, p_filesz, p_memsz))
    return segs

def elf_vaddr_to_file(vaddr: int, segs):
    for p_vaddr, p_off, p_filesz, _ in segs:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_off + (vaddr - p_vaddr)
    return None

def read_mips_lui_addiu(data: bytes, segs, lui_va: int, addiu_va: int) -> int:
    hi = struct.unpack_from("<I", data, elf_vaddr_to_file(lui_va, segs))[0] & 0xFFFF
    lo = struct.unpack_from("<I", data, elf_vaddr_to_file(addiu_va, segs))[0] & 0xFFFF
    slo = lo - 0x10000 if (lo & 0x8000) else lo
    return ((hi << 16) + slo) & 0xFFFFFFFF

def patch_mips_lui_addiu(data: bytearray, segs, lui_va: int, addiu_va: int, target_va: int):
    lo = target_va & 0xFFFF
    hi = ((target_va >> 16) + (1 if lo >= 0x8000 else 0)) & 0xFFFF
    hi_off = elf_vaddr_to_file(lui_va, segs)
    lo_off = elf_vaddr_to_file(addiu_va, segs)
    w_hi = (struct.unpack_from("<I", data, hi_off)[0] & 0xFFFF0000) | hi
    w_lo = (struct.unpack_from("<I", data, lo_off)[0] & 0xFFFF0000) | lo
    struct.pack_into("<I", data, hi_off, w_hi)
    struct.pack_into("<I", data, lo_off, w_lo)

def find_sprite_ext_header(data: bytes, segs):
    """Returns (seg_vaddr, seg_foff, bu_poses, sp_poses, bu_sprites, sp_sprites) or None."""
    for p_vaddr, p_off, p_filesz, _ in segs:
        if p_filesz >= 0x40 and data[p_off:p_off + 4] == SLPS_SPRITE_EXT_MAGIC:
            bu_p, sp_p, bu_s, sp_s = struct.unpack_from("<4H", data, p_off + 4)
            return p_vaddr, p_off, bu_p, sp_p, bu_s, sp_s
    return None

def get_slps_sprite_table_info(data: bytes, sprite_type: str):
    segs = parse_elf_load_segs(data)
    meta = SLPS_SPRITE_META[sprite_type]
    sec_va = read_mips_lui_addiu(data, segs, *meta["sec_xrefs"][0])
    sub_va = read_mips_lui_addiu(data, segs, *meta["sub_xrefs"][0])
    t44_va = read_mips_lui_addiu(data, segs, *meta["t44_xrefs"][0])
    sprite_count = struct.unpack_from("<I", data, elf_vaddr_to_file(meta["cap_sites"][0], segs))[0] & 0xFFFF
    ext = find_sprite_ext_header(data, segs)
    if ext:
        pose_count = ext[2] if sprite_type == "BU" else ext[3]
    else:
        pose_count = meta["stock_poses"]
    return {
        "segs": segs,
        "sec_va": sec_va, "sec_foff": elf_vaddr_to_file(sec_va, segs),
        "sub_va": sub_va, "sub_foff": elf_vaddr_to_file(sub_va, segs),
        "t44_va": t44_va, "t44_foff": elf_vaddr_to_file(t44_va, segs),
        "pose_count": pose_count,
        "sprite_count": sprite_count,
        "relocated": ext is not None,
    }

# ==========================================
# MAIN ULTIMATE STUDIO GUI
# ==========================================

class VridgeUltimateStudio(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana Texture Studio")
        self.geometry("1050x780")
        
        import ctypes
        myappid = 'shana.graphics'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        
        icon_path= os.path.join(os.path.dirname(os.path.abspath(__file__)), "mea.ico")
        if os.path.exists(icon_path):
            self.iconbitmap(icon_path)
        
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        
        self.tab_pr = ttk.Frame(self.notebook)
        self.tab_bg = ttk.Frame(self.notebook)
        self.tab_chr = ttk.Frame(self.notebook)
        self.tab_font = ttk.Frame(self.notebook)
        self.tab_pt = ttk.Frame(self.notebook)
        
        self.notebook.add(self.tab_pr, text="PR.bin UI Graphics")
        self.notebook.add(self.tab_bg, text="Backgrounds (.obj)")
        self.notebook.add(self.tab_chr, text="Characters (SP/BU)")
        self.notebook.add(self.tab_font, text="LT.bin Font (2bpp)")
        self.notebook.add(self.tab_pt, text="PT.AFS Graphics")
        
        self.init_pr_tab()
        self.init_bg_tab()
        self.init_chr_tab()
        self.init_font_tab()
        self.init_pt_tab()

    # --- COMMON BROWSE HELPERS ---
    def browse_file(self, entry_widget, filetypes):
        p = filedialog.askopenfilename(filetypes=filetypes)
        if p:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, p)

    def browse_save(self, entry_widget, filetypes):
        p = filedialog.asksaveasfilename(defaultextension=".obj", filetypes=filetypes)
        if p:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, p)

    # ------------------------------------------
    # TAB 1: PR.BIN UI GRAPHICS
    # ------------------------------------------
    def init_pr_tab(self):
        self.current_pixels = None
        self.current_palette = None
        self.current_image = None
        self.bin_path = ""
        self.scanned_files = []
        self.map_file = "pr_palette_map.json"
        
        self.PALETTE_BASE = 0x227200
        self.PALETTE_STRIDE = 0x100

        # Hardcoded mapped palettes from pal_off.txt
        self.hardcoded_palettes = [
            ("0x225800", "4bpp"), ("0x225900", "4bpp"), ("0x225a00", "8bpp"), ("0x225e00", "8bpp"),
            ("0x226200", "8bpp"), ("0x226600", "8bpp"), ("0x226a00", "8bpp"), ("0x226e00", "8bpp"),
            ("0x227200", "4bpp"), ("0x227300", "4bpp"), ("0x227400", "8bpp"), ("0x227800", "4bpp"),
            ("0x227900", "4bpp"), ("0x227a00", "4bpp"), ("0x227b00", "4bpp"), ("0x227c00", "4bpp"),
            ("0x227d00", "4bpp"), ("0x227e00", "4bpp"), ("0x227f00", "4bpp"), ("0x228000", "4bpp"),
            ("0x228100", "4bpp"), ("0x228200", "4bpp"), ("0x228300", "8bpp"), ("0x228700", "8bpp"),
            ("0x228b00", "8bpp"), ("0x228f00", "8bpp"), ("0x229300", "8bpp"), ("0x229700", "8bpp"),
            ("0x229b00", "8bpp"), ("0x229f00", "8bpp"), ("0x22a300", "8bpp"), ("0x22a700", "8bpp"),
            ("0x22ab00", "8bpp"), ("0x22af00", "8bpp"), ("0x22b300", "8bpp"), ("0x22b700", "8bpp"),
            ("0x22bb00", "8bpp"), ("0x22bf00", "4bpp"), ("0x22c000", "8bpp"), ("0x22c400", "8bpp"),
            ("0x22c800", "8bpp"), ("0x22cc00", "8bpp"), ("0x22d000", "8bpp"), ("0x22d400", "8bpp"),
            ("0x22d800", "8bpp"), ("0x22dc00", "8bpp"), ("0x22e000", "8bpp"), ("0x22e400", "8bpp"),
            ("0x22e800", "8bpp"), ("0x22ec00", "8bpp"), ("0x22f000", "8bpp"), ("0x22f400", "4bpp"),
            ("0x22f500", "8bpp"), ("0x22f900", "8bpp"), ("0x22fd00", "8bpp"), ("0x230100", "8bpp"),
            ("0x230500", "8bpp")
        ]
        
        top_frame = tk.LabelFrame(self.tab_pr, text="Step 1: Scan & Load from PR.BIN", padx=10, pady=10)
        top_frame.pack(fill=tk.X, padx=10, pady=5)
        
        tk.Button(top_frame, text="Select PR.BIN", command=self.select_pr_bin).grid(row=0, column=0, padx=5, pady=5)
        self.lbl_bin = tk.Label(top_frame, text="No file selected", width=50, anchor="w")
        self.lbl_bin.grid(row=0, column=1, columnspan=2, padx=5, pady=5)
        
        tk.Button(top_frame, text="Scan Archive Blocks", command=self.scan_pr_archive, bg="thistle").grid(row=0, column=3, padx=5)
        
        tk.Label(top_frame, text="Detected Graphics:").grid(row=1, column=0, pady=5, sticky="e")
        self.cbo_offsets = ttk.Combobox(top_frame, state="readonly", width=50)
        self.cbo_offsets.grid(row=1, column=1, columnspan=2, sticky="w", padx=5)
        self.cbo_offsets.bind("<<ComboboxSelected>>", self.on_graphic_select)
        
        tk.Button(top_frame, text="Load Pixels to RAM", command=self.load_pr_data, bg="lightblue").grid(row=1, column=3, padx=10)
        
        details_frame = tk.Frame(top_frame)
        details_frame.grid(row=2, column=0, columnspan=4, pady=10, sticky="w")
        
        tk.Label(details_frame, text="Gfx Offset:").pack(side=tk.LEFT, padx=5)
        self.lbl_gfx_off = tk.Label(details_frame, text="0x0", fg="blue", width=8, anchor="w")
        self.lbl_gfx_off.pack(side=tk.LEFT)
        
        tk.Label(details_frame, text=" | Max Size:").pack(side=tk.LEFT, padx=5)
        self.lbl_max_size = tk.Label(details_frame, text="0 Bytes", fg="red", width=10, anchor="w")
        self.lbl_max_size.pack(side=tk.LEFT)
        
        # New Palette Dropdown
        tk.Label(details_frame, text=" | Mapped Palette:").pack(side=tk.LEFT, padx=5)
        self.cbo_palettes = ttk.Combobox(details_frame, state="readonly", width=25)
        self.cbo_palettes.pack(side=tk.LEFT, padx=5)
        
        self.palette_display_list = [f"{pal[0]} - {pal[1]}" for pal in self.hardcoded_palettes]
        self.cbo_palettes['values'] = self.palette_display_list
        if self.palette_display_list:
            self.cbo_palettes.current(8) # Defaults to 0x227200
            
        self.cbo_palettes.bind("<<ComboboxSelected>>", self.on_palette_select)

        mid_frame = tk.LabelFrame(self.tab_pr, text="Step 2: Render & Preview", padx=10, pady=10)
        mid_frame.pack(fill=tk.X, padx=10, pady=5)
        
        tk.Label(mid_frame, text="BPP Format:").grid(row=0, column=0, sticky="e")
        self.cbo_bpp = ttk.Combobox(mid_frame, values=["8bpp (256 Colors)", "4bpp (16 Colors)"], state="readonly", width=18)
        self.cbo_bpp.set("4bpp (16 Colors)")
        self.cbo_bpp.grid(row=0, column=1, padx=5)
        
        tk.Label(mid_frame, text="Width (Pixels):").grid(row=0, column=2, sticky="e", padx=5)
        self.ent_width = tk.Entry(mid_frame, width=10)
        self.ent_width.insert(0, "256")
        self.ent_width.grid(row=0, column=3, padx=5)
        
        tk.Button(mid_frame, text="Render Graphic", command=self.render_pr_image, bg="lightgreen").grid(row=0, column=4, padx=10)
        tk.Button(mid_frame, text="Save Palette Mapping", command=self.save_pr_mapping, bg="gold").grid(row=0, column=5, padx=10)
        
        canvas_frame = tk.Frame(self.tab_pr)
        canvas_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)
        
        self.pr_canvas = tk.Canvas(canvas_frame, bg="gray20", cursor="cross")
        self.pr_canvas.pack(fill=tk.BOTH, expand=True)
        
        bot_frame = tk.LabelFrame(self.tab_pr, text="Step 3: Export & Inject", padx=10, pady=10)
        bot_frame.pack(fill=tk.X, padx=10, pady=5)
        
        tk.Button(bot_frame, text="1. Export as RGBA PNG", command=self.export_pr_png).grid(row=0, column=0, padx=5)
        tk.Button(bot_frame, text="2. Import PNG & Auto-Quantize/Inject", command=self.import_and_inject_pr, bg="lightcoral", fg="white").grid(row=0, column=1, padx=20)

    def select_pr_bin(self):
        path = filedialog.askopenfilename(filetypes=[("BIN Files", "*.BIN *.bin")])
        if path:
            self.bin_path = path
            self.lbl_bin.config(text=os.path.basename(path))

    def scan_pr_archive(self):
        if not self.bin_path:
            messagebox.showerror("Error", "Select PR.BIN first.")
            return
        self.scanned_files = []
        try:
            with open(self.bin_path, "rb") as f:
                data = f.read()
            block_start = 0
            palette_idx = 0
            file_idx = 0
            current_pal_offset = self.PALETTE_BASE
            
            user_mappings = {}
            if os.path.exists(self.map_file):
                try:
                    with open(self.map_file, "r") as mf:
                        user_mappings = json.load(mf)
                except: pass
            
            while block_start < self.PALETTE_BASE:
                if block_start + 16 > len(data): break
                num_files = struct.unpack("<I", data[block_start : block_start+4])[0]
                if 0 < num_files < 50:
                    expected_off1 = (num_files * 4 + 8 + 15) & ~15
                    off1 = struct.unpack("<I", data[block_start+4 : block_start+8])[0]
                    if off1 == expected_off1:
                        if current_pal_offset + 256 <= len(data):
                            pal_test = data[current_pal_offset + 64 : current_pal_offset + 256]
                            if pal_test == b'\x00' * 192:
                                detected_bpp = "4bpp (16 Colors)"
                                pal_stride = 0x100
                            else:
                                detected_bpp = "8bpp (256 Colors)"
                                pal_stride = 0x100 
                        else:
                            detected_bpp = "4bpp (16 Colors)"
                            pal_stride = 0x100
                            
                        offsets = []
                        for i in range(num_files):
                            off = struct.unpack("<I", data[block_start + 4 + i*4 : block_start + 8 + i*4])[0]
                            offsets.append(off)
                        end_offset = struct.unpack("<I", data[block_start + 4 + num_files*4 : block_start + 8 + num_files*4])[0]
                        
                        for i in range(num_files):
                            abs_off = block_start + offsets[i]
                            if abs_off == 0x16000: continue
                            if i < num_files - 1:
                                max_size = offsets[i+1] - offsets[i]
                            else:
                                max_size = end_offset - offsets[i]
                                
                            final_pal_offset = current_pal_offset
                            final_bpp = detected_bpp
                            hex_abs_off = hex(abs_off)
                            if hex_abs_off in user_mappings:
                                final_pal_offset = int(user_mappings[hex_abs_off]["pal_offset"], 16)
                                final_bpp = user_mappings[hex_abs_off]["bpp"]
                                
                            self.scanned_files.append({
                                'abs_offset': abs_off, 'max_size': max_size,
                                'pal_offset': final_pal_offset, 'bpp': final_bpp,
                                'block': palette_idx, 'id': file_idx
                            })
                            file_idx += 1
                        current_pal_offset += pal_stride
                        palette_idx += 1
                        block_start = (block_start + end_offset + 0x7FF) & ~0x7FF
                        continue
                block_start += 0x800
                
            if not self.scanned_files:
                messagebox.showinfo("Scan Complete", "No valid blocks found.")
                return
            display_list = [f"[{'*' if hex(f['abs_offset']) in user_mappings else ' '}] Graphic {f['id']:02d} | Block {f['block']:02d} | Gfx: {hex(f['abs_offset'])} | Pal: {hex(f['pal_offset'])}" for f in self.scanned_files]
            self.cbo_offsets['values'] = display_list
            self.cbo_offsets.current(0)
            self.on_graphic_select(None)
            messagebox.showinfo("Scan Complete", f"Found {len(self.scanned_files)} graphics.")
        except Exception as e:
            messagebox.showerror("Scan Error", str(e))

    def on_graphic_select(self, event):
        idx = self.cbo_offsets.current()
        if idx == -1 or not self.scanned_files: return
        
        file_data = self.scanned_files[idx]
        self.lbl_gfx_off.config(text=hex(file_data['abs_offset']))
        self.lbl_max_size.config(text=f"{file_data['max_size']} Bytes")
        self.cbo_bpp.set(file_data['bpp'])
        
        target_hex = hex(file_data['pal_offset']).lower()
        found = False
        
        for i, pal in enumerate(self.hardcoded_palettes):
            if pal[0].lower() == target_hex:
                self.cbo_palettes.current(i)
                found = True
                break
                
        if not found:
            self.cbo_palettes.set(f"{target_hex} - Custom/Unmapped")

    def on_palette_select(self, event=None):
        """Auto-updates the BPP dropdown based on the selected palette."""
        idx = self.cbo_palettes.current()
        if idx != -1:
            bpp = self.hardcoded_palettes[idx][1]
            if bpp == "8bpp":
                self.cbo_bpp.set("8bpp (256 Colors)")
            else:
                self.cbo_bpp.set("4bpp (16 Colors)")

    def save_pr_mapping(self):
        if not self.scanned_files: return
        idx = self.cbo_offsets.current()
        if idx == -1: return
        gfx_hex = hex(self.scanned_files[idx]['abs_offset'])
        
        pal_idx = self.cbo_palettes.current()
        if pal_idx != -1:
            pal_hex = self.hardcoded_palettes[pal_idx][0]
        else:
            pal_hex = self.cbo_palettes.get().split(" - ")[0]
            
        bpp_val = self.cbo_bpp.get()
        
        try: int(pal_hex, 16)
        except ValueError:
            messagebox.showerror("Error", "Invalid Palette Offset hex.")
            return
            
        mapping = {}
        if os.path.exists(self.map_file):
            try:
                with open(self.map_file, "r") as f: mapping = json.load(f)
            except: pass
            
        mapping[gfx_hex] = {"pal_offset": pal_hex, "bpp": bpp_val}
        
        try:
            with open(self.map_file, "w") as f: json.dump(mapping, f, indent=4)
            messagebox.showinfo("Saved", f"Mapped {gfx_hex} to palette {pal_hex}.")
            self.scanned_files[idx]['pal_offset'] = int(pal_hex, 16)
            self.scanned_files[idx]['bpp'] = bpp_val
            
            # Update the * mark in the combobox list
            display_list = list(self.cbo_offsets['values'])
            display_list[idx] = f"[*] Graphic {self.scanned_files[idx]['id']:02d} | Block {self.scanned_files[idx]['block']:02d} | Gfx: {gfx_hex} | Pal: {pal_hex}"
            self.cbo_offsets['values'] = display_list
            self.cbo_offsets.current(idx)
            
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def load_pr_data(self):
        if not self.bin_path or not self.scanned_files:
            messagebox.showerror("Error", "Scan archive first.")
            return
        idx = self.cbo_offsets.current()
        if idx == -1: return
        
        gfx_offset = self.scanned_files[idx]['abs_offset']
        
        pal_idx = self.cbo_palettes.current()
        if pal_idx != -1:
            pal_hex = self.hardcoded_palettes[pal_idx][0]
        else:
            pal_hex = self.cbo_palettes.get().split(" - ")[0]
            
        try: pal_offset = int(pal_hex, 16)
        except ValueError:
            messagebox.showerror("Error", "Invalid Palette Offset.")
            return
            
        bpp_mode = self.cbo_bpp.get()
        pal_size = 1024 if "8bpp" in bpp_mode else 64
        
        try:
            with open(self.bin_path, "rb") as f:
                f.seek(gfx_offset)
                size_header = f.read(4)
                uncompressed_size = struct.unpack("<I", size_header)[0]
                comp_data = size_header + f.read(self.scanned_files[idx]['max_size']) 
                self.current_pixels = decompress_vridge_lzss(comp_data, uncompressed_size)
                f.seek(pal_offset)
                self.current_palette = f.read(pal_size)
            self.render_pr_image()
        except Exception as e:
            messagebox.showerror("Extraction Error", str(e))

    def render_pr_image(self):
        if not self.current_pixels or not self.bin_path: return
        bpp_mode = self.cbo_bpp.get()
        
        try:
            width = int(self.ent_width.get())
            pal_idx = self.cbo_palettes.current()
            if pal_idx != -1:
                pal_hex = self.hardcoded_palettes[pal_idx][0]
            else:
                pal_hex = self.cbo_palettes.get().split(" - ")[0]
            pal_offset = int(pal_hex, 16)
        except:
            messagebox.showerror("Error", "Invalid parameters.")
            return
            
        pal_size = 1024 if "8bpp" in bpp_mode else 64
        try:
            with open(self.bin_path, "rb") as f:
                f.seek(pal_offset)
                self.current_palette = f.read(pal_size)
        except Exception as e:
            messagebox.showerror("Error", str(e))
            return
            
        pixel_data = self.current_pixels
        pal_data = self.current_palette
        
        try:
            if "8bpp" in bpp_mode:
                height = len(pixel_data) // width
                palette = []
                for i in range(256):
                    swiz_i = swizzle_index(i)
                    r, g, b, a = struct.unpack_from("<BBBB", pal_data, swiz_i * 4)
                    palette.append((r, g, b, min(255, int((a / 128.0) * 255.0))))
                img = Image.new("RGBA", (width, height))
                pixels = img.load()
                idx = 0
                for y in range(height):
                    for x in range(width):
                        pixels[x, y] = palette[pixel_data[idx]]
                        idx += 1
            else:
                height = (len(pixel_data) * 2) // width
                palette = []
                for i in range(16):
                    r, g, b, a = struct.unpack_from("<BBBB", pal_data, i * 4)
                    palette.append((r, g, b, min(255, int((a / 128.0) * 255.0))))
                img = Image.new("RGBA", (width, height))
                pixels = img.load()
                idx = 0
                for y in range(height):
                    for x in range(0, width, 2):
                        b_val = pixel_data[idx]
                        pixels[x, y] = palette[b_val & 0x0F]
                        if x + 1 < width: pixels[x+1, y] = palette[b_val >> 4]
                        idx += 1
            self.current_image = img
            self.tk_img = ImageTk.PhotoImage(img)
            self.pr_canvas.delete("all")
            self.pr_canvas.create_image(self.pr_canvas.winfo_width()//2, self.pr_canvas.winfo_height()//2, image=self.tk_img, anchor="center")
        except Exception as e:
            messagebox.showerror("Render Error", str(e))

    def export_pr_png(self):
        if not self.current_image:
            messagebox.showerror("Error", "No rendered image available to export.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".png", filetypes=[("PNG Image", "*.png")])
        if path:
            self.current_image.save(path)
            messagebox.showinfo("Exported", f"RGBA PNG saved successfully to:\n{path}")

    def import_and_inject_pr(self):
        if not self.bin_path or not self.scanned_files: return
        cbo_idx = self.cbo_offsets.current()
        if cbo_idx == -1: return
        
        file_data = self.scanned_files[cbo_idx]
        gfx_offset = file_data['abs_offset']
        max_safe_size = file_data['max_size']
        bpp_mode = self.cbo_bpp.get()
        
        pal_idx = self.cbo_palettes.current()
        if pal_idx != -1:
            pal_hex = self.hardcoded_palettes[pal_idx][0]
        else:
            pal_hex = self.cbo_palettes.get().split(" - ")[0]
            
        try: pal_offset = int(pal_hex, 16)
        except ValueError: return
        
        png_path = filedialog.askopenfilename(filetypes=[("PNG Image", "*.png")])
        if not png_path: return
        
        try:
            img = Image.open(png_path).convert("RGBA")
            flat_data = list(img.getdata())
            
            max_colors = 256 if "8bpp" in bpp_mode else 16
            pal_size = 1024 if "8bpp" in bpp_mode else 64
            
            with open(self.bin_path, "rb") as f:
                f.seek(pal_offset)
                orig_pal_bytes = f.read(pal_size)
                
            allowed_colors = []
            for i in range(max_colors):
                if "8bpp" in bpp_mode:
                    swiz_i = swizzle_index(i)
                    r, g, b, a = struct.unpack_from("<BBBB", orig_pal_bytes, swiz_i * 4)
                else:
                    r, g, b, a = struct.unpack_from("<BBBB", orig_pal_bytes, i * 4)
                pc_a = min(255, int((a / 128.0) * 255.0))
                allowed_colors.append((r, g, b, pc_a))

            transparent_idx = 0
            min_alpha = 255
            for idx, ac in enumerate(allowed_colors):
                if ac[3] < min_alpha:
                    min_alpha = ac[3]
                    transparent_idx = idx

            indexed_pixels = []
            for px in flat_data:
                pr, pg, pb, pa = px
                
                if pa < 10:
                    indexed_pixels.append(transparent_idx)
                    continue

                best_dist = 9999999
                best_idx = 0
                for idx, ac in enumerate(allowed_colors):
                    acr, acg, acb, aca = ac
                    dist = (pr-acr)**2 + (pg-acg)**2 + (pb-acb)**2 + ((pa-aca) * 5)**2
                    if dist < best_dist:
                        best_dist = dist
                        best_idx = idx
                indexed_pixels.append(best_idx)
                
            if "8bpp" in bpp_mode:
                raw_pixels = bytearray(indexed_pixels)
            else:
                raw_pixels = bytearray()
                for i in range(0, len(indexed_pixels), 2):
                    idx1 = indexed_pixels[i]
                    idx2 = indexed_pixels[i+1] if i+1 < len(indexed_pixels) else 0
                    raw_pixels.append((idx2 << 4) | idx1)
                    
            p_bytes = bytes(raw_pixels)
            if self.current_pixels and p_bytes == bytes(self.current_pixels):
                with open(self.bin_path, "rb") as f:
                    f.seek(gfx_offset)
                    orig_size_header = f.read(4)
                    orig_comp_payload = f.read(max_safe_size - 4)
                final_gfx_payload = orig_size_header + orig_comp_payload
            else:
                compressed_pixels = compress_vridge_lzss(bytes(raw_pixels))
                final_gfx_payload = struct.pack("<I", len(raw_pixels)) + compressed_pixels
                
                if len(final_gfx_payload) > max_safe_size:
                    messagebox.showerror("Error", f"Compressed size ({len(final_gfx_payload)} bytes) exceeds allocated space ({max_safe_size} bytes).")
                    return
                elif len(final_gfx_payload) < max_safe_size:
                    final_gfx_payload += b'\x00' * (max_safe_size - len(final_gfx_payload))
                
            with open(self.bin_path, "r+b") as f:
                f.seek(gfx_offset)
                f.write(final_gfx_payload)
                
            messagebox.showinfo("Success", f"Auto-quantized and injected pixels to {hex(gfx_offset)} successfully!")
            self.load_pr_data()
        except Exception as e:
            messagebox.showerror("Injection Error", str(e))

    # ------------------------------------------
    # TAB 2: BACKGROUNDS (.obj Extract & Repack)
    # ------------------------------------------
    def init_bg_tab(self):
        bg_notebook = ttk.Notebook(self.tab_bg)
        bg_notebook.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        self.bg_ext_frame = ttk.Frame(bg_notebook)
        self.bg_pk_frame = ttk.Frame(bg_notebook)
        
        bg_notebook.add(self.bg_ext_frame, text="Extract Background (.obj)")
        bg_notebook.add(self.bg_pk_frame, text="Repack Background (.obj)")
        
        f_ext = tk.LabelFrame(self.bg_ext_frame, text="Extract Background OBJ to PNG", padx=10, pady=10)
        f_ext.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        tk.Label(f_ext, text="Background .obj File:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_bg_ext_obj = tk.Entry(f_ext, width=50)
        self.ent_bg_ext_obj.grid(row=0, column=1, padx=5)
        tk.Button(f_ext, text="Browse...", command=lambda: self.browse_file(self.ent_bg_ext_obj, [("OBJ Files", "*.obj")])).grid(row=0, column=2)
        
        tk.Label(f_ext, text="Canvas Width (Pixels):").grid(row=1, column=0, sticky="e", pady=5)
        self.ent_bg_ext_width = tk.Entry(f_ext, width=15)
        self.ent_bg_ext_width.insert(0, "640")
        self.ent_bg_ext_width.grid(row=1, column=1, sticky="w", padx=5)
        
        tk.Button(f_ext, text="Extract Background PNG", command=self.extract_background, bg="lightblue", font=("Arial", 10, "bold")).grid(row=2, column=1, pady=20)

        f_pk = tk.LabelFrame(self.bg_pk_frame, text="Build Background OBJ from PNG (No Donor Required)", padx=10, pady=10)
        f_pk.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        tk.Label(f_pk, text="Background PNG Image:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_bg_png = tk.Entry(f_pk, width=50)
        self.ent_bg_png.grid(row=0, column=1, padx=5)
        tk.Button(f_pk, text="Browse...", command=lambda: self.browse_file(self.ent_bg_png, [("PNG Image", "*.png")])).grid(row=0, column=2)
        
        tk.Label(f_pk, text="Output .obj Path:").grid(row=1, column=0, sticky="e", pady=5)
        self.ent_bg_out = tk.Entry(f_pk, width=50)
        self.ent_bg_out.grid(row=1, column=1, padx=5)
        tk.Button(f_pk, text="Browse...", command=lambda: self.browse_save(self.ent_bg_out, [("OBJ Files", "*.obj")])).grid(row=1, column=2)
        
        tk.Button(f_pk, text="Build Background OBJ", command=self.repack_background, bg="lightgreen", font=("Arial", 11, "bold")).grid(row=2, column=1, pady=20)

    def extract_background(self):
        obj_path = self.ent_bg_ext_obj.get()
        if not obj_path:
            messagebox.showerror("Error", "Please select a background .obj file.")
            return
        try:
            width = int(self.ent_bg_ext_width.get())
        except ValueError:
            messagebox.showerror("Error", "Invalid canvas width.")
            return
            
        try:
            with open(obj_path, "rb") as f:
                data = f.read()
                
            pal_data = data[0:1024]
            rgb_palette = []
            alpha_palette = []
            for i in range(256):
                swiz_i = swizzle_index(i)
                r, g, b, a = struct.unpack_from("<BBBB", pal_data, swiz_i * 4)
                rgb_palette.extend((r, g, b))
                alpha_palette.append(min(255, round((a / 128.0) * 255.0)))
                
            table_base = 0x1800
            num_sections = struct.unpack("<I", data[table_base:table_base+4])[0]
            
            full_pixels = bytearray()
            for i in range(num_sections):
                part_off_rel = struct.unpack("<I", data[table_base + 4 + (i*4) : table_base + 8 + (i*4)])[0]
                part_off_abs = table_base + part_off_rel
                uncomp_size = struct.unpack("<I", data[part_off_abs : part_off_abs+4])[0]
                comp_chunk_data = data[part_off_abs:]
                dec_chunk = decompress_vridge_lzss(comp_chunk_data, uncomp_size)
                full_pixels.extend(dec_chunk)
                
            height = len(full_pixels) // width
            pixel_bytes = bytes(full_pixels[:width * height])

            # Build an 8-bit Indexed (256-color) PNG directly from the raw PS2 indices
            img = Image.frombytes("P", (width, height), pixel_bytes)
            img.putpalette(rgb_palette)
            
            out_png = os.path.splitext(obj_path)[0] + ".png"
            has_transparency = any(alpha_palette[idx] < 255 for idx in set(pixel_bytes))
            if has_transparency:
                img.save(out_png, transparency=bytes(alpha_palette))
            else:
                img.save(out_png)
                
            messagebox.showinfo("Success", f"Extracted 256-color indexed background successfully!\nSaved to: {out_png}")
        except Exception as e:
            messagebox.showerror("Extraction Error", str(e))

    def repack_background(self):
        png_path = self.ent_bg_png.get().strip()
        output_path = self.ent_bg_out.get().strip()
        
        if not png_path or not output_path:
            messagebox.showerror("Error", "Please select a Background PNG and an Output .obj path.")
            return
            
        try:
            img = Image.open(png_path).convert("RGBA")
            width, height = img.size
            pixels = list(img.getdata())

            unique_colors = list(dict.fromkeys(pixels))
            if len(unique_colors) > 256:
                messagebox.showerror(
                    "Too Many Colors",
                    f"Image has {len(unique_colors)} unique colors! Max is 256.\n\n"
                    "Reduce/index the PNG to 256 colors or fewer before building.\n"
                    "No .obj file was generated."
                )
                return

            color_map = {c: i for i, c in enumerate(unique_colors)}
            while len(unique_colors) < 256:
                unique_colors.append((0, 0, 0, 0))
            indexed_pixels = bytes(color_map[px] for px in pixels)
            
            palette_data = bytearray(1024)
            for i in range(256):
                r, g, b, a = unique_colors[i]
                ps2_a = min(128, round((a / 255.0) * 128.0))
                swiz_i = swizzle_index(i)
                palette_data[swiz_i * 4 + 0] = r
                palette_data[swiz_i * 4 + 1] = g
                palette_data[swiz_i * 4 + 2] = b
                palette_data[swiz_i * 4 + 3] = ps2_a
                
            # Split into stock 0xA000 (40,960 B = 640x64 strip) chunks
            chunk_size = 0xA000
            chunks = [indexed_pixels[i : i + chunk_size] for i in range(0, len(indexed_pixels), chunk_size)]
            num_sections = len(chunks)
                
            compiled_chunks = bytearray()
            offsets = []
            table_size = 4 + ((num_sections + 1) * 4)
            initial_padding = (16 - (table_size % 16)) % 16
            current_offset = table_size + initial_padding
            compiled_chunks.extend(b'\x00' * initial_padding)
            
            for c in chunks:
                compressed_c = compress_vridge_lzss(c)
                payload = struct.pack("<I", len(c)) + compressed_c
                padding_len = (16 - (len(payload) % 16)) % 16
                payload += b'\x00' * padding_len
                offsets.append(current_offset)
                compiled_chunks.extend(payload)
                current_offset += len(payload)
            offsets.append(current_offset)
            
            out_file = bytearray()
            out_file.extend(palette_data)
            out_file.extend(b'\x00' * 0x1400)  # Empty MAP slot (0x400..0x17FF)
            out_file.extend(struct.pack("<I", num_sections))
            for off in offsets:
                out_file.extend(struct.pack("<I", off))
            out_file.extend(compiled_chunks)
            out_file.extend(b'\x00' * 16)
            
            with open(output_path, "wb") as f:
                f.write(out_file)
            messagebox.showinfo(
                "Success",
                f"Background OBJ built successfully!\n"
                f"Size: {width}x{height} | Chunks: {num_sections} | Colors: {len(color_map)}/256\n"
                f"Saved to: {output_path}"
            )
        except Exception as e:
            messagebox.showerror("Background Build Error", str(e))

    # ------------------------------------------
    # TAB 3: CHARACTERS SP/BU (Extract, Unscramble & Pack)
    # ------------------------------------------
    def init_chr_tab(self):
        container = ttk.Notebook(self.tab_chr)
        container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        self.chr_extract_frame = ttk.Frame(container)
        self.chr_unscramble_frame = ttk.Frame(container)
        
        container.add(self.chr_unscramble_frame, text="Unscramble Character")

        self.chr_create_frame = ttk.Frame(container)
        container.add(self.chr_create_frame, text="Create Custom Sprite")

        # --- SUB-TAB 1: UNSCRAMBLE CHARACTER ---
        f_unscr = tk.LabelFrame(self.chr_unscramble_frame, text="Unscramble .obj into Screen-Aligned Body & Expressions PNGs", padx=10, pady=10)
        f_unscr.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        tk.Label(f_unscr, text="Character .obj (Required):").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_unscr_obj = tk.Entry(f_unscr, width=50)
        self.ent_unscr_obj.grid(row=0, column=1, padx=5)
        tk.Button(f_unscr, text="Browse...", command=lambda: self.browse_file(self.ent_unscr_obj, [("OBJ Files", "*.obj")])).grid(row=0, column=2)

        tk.Label(f_unscr, text="Override Atlas PNG (Optional):").grid(row=1, column=0, sticky="e", pady=5)
        self.ent_unscr_atlas = tk.Entry(f_unscr, width=50)
        self.ent_unscr_atlas.grid(row=1, column=1, padx=5)
        tk.Button(f_unscr, text="Browse...", command=lambda: self.browse_file(self.ent_unscr_atlas, [("PNG Image", "*.png")])).grid(row=1, column=2)

        unscr_opts = tk.Frame(f_unscr)
        unscr_opts.grid(row=2, column=1, sticky="w", pady=6)
        self.var_unscr_full_canvas = tk.BooleanVar(value=True)
        tk.Checkbutton(
            unscr_opts, text="Preserve exact 640x448 screen alignment (Recommended)",
            variable=self.var_unscr_full_canvas
        ).pack(anchor="w")
        self.var_unscr_save_atlas = tk.BooleanVar(value=False)
        tk.Checkbutton(
            unscr_opts, text="Also export raw VRAM Atlas PNG",
            variable=self.var_unscr_save_atlas
        ).pack(anchor="w")

        tk.Button(f_unscr, text="Unscramble Character Assets", command=self.unscramble_character, bg="khaki", font=("Arial", 10, "bold")).grid(row=3, column=1, pady=16)

        # --- SUB-TAB 2: CREATE CUSTOM SPRITE FROM SCRATCH ---
        self._build_chr_create_ui(self.chr_create_frame)

    def unscramble_character(self):
        obj_path = self.ent_unscr_obj.get().strip()
        atlas_path = self.ent_unscr_atlas.get().strip()

        if not obj_path:
            messagebox.showerror("Error", "Please select a Character .obj file.")
            return

        try:
            with open(obj_path, "rb") as f:
                data = f.read()

            if atlas_path and os.path.exists(atlas_path):
                _, meta = decode_character_obj_atlas(data)
                atlas = Image.open(atlas_path).convert("RGBA")
            else:
                atlas, meta = decode_character_obj_atlas(data)

            tile_w = meta["tile_w"]
            tile_h = meta["tile_h"]
            vram_w = meta["vram_w"]
            vram_cols = vram_w // tile_w
            base_y_offset = meta["base_y_offset"]
            max_slots = min(max(meta["num_tiles"], meta["dest_rows"] * meta["dest_cols"]), (0x1400 - 0x30) // 4)

            body_canvas = Image.new("RGBA", (640, 448), (0, 0, 0, 0))
            drawn_tiles = 0

            for i in range(max_slots):
                raw_x, raw_y = struct.unpack_from("<hh", data, 0x430 + i * 4)
                if raw_y == -1:  # 0xFFFF sentinel
                    continue

                src_x = (i % vram_cols) * tile_w
                src_y = (i // vram_cols) * tile_h + base_y_offset
                if src_x + tile_w > atlas.width or src_y + tile_h > atlas.height:
                    continue

                dest_x = raw_x // 16
                dest_y = raw_y // 8
                tile = atlas.crop((src_x, src_y, src_x + tile_w, src_y + tile_h))

                # Safely clip tiles to the 640x448 PS2 screen and composite without darkening alpha
                crop_l = max(0, -dest_x)
                crop_t = max(0, -dest_y)
                crop_r = min(tile_w, 640 - dest_x)
                crop_b = min(tile_h, 448 - dest_y)
                if crop_r > crop_l and crop_b > crop_t:
                    sub = tile.crop((crop_l, crop_t, crop_r, crop_b))
                    body_canvas.alpha_composite(sub, (dest_x + crop_l, dest_y + crop_t))
                    drawn_tiles += 1

            bbox = body_canvas.getbbox()
            if not self.var_unscr_full_canvas.get() and bbox:
                body_canvas = body_canvas.crop(bbox)

            base_name = os.path.splitext(obj_path)[0]
            body_out = f"{base_name}_BODY.png"
            body_canvas.save(body_out)
            saved_list = [f"- {body_out} ({body_canvas.width}x{body_canvas.height})"]

            if base_y_offset > 0:
                expr_h = min(base_y_offset, atlas.height)
                expr_canvas = atlas.crop((0, 0, atlas.width, expr_h))
                expr_out = f"{base_name}_EXPRESSIONS.png"
                expr_canvas.save(expr_out)
                saved_list.append(f"- {expr_out} ({expr_canvas.width}x{expr_canvas.height})")

            if self.var_unscr_save_atlas.get():
                atlas_out = f"{base_name}_ATLAS.png"
                atlas.save(atlas_out)
                saved_list.append(f"- {atlas_out} ({atlas.width}x{atlas.height})")

            bbox_note = f"Visible Bounds: ({bbox[0]}, {bbox[1]}) to ({bbox[2]}, {bbox[3]})" if bbox else "Visible Bounds: Empty"
            messagebox.showinfo(
                "Success",
                f"Unscrambled {drawn_tiles} tiles ({tile_w}x{tile_h}) | VRAM: {vram_w}x{meta['vram_h']} | Anchor +0x1A: 0x{meta['anchor_1a']:04X}\n"
                f"{bbox_note}\n\nSaved:\n" + "\n".join(saved_list)
            )
        except Exception as e:
            messagebox.showerror("Unscramble Error", str(e))

    def _build_chr_create_ui(self, parent):
        # 0. Target SLPS_255.99 Executable
        f_slps = tk.LabelFrame(parent, text="0. Target SLPS_255.99 (Auto-Patch Eye/Mouth Table)", padx=8, pady=6)
        f_slps.pack(fill=tk.X, padx=10, pady=(6, 4))

        sr0 = tk.Frame(f_slps)
        sr0.pack(fill=tk.X, pady=2)
        tk.Label(sr0, text="SLPS_255.99:").pack(side=tk.LEFT)
        self.ent_slps_path = tk.Entry(sr0, width=40)
        self.ent_slps_path.pack(side=tk.LEFT, padx=5)
        tk.Button(sr0, text="Browse...", command=self._browse_slps_file).pack(side=tk.LEFT, padx=2)
        tk.Button(sr0, text="Load ID from SLPS", command=self.load_sprite_entry_from_slps, bg="lightblue").pack(side=tk.LEFT, padx=4)
        tk.Button(sr0, text="Find by Pose", command=self.find_sprite_ids_by_pose, bg="lightcyan").pack(side=tk.LEFT, padx=4)
        tk.Button(sr0, text="Write Entry to SLPS", command=self.write_sprite_entry_to_slps, bg="gold").pack(side=tk.LEFT, padx=4)
        tk.Button(sr0, text="Append New ID to SLPS", command=self.append_sprite_entry_to_slps, bg="lightgreen").pack(side=tk.LEFT, padx=4)

        sr1 = tk.Frame(f_slps)
        sr1.pack(fill=tk.X, pady=2)
        self.var_auto_patch_slps = tk.BooleanVar(value=True)
        tk.Checkbutton(sr1, text="Auto-patch SLPS when building .obj", variable=self.var_auto_patch_slps).pack(side=tk.LEFT)
        self.var_append_new_pose = tk.BooleanVar(value=False)
        tk.Checkbutton(sr1, text="Also Append New Pose (.obj)", variable=self.var_append_new_pose).pack(side=tk.LEFT, padx=(10, 4))
        tk.Label(sr1, text="Char ID:").pack(side=tk.LEFT)
        self.ent_slps_char_id = tk.Entry(sr1, width=4)
        self.ent_slps_char_id.insert(0, "1")
        self.ent_slps_char_id.pack(side=tk.LEFT, padx=2)
        self.lbl_slps_status = tk.Label(sr1, text="No SLPS selected (will only export _slps_meta.json)", fg="gray40")
        self.lbl_slps_status.pack(side=tk.RIGHT, padx=6)

        # 1. Input / Output files
        f_io = tk.LabelFrame(parent, text="1. Source PNGs & Output .obj (No Donor Required)", padx=8, pady=6)
        f_io.pack(fill=tk.X, padx=10, pady=4)

        tk.Label(f_io, text="Body PNG (Required):").grid(row=0, column=0, sticky="e", pady=2)
        self.ent_new_body = tk.Entry(f_io, width=58)
        self.ent_new_body.grid(row=0, column=1, padx=5)
        tk.Button(f_io, text="Browse...", command=self._browse_new_body).grid(row=0, column=2)

        tk.Label(f_io, text="Expressions PNG (Optional):").grid(row=1, column=0, sticky="e", pady=2)
        self.ent_new_expr = tk.Entry(f_io, width=58)
        self.ent_new_expr.grid(row=1, column=1, padx=5)
        tk.Button(f_io, text="Browse...", command=self._browse_new_expr).grid(row=1, column=2)

        tk.Label(f_io, text="Output .obj Path:").grid(row=2, column=0, sticky="e", pady=2)
        self.ent_new_out = tk.Entry(f_io, width=58)
        self.ent_new_out.grid(row=2, column=1, padx=5)
        tk.Button(f_io, text="Browse...", command=lambda: self.browse_save(self.ent_new_out, [("OBJ Files", "*.obj")])).grid(row=2, column=2)

        # 2. Format & Screen Placement
        f_cfg = tk.LabelFrame(parent, text="2. Sprite Format & 640x448 Screen Placement", padx=8, pady=6)
        f_cfg.pack(fill=tk.X, padx=10, pady=4)

        r0 = tk.Frame(f_cfg)
        r0.pack(fill=tk.X, pady=2)
        tk.Label(r0, text="Preset:").pack(side=tk.LEFT)
        self.cbo_new_type = ttk.Combobox(r0, state="readonly", width=22, values=[
            "SP (768w, 16x16 tiles)",
            "BU (640w, 32x32 tiles)"
        ])
        self.cbo_new_type.current(0)
        self.cbo_new_type.pack(side=tk.LEFT, padx=5)
        self.cbo_new_type.bind("<<ComboboxSelected>>", self._on_new_preset_change)

        tk.Button(r0, text="Load Preset from Stock .obj...", command=self._load_preset_from_obj, bg="thistle").pack(side=tk.LEFT, padx=8)

        tk.Label(r0, text="VRAM W:").pack(side=tk.LEFT, padx=(10, 2))
        self.ent_new_vw = tk.Entry(r0, width=6); self.ent_new_vw.insert(0, "768"); self.ent_new_vw.pack(side=tk.LEFT)
        tk.Label(r0, text="Tile W:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_new_tw = tk.Entry(r0, width=5); self.ent_new_tw.insert(0, "16"); self.ent_new_tw.pack(side=tk.LEFT)
        tk.Label(r0, text="Tile H:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_new_th = tk.Entry(r0, width=5); self.ent_new_th.insert(0, "16"); self.ent_new_th.pack(side=tk.LEFT)
        tk.Label(r0, text="Anchor +0x1A:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_new_1a = tk.Entry(r0, width=7); self.ent_new_1a.insert(0, "0x0600"); self.ent_new_1a.pack(side=tk.LEFT)

        r1 = tk.Frame(f_cfg)
        r1.pack(fill=tk.X, pady=4)
        self.var_auto_center = tk.BooleanVar(value=True)
        tk.Checkbutton(r1, text="Auto-Center Bottom (640x448)", variable=self.var_auto_center).pack(side=tk.LEFT)
        tk.Label(r1, text=" | Manual Screen X:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_new_sx = tk.Entry(r1, width=6); self.ent_new_sx.insert(0, "0"); self.ent_new_sx.pack(side=tk.LEFT)
        tk.Label(r1, text="Screen Y:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_new_sy = tk.Entry(r1, width=6); self.ent_new_sy.insert(0, "0"); self.ent_new_sy.pack(side=tk.LEFT)

        self.var_save_atlas_preview = tk.BooleanVar(value=True)
        tk.Checkbutton(r1, text="Save Atlas Preview PNG", variable=self.var_save_atlas_preview).pack(side=tk.RIGHT, padx=6)

        # 3. Optional SLPS 44-Byte Face Overlay Metadata
        f_face = tk.LabelFrame(parent, text="3. SLPS_255.99 44-Byte Face Overlay Calculator (Pixel Units)", padx=8, pady=6)
        f_face.pack(fill=tk.X, padx=10, pady=4)

        fr0 = tk.Frame(f_face)
        fr0.pack(fill=tk.X, pady=2)
        self.var_use_face = tk.BooleanVar(value=False)
        tk.Checkbutton(fr0, text="Enable Animated Eyes/Mouth (uses Expressions PNG & +0x1A)", variable=self.var_use_face).pack(side=tk.LEFT)
        tk.Label(fr0, text=" | Pose/Obj ID:").pack(side=tk.LEFT, padx=(10, 2))
        self.ent_slps_pose = tk.Entry(fr0, width=5); self.ent_slps_pose.insert(0, "0"); self.ent_slps_pose.pack(side=tk.LEFT)
        tk.Label(fr0, text="Sprite ID:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_slps_sid = tk.Entry(fr0, width=5); self.ent_slps_sid.insert(0, "0"); self.ent_slps_sid.pack(side=tk.LEFT)

        grid_f = tk.Frame(f_face)
        grid_f.pack(fill=tk.X, pady=4)
        headers = ["Part", "Tex W", "Tex H", "Start U", "Start V", "Frame U Stride", "Screen X", "Screen Y (448p)"]
        for c, h in enumerate(headers):
            tk.Label(grid_f, text=h, font=("Arial", 8, "bold")).grid(row=0, column=c, padx=4)

        self.face_entries = {}
        defaults = {
            "eye":   (100, 60, 0,   0, 100, 328, 100),
            "mouth": (20,  16, 600, 0, 20,  372, 160),
        }
        for r_idx, (key, label) in enumerate([("eye", "Eyes"), ("mouth", "Mouth")], start=1):
            tk.Label(grid_f, text=label).grid(row=r_idx, column=0, padx=4, sticky="e")
            row_ents = []
            for c_idx, val in enumerate(defaults[key], start=1):
                e = tk.Entry(grid_f, width=8)
                e.insert(0, str(val))
                e.grid(row=r_idx, column=c_idx, padx=4, pady=2)
                row_ents.append(e)
            self.face_entries[key] = row_ents

        # 4. Build button + output log
        tk.Button(
            parent, text="Build Custom Sprite .obj + SLPS Entry",
            command=self.create_custom_sprite, bg="lightgreen", font=("Arial", 11, "bold")
        ).pack(pady=8)

        self.txt_new_log = tk.Text(parent, height=7, font=("Consolas", 9), bg="#1e1e1e", fg="#d4d4d4")
        self.txt_new_log.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 8))

    def _browse_new_body(self):
        p = filedialog.askopenfilename(filetypes=[("PNG Image", "*.png")])
        if p:
            self.ent_new_body.delete(0, tk.END)
            self.ent_new_body.insert(0, p)
            if not self.ent_new_out.get():
                self.ent_new_out.insert(0, os.path.splitext(p)[0] + "_custom.obj")

    def _browse_new_expr(self):
        p = filedialog.askopenfilename(filetypes=[("PNG Image", "*.png")])
        if p:
            self.ent_new_expr.delete(0, tk.END)
            self.ent_new_expr.insert(0, p)
            self.var_use_face.set(True)

    def _on_new_preset_change(self, event=None):
        sel = self.cbo_new_type.get()
        if sel.startswith("BU"):
            vw, tw, th, a1a = 640, 32, 32, "0x0A00"
        else:
            vw, tw, th, a1a = 768, 16, 16, "0x0600"
        for ent, val in [
            (self.ent_new_vw, str(vw)),
            (self.ent_new_tw, str(tw)),
            (self.ent_new_th, str(th)),
            (self.ent_new_1a, a1a),
        ]:
            ent.delete(0, tk.END)
            ent.insert(0, val)

    def _load_preset_from_obj(self):
        p = filedialog.askopenfilename(filetypes=[("OBJ Files", "*.obj")])
        if not p:
            return
        try:
            with open(p, "rb") as f:
                hdr = f.read(0x430)[0x400:0x430]
            if hdr[:4] != b"MAP\x00":
                messagebox.showerror("Invalid OBJ", "Selected .obj does not have a MAP header at 0x400.")
                return
            tw, th = struct.unpack_from("<HH", hdr, 0x08)
            anchor_1a, vw = struct.unpack_from("<HH", hdr, 0x1A)
            for ent, val in [
                (self.ent_new_vw, str(vw)),
                (self.ent_new_tw, str(tw)),
                (self.ent_new_th, str(th)),
                (self.ent_new_1a, f"0x{anchor_1a:04X}"),
            ]:
                ent.delete(0, tk.END)
                ent.insert(0, val)
            messagebox.showinfo(
                "Preset Loaded",
                f"Loaded from {os.path.basename(p)}:\nVRAM W={vw}, Tile={tw}x{th}, Anchor +0x1A=0x{anchor_1a:04X}"
            )
        except Exception as e:
            messagebox.showerror("Read Error", str(e))

    def _current_new_sprite_type(self) -> str:
        return "BU" if self.cbo_new_type.get().startswith("BU") else "SP"

    def _refresh_slps_status(self, data: bytes):
        bu = get_slps_sprite_table_info(data, "BU")
        sp = get_slps_sprite_table_info(data, "SP")
        tag = " [Relocated]" if bu["relocated"] else " [Stock]"
        self.lbl_slps_status.config(
            text=f"BU: {bu['sprite_count']} IDs/{bu['pose_count']} poses | SP: {sp['sprite_count']} IDs/{sp['pose_count']} poses{tag}",
            fg="darkgreen",
        )

    def _browse_slps_file(self):
        p = filedialog.askopenfilename(filetypes=[("PS2 Executable", "SLPS_*.* *.*")])
        if not p:
            return
        try:
            with open(p, "rb") as f:
                data = f.read()
            self.ent_slps_path.delete(0, tk.END)
            self.ent_slps_path.insert(0, p)
            self._refresh_slps_status(data)
        except Exception as e:
            messagebox.showerror("SLPS Error", f"Could not parse SLPS_255.99:\n{e}")

    def _build_slps_44b_fields(self, header_1a: int):
        pose_idx = int(self.ent_slps_pose.get(), 0)
        sprite_id = int(self.ent_slps_sid.get(), 0)
        if self.var_use_face.get():
            ew, eh, eu, ev, esu, ex, ey = [int(e.get(), 0) for e in self.face_entries["eye"]]
            mw, mh, mu, mv, msu, mx, my = [int(e.get(), 0) for e in self.face_entries["mouth"]]
            return [
                pose_idx, sprite_id,
                ew * 16, eh * 16, ew * 16, eh * 8, eu * 16, ev * 16, esu * 16, 0, ex * 16, ey * 8 + header_1a,
                mw * 16, mh * 16, mw * 16, mh * 8, mu * 16, mv * 16, msu * 16, 0, mx * 16, my * 8 + header_1a,
            ]
        return [pose_idx, sprite_id] + [0] * 20

    def load_sprite_entry_from_slps(self):
        slps_path = self.ent_slps_path.get().strip()
        if not slps_path or not os.path.exists(slps_path):
            messagebox.showerror("Error", "Select SLPS_255.99 first.")
            return
        try:
            stype = self._current_new_sprite_type()
            sprite_id = int(self.ent_slps_sid.get(), 0)
            anchor_1a = int(self.ent_new_1a.get(), 0)
            with open(slps_path, "rb") as f:
                data = f.read()
            info = get_slps_sprite_table_info(data, stype)
            if not (0 <= sprite_id < info["sprite_count"]):
                messagebox.showerror("Out of Range", f"{stype} Sprite ID must be 0..{info['sprite_count'] - 1}.")
                return

            vals = struct.unpack_from("<22h", data, info["t44_foff"] + sprite_id * 44)
            pose_idx = vals[0]
            self.ent_slps_pose.delete(0, tk.END)
            self.ent_slps_pose.insert(0, str(pose_idx))
            if 0 <= pose_idx < info["pose_count"]:
                char_id, _ = struct.unpack_from("<2h", data, info["sub_foff"] + pose_idx * 4)
                self.ent_slps_char_id.delete(0, tk.END)
                self.ent_slps_char_id.insert(0, str(char_id))

            self.var_use_face.set(vals[2] != 0 or vals[12] != 0)
            eye_px = [vals[2] // 16, vals[3] // 16, vals[6] // 16, vals[7] // 16, vals[8] // 16, vals[10] // 16, (vals[11] - anchor_1a) // 8]
            mouth_px = [vals[12] // 16, vals[13] // 16, vals[16] // 16, vals[17] // 16, vals[18] // 16, vals[20] // 16, (vals[21] - anchor_1a) // 8]
            for ent, v in zip(self.face_entries["eye"], eye_px):
                ent.delete(0, tk.END); ent.insert(0, str(v))
            for ent, v in zip(self.face_entries["mouth"], mouth_px):
                ent.delete(0, tk.END); ent.insert(0, str(v))

            self.txt_new_log.delete("1.0", tk.END)
            self.txt_new_log.insert(
                tk.END,
                f"Loaded {stype} ID {sprite_id} @ 0x{info['t44_va'] + sprite_id * 44:08X} (Pose={pose_idx}).\n"
                f"Eyes (px): W={eye_px[0]} H={eye_px[1]} UV=({eye_px[2]},{eye_px[3]}) Stride={eye_px[4]} Pos=({eye_px[5]},{eye_px[6]})\n"
                f"Mouth(px): W={mouth_px[0]} H={mouth_px[1]} UV=({mouth_px[2]},{mouth_px[3]}) Stride={mouth_px[4]} Pos=({mouth_px[5]},{mouth_px[6]})\n"
            )
        except Exception as e:
            messagebox.showerror("SLPS Load Error", str(e))

    def find_sprite_ids_by_pose(self):
        slps_path = self.ent_slps_path.get().strip()
        if not slps_path or not os.path.exists(slps_path):
            messagebox.showerror("Error", "Select SLPS_255.99 first.")
            return
        try:
            stype = self._current_new_sprite_type()
            target_pose = int(self.ent_slps_pose.get(), 0)
            with open(slps_path, "rb") as f:
                data = f.read()
            info = get_slps_sprite_table_info(data, stype)
            matches = []
            for sid in range(info["sprite_count"]):
                pose_val = struct.unpack_from("<h", data, info["t44_foff"] + sid * 44)[0]
                if pose_val == target_pose:
                    matches.append(sid)
            if not matches:
                messagebox.showinfo("Not Found", f"No {stype} Sprite IDs reference Pose/Obj ID {target_pose}.")
                return

            self.ent_slps_sid.delete(0, tk.END)
            self.ent_slps_sid.insert(0, str(matches[0]))
            self.load_sprite_entry_from_slps()
            self.txt_new_log.insert(
                tk.END,
                f"Pose/Obj ID {target_pose} is used by {stype} Sprite IDs: {matches} (loaded ID {matches[0]}).\n"
            )
        except Exception as e:
            messagebox.showerror("SLPS Lookup Error", str(e))

    def write_sprite_entry_to_slps(self, quiet: bool = False):
        slps_path = self.ent_slps_path.get().strip()
        if not slps_path or not os.path.exists(slps_path):
            if not quiet:
                messagebox.showerror("Error", "Select SLPS_255.99 first.")
            return False
        try:
            stype = self._current_new_sprite_type()
            sprite_id = int(self.ent_slps_sid.get(), 0)
            anchor_1a = int(self.ent_new_1a.get(), 0) if self.var_use_face.get() else 0
            entry_bytes = struct.pack("<22h", *self._build_slps_44b_fields(anchor_1a))

            with open(slps_path, "rb") as f:
                data = bytearray(f.read())
            info = get_slps_sprite_table_info(data, stype)
            if not (0 <= sprite_id < info["sprite_count"]):
                messagebox.showerror(
                    "Out of Range",
                    f"{stype} Sprite ID {sprite_id} exceeds cap ({info['sprite_count']}).\n"
                    "Click 'Append New ID to SLPS' to add a new ID."
                )
                return False

            bak_path = slps_path + ".bak"
            if not os.path.exists(bak_path):
                with open(bak_path, "wb") as bf:
                    bf.write(data)

            foff = info["t44_foff"] + sprite_id * 44
            data[foff:foff + 44] = entry_bytes
            with open(slps_path, "wb") as f:
                f.write(data)

            msg = f"Patched {stype} ID {sprite_id} @ RAM 0x{info['t44_va'] + sprite_id * 44:08X} (file 0x{foff:X})."
            self.txt_new_log.insert(tk.END, msg + "\n")
            if not quiet:
                messagebox.showinfo("SLPS Patched", msg)
            return True
        except Exception as e:
            messagebox.showerror("SLPS Write Error", str(e))
            return False

    def append_sprite_entry_to_slps(self):
        slps_path = self.ent_slps_path.get().strip()
        if not slps_path or not os.path.exists(slps_path):
            messagebox.showerror("Error", "Select SLPS_255.99 first.")
            return
        try:
            stype = self._current_new_sprite_type()
            add_pose = self.var_append_new_pose.get()
            char_id = int(self.ent_slps_char_id.get(), 0)
            anchor_1a = int(self.ent_new_1a.get(), 0) if self.var_use_face.get() else 0

            # If appending a new .obj pose, compute its 2048-byte sector count from the built .obj
            obj_sectors = 0
            if add_pose:
                obj_path = self.ent_new_out.get().strip()
                if not obj_path or not os.path.exists(obj_path):
                    messagebox.showerror("Error", "Build or select the Output .obj file first so its sector size can be registered.")
                    return
                obj_sectors = (os.path.getsize(obj_path) + 2047) // 2048

            with open(slps_path, "rb") as f:
                data = bytearray(f.read())

            bak_path = slps_path + ".bak"
            if not os.path.exists(bak_path):
                with open(bak_path, "wb") as bf:
                    bf.write(data)

            ensure_sprite_tables_relocated(data)
            info = get_slps_sprite_table_info(data, stype)
            segs = info["segs"]
            ext_vaddr, ext_foff, bu_p, sp_p, bu_s, sp_s = find_sprite_ext_header(data, segs)

            new_sprite_id = info["sprite_count"]
            if new_sprite_id >= SLPS_MAX_SPRITES:
                messagebox.showerror("Cap Reached", f"Reached max {SLPS_MAX_SPRITES} {stype} sprite IDs.")
                return

            pose_note = ""
            if add_pose:
                new_pose_idx = info["pose_count"]
                if new_pose_idx >= SLPS_MAX_POSES:
                    messagebox.showerror("Cap Reached", f"Reached max {SLPS_MAX_POSES} {stype} poses.")
                    return
                prev_start, prev_len = struct.unpack_from("<2H", data, info["sec_foff"] + (new_pose_idx - 1) * 4)
                next_start = prev_start + prev_len
                struct.pack_into("<2H", data, info["sec_foff"] + new_pose_idx * 4, next_start, obj_sectors)
                struct.pack_into("<2h", data, info["sub_foff"] + new_pose_idx * 4, char_id, 0)
                self.ent_slps_pose.delete(0, tk.END)
                self.ent_slps_pose.insert(0, str(new_pose_idx))
                if stype == "BU":
                    bu_p += 1
                else:
                    sp_p += 1
                pose_note = f"\nNew Pose #{new_pose_idx} registered in {stype}_SECTORS (start={next_start}, len={obj_sectors} sectors) & {stype}_SUB (Char ID={char_id})."

            # Sync Sprite ID box to the newly appended ID, build 44-byte entry, and write it
            self.ent_slps_sid.delete(0, tk.END)
            self.ent_slps_sid.insert(0, str(new_sprite_id))
            entry_bytes = struct.pack("<22h", *self._build_slps_44b_fields(anchor_1a))
            t44_off = info["t44_foff"] + new_sprite_id * 44
            data[t44_off:t44_off + 44] = entry_bytes

            # Bump all SLPS sprite-ID cap instructions (4 for BU, 9 for SP)
            new_cap = new_sprite_id + 1
            for cap_va in SLPS_SPRITE_META[stype]["cap_sites"]:
                c_off = elf_vaddr_to_file(cap_va, segs)
                w = (struct.unpack_from("<I", data, c_off)[0] & 0xFFFF0000) | (new_cap & 0xFFFF)
                struct.pack_into("<I", data, c_off, w)

            if stype == "BU":
                bu_s = new_cap
            else:
                sp_s = new_cap
            struct.pack_into("<4H", data, ext_foff + 4, bu_p, sp_p, bu_s, sp_s)

            with open(slps_path, "wb") as f:
                f.write(data)

            self._refresh_slps_status(data)
            msg = (
                f"Appended {stype} Sprite ID {new_sprite_id} (new cap = {new_cap}) @ 0x{info['t44_va'] + new_sprite_id * 44:08X}.{pose_note}\n"
                f"Inject your .obj at the end of {stype}.AFS (0x800 aligned) and call ID {new_sprite_id} in your script."
            )
            self.txt_new_log.insert(tk.END, msg + "\n")
            messagebox.showinfo("Appended to SLPS", msg)
        except Exception as e:
            messagebox.showerror("SLPS Append Error", str(e))

    def create_custom_sprite(self):
        body_path = self.ent_new_body.get().strip()
        expr_path = self.ent_new_expr.get().strip()
        out_path = self.ent_new_out.get().strip()

        if not body_path or not out_path:
            messagebox.showerror("Error", "Select a Body PNG and an Output .obj path.")
            return

        try:
            vram_w = int(self.ent_new_vw.get(), 0)
            tile_w = int(self.ent_new_tw.get(), 0)
            tile_h = int(self.ent_new_th.get(), 0)
            anchor_1a_cfg = int(self.ent_new_1a.get(), 0)
            use_face = self.var_use_face.get()
            pose_idx = int(self.ent_slps_pose.get(), 0)
            sprite_id = int(self.ent_slps_sid.get(), 0)
        except ValueError:
            messagebox.showerror("Error", "Invalid numeric parameter in format/SLPS fields.")
            return

        if vram_w <= 0 or tile_w <= 0 or tile_h <= 0 or (vram_w % tile_w) != 0:
            messagebox.showerror("Error", "VRAM Width must be a positive multiple of Tile Width.")
            return

        try:
            body_img = Image.open(body_path).convert("RGBA")
            bw, bh = body_img.size

            if self.var_auto_center.get():
                screen_x = (640 - bw) // 2
                screen_y = 448 - bh
            else:
                screen_x = int(self.ent_new_sx.get(), 0)
                screen_y = int(self.ent_new_sy.get(), 0)

            # Optional expressions strip
            expr_img = None
            base_y_offset = 0
            if expr_path:
                expr_img = Image.open(expr_path).convert("RGBA")
                if expr_img.width > vram_w:
                    messagebox.showerror("Error", f"Expressions PNG width ({expr_img.width}) exceeds VRAM Width ({vram_w}).")
                    return
                base_y_offset = ((expr_img.height + 15) // 16) * 16

            # Slice body into tile_w x tile_h blocks, skipping completely transparent tiles
            active_tiles = []
            for ty in range(0, bh, tile_h):
                for tx in range(0, bw, tile_w):
                    tile = Image.new("RGBA", (tile_w, tile_h), (0, 0, 0, 0))
                    crop = body_img.crop((tx, ty, min(tx + tile_w, bw), min(ty + tile_h, bh)))
                    tile.paste(crop, (0, 0))
                    tdata = list(tile.getdata())
                    has_opaque = any(a > 0 and (r, g, b) != (255, 0, 255) for r, g, b, a in tdata)
                    if has_opaque:
                        raw_x = (screen_x + tx) * 16
                        raw_y = (screen_y + ty) * 8
                        if not (-32768 <= raw_x <= 32767 and -32768 <= raw_y <= 32767):
                            messagebox.showerror("Coordinate Overflow", f"Tile at ({screen_x+tx}, {screen_y+ty}) exceeds signed 16-bit GS range.")
                            return
                        active_tiles.append((tile, raw_x, raw_y))

            num_tiles = len(active_tiles)
            if num_tiles == 0:
                messagebox.showerror("Error", "Body PNG contains no visible pixels.")
                return
            if num_tiles > 1024:
                messagebox.showerror(
                    "Tile Limit Exceeded",
                    f"Body requires {num_tiles} non-empty {tile_w}x{tile_h} tiles, exceeding the PS2 RAM buffer cap of 1024 tiles.\n"
                    "Trim transparent space, reduce sprite size, or use larger tiles (BU)."
                )
                return

            # Assemble packed VRAM atlas
            vram_cols = vram_w // tile_w
            body_rows = (num_tiles + vram_cols - 1) // vram_cols
            vram_h = base_y_offset + body_rows * tile_h

            atlas = Image.new("RGBA", (vram_w, vram_h), (0, 0, 0, 0))
            if expr_img is not None:
                atlas.paste(expr_img, (0, 0))
            for i, (tile, _, _) in enumerate(active_tiles):
                src_x = (i % vram_cols) * tile_w
                src_y = (i // vram_cols) * tile_h + base_y_offset
                atlas.paste(tile, (src_x, src_y))

            # Quantize / index to <= 256 colors (index 0 = transparent)
            color_to_idx = {(0, 0, 0, 0): 0}
            unique_colors = [(0, 0, 0, 0)]
            raw_pixels = bytearray(vram_w * vram_h)
            for idx, (r, g, b, a) in enumerate(atlas.getdata()):
                if a == 0 or (r, g, b) == (255, 0, 255):
                    px = (0, 0, 0, 0)
                else:
                    px = (r, g, b, a)
                c_idx = color_to_idx.get(px)
                if c_idx is None:
                    c_idx = len(unique_colors)
                    if c_idx >= 256:
                        messagebox.showerror(
                            "Too Many Colors",
                            "Combined Body + Expressions exceed 256 colors (including transparent).\n"
                            "Index/reduce your PNGs to <= 255 visible colors before building."
                        )
                        return
                    color_to_idx[px] = c_idx
                    unique_colors.append(px)
                raw_pixels[idx] = c_idx

            # Swizzled 1024-byte PS2 palette
            palette_bytes = bytearray(1024)
            for p, (r, g, b, a) in enumerate(unique_colors):
                ps2_a = 0 if p == 0 else min(128, round((a / 255.0) * 128.0))
                struct.pack_into("<BBBB", palette_bytes, swizzle_index(p) * 4, r, g, b, ps2_a)

            # 0x1400-byte MAP block (48-byte header + up to 1024 packed 4-byte tile entries)
            header_1a = anchor_1a_cfg if use_face else 0
            map_block = bytearray(0x1400)
            for off in range(0x30, 0x1400, 4):
                struct.pack_into("<HH", map_block, off, 0x0000, 0xFFFF)

            struct.pack_into(
                "<4sHHHHHHIIBBHHHHHIII",
                map_block, 0x00,
                b"MAP\x00",
                0x30 + num_tiles * 4,
                num_tiles,
                tile_w,
                tile_h,
                body_rows,
                vram_cols,
                vram_w * vram_h,
                256,
                1,
                1,
                header_1a,
                vram_w,
                vram_h,
                0,
                base_y_offset * 16,
                (tile_h * 16) << 16,
                tile_w * 16,
                0xFFFF0000,
            )
            for i, (_, raw_x, raw_y) in enumerate(active_tiles):
                struct.pack_into("<hh", map_block, 0x30 + i * 4, raw_x, raw_y)

            # LZSS compress in 64 KB chunks
            chunk_size = 65536
            chunks = []
            for i in range(0, len(raw_pixels), chunk_size):
                chunk_raw = bytes(raw_pixels[i:i + chunk_size])
                chunk_comp = bytearray(compress_vridge_lzss(chunk_raw))
                pad = (16 - ((4 + len(chunk_comp)) % 16)) % 16
                chunk_comp.extend(b"\x00" * pad)
                chunks.append((len(chunk_raw), chunk_comp))

            num_sections = len(chunks)
            header_size = 4 + (num_sections + 1) * 4
            header_pad = (16 - (header_size % 16)) % 16
            cur_off = header_size + header_pad
            offsets = []
            for _, c_comp in chunks:
                offsets.append(cur_off)
                cur_off += 4 + len(c_comp)
            offsets.append(cur_off)

            lzss_data = bytearray()
            lzss_data.extend(struct.pack("<I", num_sections))
            for off in offsets:
                lzss_data.extend(struct.pack("<I", off))
            lzss_data.extend(b"\x00" * header_pad)
            for uncomp_sz, c_comp in chunks:
                lzss_data.extend(struct.pack("<I", uncomp_sz))
                lzss_data.extend(c_comp)

            final_obj = bytearray(palette_bytes)
            final_obj.extend(map_block)
            final_obj.extend(lzss_data)

            with open(out_path, "wb") as f:
                f.write(final_obj)

            # Optional preview atlas PNG
            preview_note = ""
            if self.var_save_atlas_preview.get():
                prev_path = os.path.splitext(out_path)[0] + "_atlas_preview.png"
                atlas.save(prev_path)
                preview_note = f"\nPreview Atlas: {prev_path}"

            # Generate matching 44-byte SLPS_255.99 table entry
            if use_face:
                ew, eh, eu, ev, esu, ex, ey = [int(e.get(), 0) for e in self.face_entries["eye"]]
                mw, mh, mu, mv, msu, mx, my = [int(e.get(), 0) for e in self.face_entries["mouth"]]
                slps_fields = [
                    pose_idx, sprite_id,
                    ew * 16, eh * 16, ew * 16, eh * 8, eu * 16, ev * 16, esu * 16, 0, ex * 16, ey * 8 + header_1a,
                    mw * 16, mh * 16, mw * 16, mh * 8, mu * 16, mv * 16, msu * 16, 0, mx * 16, my * 8 + header_1a,
                ]
            else:
                slps_fields = [pose_idx, sprite_id] + [0] * 20

            slps_bytes = struct.pack("<22h", *slps_fields)
            slps_hex = " ".join(f"{b:02X}" for b in slps_bytes)

            meta_path = os.path.splitext(out_path)[0] + "_slps_meta.json"
            with open(meta_path, "w") as mf:
                json.dump({
                    "sprite_type": "BU" if vram_w == 640 else "SP",
                    "obj_file": os.path.basename(out_path),
                    "pose_idx": pose_idx,
                    "sprite_id": sprite_id,
                    "tiles": num_tiles,
                    "vram_size": [vram_w, vram_h],
                    "screen_origin": [screen_x, screen_y],
                    "header_1A": header_1a,
                    "slps_44b_s16": slps_fields,
                    "slps_44b_hex": slps_hex,
                }, mf, indent=2)

            self.txt_new_log.delete("1.0", tk.END)
            self.txt_new_log.insert(
                tk.END,
                f"Built: {out_path} ({len(final_obj):,} bytes){preview_note}\n"
                f"Atlas: {vram_w}x{vram_h} (expr_h={base_y_offset}) | Active Tiles: {num_tiles}/1024 | Colors: {len(unique_colors)}/256\n"
                f"Screen Placement: ({screen_x}, {screen_y}) | Face Overlay (+0x1A): 0x{header_1a:04X}\n"
                f"SLPS 44-byte entry saved to {os.path.basename(meta_path)}:\n{slps_hex}\n"
            )
            if self.var_auto_patch_slps.get() and self.ent_slps_path.get().strip():
                self.write_sprite_entry_to_slps(quiet=True)
            messagebox.showinfo("Success", f"Custom sprite .obj built!\nTiles: {num_tiles}/1024 | Colors: {len(unique_colors)}/256")

        except Exception as e:
            messagebox.showerror("Build Error", str(e))

    # ------------------------------------------
    # TAB 4: LT.BIN FONT (2bpp Extract & Inject)
    # ------------------------------------------
    def init_font_tab(self):
        self.font_data = bytearray()
        self.font_num_glyphs = 0
        self.current_glyph_image = None
        self.GLYPH_SIZE = 144
        
        top_frame = tk.LabelFrame(self.tab_font, text="Step 1: Load Font File", padx=10, pady=10)
        top_frame.pack(fill=tk.X, padx=10, pady=5)
        
        tk.Button(top_frame, text="Select LT.BIN", command=self.load_font_bin).grid(row=0, column=0, padx=5)
        self.lbl_font_path = tk.Label(top_frame, text="No file selected", width=50, anchor="w")
        self.lbl_font_path.grid(row=0, column=1, padx=5)
        self.lbl_font_info = tk.Label(top_frame, text="Total Glyphs: 0", fg="blue")
        self.lbl_font_info.grid(row=0, column=2, padx=15)
        
        mid_frame = tk.LabelFrame(self.tab_font, text="Step 2: Preview Character", padx=10, pady=10)
        mid_frame.pack(fill=tk.X, padx=10, pady=5)
        
        tk.Label(mid_frame, text="Character ID Index:").grid(row=0, column=0, pady=5)
        
        self.spin_glyph_idx = tk.Spinbox(mid_frame, from_=0, to=0, width=15, command=self.preview_glyph)
        self.spin_glyph_idx.grid(row=0, column=1, padx=5)
        self.spin_glyph_idx.bind("<Return>", lambda e: self.preview_glyph())
        
        canvas_container = tk.Frame(mid_frame, bd=2, relief="sunken")
        canvas_container.grid(row=0, column=2, padx=20, rowspan=2)
        
        self.font_canvas = tk.Canvas(canvas_container, width=96, height=96, bg="gray20")
        self.font_canvas.pack()
        
        bot_frame = tk.LabelFrame(self.tab_font, text="Step 3: Modify & Inject", padx=10, pady=10)
        bot_frame.pack(fill=tk.X, padx=10, pady=5)
        
        tk.Button(bot_frame, text="Export Current Glyph as PNG", command=self.export_single_glyph).grid(row=0, column=0, padx=10, pady=5)
        tk.Button(bot_frame, text="Import PNG over Current Glyph", command=self.import_single_glyph, bg="lightcoral", fg="white").grid(row=0, column=1, padx=10, pady=5)
        
        tk.Button(bot_frame, text="Save Modified LT.BIN", command=self.save_font_bin, bg="lightgreen", font=("Arial", 10, "bold")).grid(row=1, column=0, columnspan=2, pady=15)

    def load_font_bin(self):
        path = filedialog.askopenfilename(filetypes=[("BIN Files", "*.bin *.BIN")])
        if not path: return
        
        try:
            with open(path, "rb") as f:
                data = f.read()
                
            if len(data) % self.GLYPH_SIZE != 0:
                messagebox.showwarning("Warning", "File size is not a perfect multiple of 144 bytes. This might not be a valid Vridge LT.bin.")
                
            self.font_data = bytearray(data)
            self.font_num_glyphs = len(data) // self.GLYPH_SIZE
            
            self.lbl_font_path.config(text=os.path.basename(path))
            self.lbl_font_info.config(text=f"Total Glyphs: {self.font_num_glyphs}")
            
            self.spin_glyph_idx.config(from_=0, to=max(0, self.font_num_glyphs - 1))
            self.spin_glyph_idx.delete(0, tk.END)
            self.spin_glyph_idx.insert(0, "0")
            
            self.preview_glyph()
            
        except Exception as e:
            messagebox.showerror("Load Error", str(e))

    def preview_glyph(self):
        if not self.font_data: return
        try:
            idx = int(self.spin_glyph_idx.get())
        except ValueError: return
        
        if idx < 0 or idx >= self.font_num_glyphs: return
        
        glyph_bytes = self.font_data[idx * self.GLYPH_SIZE : (idx + 1) * self.GLYPH_SIZE]
        colors = [0, 85, 170, 255]
        
        img = Image.new("L", (24, 24), color=0)
        pixels = img.load()
        
        for y in range(24):
            row_data = glyph_bytes[y * 6 : (y + 1) * 6]
            x = 0
            for b in row_data:
                pixels[x, y] = colors[b & 0x03]
                pixels[x + 1, y] = colors[(b >> 2) & 0x03]
                pixels[x + 2, y] = colors[(b >> 4) & 0x03]
                pixels[x + 3, y] = colors[(b >> 6) & 0x03]
                x += 4
                
        self.current_glyph_image = img
        
        preview_img = img.resize((96, 96), Image.Resampling.NEAREST)
        self.tk_font_img = ImageTk.PhotoImage(preview_img)
        self.font_canvas.delete("all")
        self.font_canvas.create_image(48, 48, image=self.tk_font_img)

    def export_single_glyph(self):
        if not self.current_glyph_image: return
        idx = self.spin_glyph_idx.get()
        path = filedialog.asksaveasfilename(
            initialfile=f"glyph_{idx}.png",
            defaultextension=".png", 
            filetypes=[("PNG Image", "*.png")]
        )
        if path:
            self.current_glyph_image.save(path)
            messagebox.showinfo("Exported", f"Saved 24x24 character to:\n{path}")

    def import_single_glyph(self):
        if not self.font_data:
            messagebox.showerror("Error", "Load an LT.bin file first.")
            return
            
        try:
            idx = int(self.spin_glyph_idx.get())
        except ValueError: return
        
        path = filedialog.askopenfilename(filetypes=[("PNG Image", "*.png")])
        if not path: return
        
        try:
            img = Image.open(path).convert("L")
            if img.size != (24, 24):
                messagebox.showerror("Size Error", f"Imported image must be exactly 24x24 pixels.\nSelected image is {img.size[0]}x{img.size[1]}.")
                return
                
            pixels = img.load()
            new_glyph_bytes = bytearray()
            
            for y in range(24):
                for x_blk in range(0, 24, 4):
                    p0 = get_2bpp_index(pixels[x_blk, y])
                    p1 = get_2bpp_index(pixels[x_blk+1, y])
                    p2 = get_2bpp_index(pixels[x_blk+2, y])
                    p3 = get_2bpp_index(pixels[x_blk+3, y])
                    
                    b = p0 | (p1 << 2) | (p2 << 4) | (p3 << 6)
                    new_glyph_bytes.append(b)
                    
            start_offset = idx * self.GLYPH_SIZE
            self.font_data[start_offset : start_offset + self.GLYPH_SIZE] = new_glyph_bytes
            
            self.preview_glyph() 
            messagebox.showinfo("Success", f"Glyph {idx} injected successfully into memory!\n(Don't forget to save the file)")
            
        except Exception as e:
            messagebox.showerror("Import Error", str(e))

    def save_font_bin(self):
        if not self.font_data: return
        
        path = filedialog.asksaveasfilename(
            defaultextension=".bin", 
            filetypes=[("BIN Files", "*.bin")]
        )
        if path:
            try:
                with open(path, "wb") as f:
                    f.write(self.font_data)
                messagebox.showinfo("Saved", f"Modified LT.bin saved successfully to:\n{path}")
            except Exception as e:
                messagebox.showerror("Save Error", str(e))
    # ------------------------------------------
    # TAB 5: PT.AFS GRAPHICS (Extract/Pack)
    # ------------------------------------------
    def init_pt_tab(self):
        container = ttk.Notebook(self.tab_pt)
        container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        
        self.pt_ext_frame = ttk.Frame(container)
        self.pt_pk_frame = ttk.Frame(container)
        
        container.add(self.pt_ext_frame, text="Extract PT.AFS Graphic")
        container.add(self.pt_pk_frame, text="Pack PT.AFS Graphic")
        
        # --- SUB-TAB 1: EXTRACT ---
        f_ext = tk.LabelFrame(self.pt_ext_frame, text="Extract PT.AFS .obj to PNG", padx=10, pady=10)
        f_ext.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        tk.Label(f_ext, text="PT.AFS .obj File:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_pt_ext_obj = tk.Entry(f_ext, width=50)
        self.ent_pt_ext_obj.grid(row=0, column=1, padx=5)
        tk.Button(f_ext, text="Browse...", command=lambda: self.browse_file(self.ent_pt_ext_obj, [("OBJ Files", "*.obj")])).grid(row=0, column=2)
        
        # Replace the manual entry box with a Combobox dropdown
        tk.Label(f_ext, text="Graphic Type (Width):").grid(row=1, column=0, sticky="e", pady=5)
        self.cbo_pt_ext_width = ttk.Combobox(f_ext, state="readonly", width=30, values=[
            "512 (battle_mae graphics)",
            "768 (bg graphics)",
            "256 (sd graphics)"
        ])
        self.cbo_pt_ext_width.current(0) # Defaults to 512
        self.cbo_pt_ext_width.grid(row=1, column=1, sticky="w", padx=5)
        
        tk.Button(f_ext, text="Extract Graphic PNG", command=self.extract_pt_obj, bg="lightblue", font=("Arial", 10, "bold")).grid(row=2, column=1, pady=20)

        # --- SUB-TAB 2: PACK ---
        f_pk = tk.LabelFrame(self.pt_pk_frame, text="Repack PNG into PT.AFS .obj", padx=10, pady=10)
        f_pk.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        tk.Label(f_pk, text="Edited PNG Image:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_pt_pk_png = tk.Entry(f_pk, width=50)
        self.ent_pt_pk_png.grid(row=0, column=1, padx=5)
        tk.Button(f_pk, text="Browse...", command=lambda: self.browse_file(self.ent_pt_pk_png, [("PNG Image", "*.png")])).grid(row=0, column=2)
        
        tk.Label(f_pk, text="Original Donor .obj:").grid(row=1, column=0, sticky="e", pady=5)
        self.ent_pt_pk_obj = tk.Entry(f_pk, width=50)
        self.ent_pt_pk_obj.grid(row=1, column=1, padx=5)
        tk.Button(f_pk, text="Browse...", command=lambda: self.browse_file(self.ent_pt_pk_obj, [("OBJ Files", "*.obj")])).grid(row=1, column=2)
        
        tk.Label(f_pk, text="Output .obj Path:").grid(row=2, column=0, sticky="e", pady=5)
        self.ent_pt_pk_out = tk.Entry(f_pk, width=50)
        self.ent_pt_pk_out.grid(row=2, column=1, padx=5)
        tk.Button(f_pk, text="Browse...", command=lambda: self.browse_save(self.ent_pt_pk_out, [("OBJ Files", "*.obj")])).grid(row=2, column=2)
        
        tk.Button(f_pk, text="Pack Graphic OBJ", command=self.pack_pt_obj, bg="lightgreen", font=("Arial", 11, "bold")).grid(row=3, column=1, pady=20)

    def detect_pt_mode(self, data):
        if data[:4] == b'\x00\x00\x01\xBA':
            return "SFD"
        
        for table_base in [0x400, 0x1800]:
            if len(data) > table_base + 8:
                num_sections = struct.unpack("<I", data[table_base:table_base+4])[0]
                if 0 < num_sections < 50:
                    first_offset_rel = struct.unpack("<I", data[table_base+4 : table_base+8])[0]
                    abs_offset = table_base + first_offset_rel
                    if 0 < abs_offset < len(data):
                        return f"LZSS_{hex(table_base)}"
        
        return "UNKNOWN"

    def extract_pt_obj(self):
        obj_path = self.ent_pt_ext_obj.get()
        if not obj_path:
            messagebox.showerror("Error", "Select a PT.AFS .obj file.")
            return

        try: 
            # Grabs the selected option and extracts the number before the space
            width = int(self.cbo_pt_ext_width.get().split()[0])
        except (ValueError, IndexError):
            messagebox.showerror("Error", "Invalid canvas width selected.")
            return

        try:
            with open(obj_path, "rb") as f:
                data = f.read()

            mode = self.detect_pt_mode(data)

            if mode == "SFD":
                messagebox.showinfo("Skipped", "This file has an MPEG header (00 00 01 BA).\nIt is an SFD video file, not a graphic.")
                return
            elif mode == "UNKNOWN":
                messagebox.showerror("Error", "Could not find a valid LZSS compression table at 0x400 or 0x1800.")
                return

            table_base = int(mode.split("_")[1], 16)
            pal_data = data[0:1024]
            rgb_palette = []
            alpha_palette = []
            for i in range(256):
                swiz_i = swizzle_index(i)
                r, g, b, a = struct.unpack_from("<BBBB", pal_data, swiz_i * 4)
                rgb_palette.extend((r, g, b))
                alpha_palette.append(min(255, int((a / 128.0) * 255.0)))

            num_sections = struct.unpack("<I", data[table_base:table_base+4])[0]
            full_pixels = bytearray()
            for i in range(num_sections):
                part_off_rel = struct.unpack("<I", data[table_base + 4 + (i*4) : table_base + 8 + (i*4)])[0]
                part_off_abs = table_base + part_off_rel
                uncomp_size = struct.unpack("<I", data[part_off_abs : part_off_abs+4])[0]
                comp_chunk_data = data[part_off_abs:]
                dec_chunk = decompress_vridge_lzss(comp_chunk_data, uncomp_size)
                full_pixels.extend(dec_chunk)

            height = len(full_pixels) // width
            pixel_bytes = bytes(full_pixels[:width * height])

            # Build an 8-bit Indexed (256-color) PNG directly from the raw PS2 indices
            img = Image.frombytes("P", (width, height), pixel_bytes)
            img.putpalette(rgb_palette)

            out_png = os.path.splitext(obj_path)[0] + ".png"
            has_transparency = any(alpha_palette[idx] < 255 for idx in set(pixel_bytes))
            if has_transparency:
                img.save(out_png, transparency=bytes(alpha_palette))
            else:
                img.save(out_png)

            messagebox.showinfo("Success", f"Extracted 256-color indexed graphic ({mode}) successfully!\nSaved to: {out_png}")

        except Exception as e:
            messagebox.showerror("Extraction Error", str(e))

    def pack_pt_obj(self):
        png_path = self.ent_pt_pk_png.get()
        orig_obj = self.ent_pt_pk_obj.get()
        out_path = self.ent_pt_pk_out.get()

        if not png_path or not orig_obj or not out_path:
            messagebox.showerror("Error", "Please fill in all file fields.")
            return

        try:
            img = Image.open(png_path).convert("RGBA")
            width, height = img.size
            pixels = list(img.getdata())

            with open(orig_obj, "rb") as f:
                orig_data = f.read()

            mode = self.detect_pt_mode(orig_data)

            if mode == "SFD":
                messagebox.showerror("Error", "Donor object is an SFD video file. Cannot repack as an image.")
                return
            elif mode == "UNKNOWN":
                messagebox.showerror("Error", "Could not find a valid LZSS compression table in the donor object.")
                return

            table_base = int(mode.split("_")[1], 16)
            metadata = orig_data[0x400:table_base] if table_base == 0x1800 else b''

            orig_num_sections = struct.unpack("<I", orig_data[table_base:table_base+4])[0]
            chunk_sizes = []
            for i in range(orig_num_sections):
                part_off_rel = struct.unpack("<I", orig_data[table_base + 4 + (i*4) : table_base + 8 + (i*4)])[0]
                part_off_abs = table_base + part_off_rel
                part_dec_size = struct.unpack("<I", orig_data[part_off_abs : part_off_abs+4])[0]
                chunk_sizes.append(part_dec_size)

            expected_pixels = sum(chunk_sizes)
            if len(pixels) != expected_pixels:
                messagebox.showerror(
                    "Dimension Mismatch",
                    f"Edited PNG has {len(pixels)} pixels ({width}x{height}), "
                    f"but donor .obj expects {expected_pixels} pixels.\n\n"
                    "No .obj file was generated."
                )
                return

            unique_colors = list(dict.fromkeys(pixels))
            if len(unique_colors) > 256:
                messagebox.showerror(
                    "Too Many Colors",
                    f"Image has {len(unique_colors)} unique colors! Max is 256.\n\n"
                    "Reduce/index the PNG to 256 colors or fewer before repacking.\n"
                    "No .obj file was generated."
                )
                return

            color_map = {c: i for i, c in enumerate(unique_colors)}
            while len(unique_colors) < 256:
                unique_colors.append((0, 0, 0, 0))
            indexed_pixels = [color_map[px] for px in pixels]

            palette_data = bytearray(1024)
            for i in range(256):
                r, g, b, a = unique_colors[i]
                ps2_a = min(128, int((a / 255.0) * 128.0))
                swiz_i = swizzle_index(i)
                palette_data[swiz_i * 4 + 0] = r
                palette_data[swiz_i * 4 + 1] = g
                palette_data[swiz_i * 4 + 2] = b
                palette_data[swiz_i * 4 + 3] = ps2_a

            chunks = []
            pixel_idx = 0
            for size in chunk_sizes:
                chunks.append(indexed_pixels[pixel_idx : pixel_idx + size])
                pixel_idx += size

            compiled_chunks = bytearray()
            offsets = []
            table_size = 4 + ((orig_num_sections + 1) * 4)
            initial_padding = (16 - (table_size % 16)) % 16
            current_offset = table_size + initial_padding
            compiled_chunks.extend(b'\x00' * initial_padding)

            for c in chunks:
                compressed_c = compress_vridge_lzss(bytes(c))
                payload = struct.pack("<I", len(c)) + compressed_c
                padding_len = (16 - (len(payload) % 16)) % 16
                payload += b'\x00' * padding_len
                offsets.append(current_offset)
                compiled_chunks.extend(payload)
                current_offset += len(payload)
            offsets.append(current_offset)

            out_file = bytearray()
            out_file.extend(palette_data)
            if table_base == 0x1800:
                out_file.extend(metadata)
            out_file.extend(struct.pack("<I", orig_num_sections))
            for off in offsets: out_file.extend(struct.pack("<I", off))
            out_file.extend(compiled_chunks)
            out_file.extend(b'\x00' * 16)

            with open(out_path, "wb") as f:
                f.write(out_file)
            messagebox.showinfo("Success", f"PT.AFS OBJ built successfully ({mode}):\n{out_path}")

        except Exception as e:
            messagebox.showerror("Pack Error", str(e))

if __name__ == "__main__":
    app = VridgeUltimateStudio()
    app.mainloop()