import tkinter as tk
from tkinter import messagebox, ttk
import subprocess
import os
import threading
import struct
import math

SLPS_SPRITE_EXT_MAGIC = b"SHSP"
SLPS_MAX_POSES = 512

SLPS_CHAP_EXT_MAGIC = b"SHCH"
SLPS_CHAP_EXT_SIZE = 0x1000  # 4 KB in PH[1] (code + up to 256-entry SC sector table)
SLPS_MAX_CHAPTERS = 64

# Original PH[0] instructions modified when SC.AFS has > 8 chapters
STOCK_CHAP_INSNS = [
    (0x001A7768, 0x28E20008),  # slti  $v0, $a3, 8
    (0x001A777C, 0x3C020024),  # lui   $v0, 0x0024
    (0x001A7788, 0x24428AE2),  # addiu $v0, $v0, -29982 (0x00238AE2)
    (0x001C7D90, 0x2A010008),  # slti  $at, $s0, 8
    (0x001AA3F0, 0x2C610020),  # sltiu $at, $v1, 32
    (0x001AA3F4, 0x1020023A),  # beq   $at, $zero, 0x001AACE0
    (0x001C2384, 0x10000869),  # beq   $zero, $zero, 0x001C452C
    (0x001C2388, 0x24030001),  # addiu $v1, $zero, 1
]

# MIPS instruction encoders for the PH[1] chapter/opcode extension
def _enc_j(target):             return (0x02 << 26) | ((target >> 2) & 0x03FFFFFF)
def _enc_jal(target):           return (0x03 << 26) | ((target >> 2) & 0x03FFFFFF)
def _enc_beq(rs, rt, pc, tgt):  return (0x04 << 26) | (rs << 21) | (rt << 16) | (((tgt - (pc + 4)) >> 2) & 0xFFFF)
def _enc_bne(rs, rt, pc, tgt):  return (0x05 << 26) | (rs << 21) | (rt << 16) | (((tgt - (pc + 4)) >> 2) & 0xFFFF)
def _enc_addiu(rt, rs, imm):    return (0x09 << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_slti(rt, rs, imm):     return (0x0A << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_sltiu(rt, rs, imm):    return (0x0B << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_ori(rt, rs, imm):      return (0x0D << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_lui(rt, imm):          return (0x0F << 26) | (rt << 16) | (imm & 0xFFFF)
def _enc_lw(rt, rs, imm):       return (0x23 << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_lhu(rt, rs, imm):      return (0x25 << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_sb(rt, rs, imm):       return (0x28 << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_sh(rt, rs, imm):       return (0x29 << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_sw(rt, rs, imm):       return (0x2B << 26) | (rs << 21) | (rt << 16) | (imm & 0xFFFF)
def _enc_sll(rd, rt, sa):       return (rt << 16) | (rd << 11) | (sa << 6)
def _enc_move(rd, rs):          return (rs << 21) | (rd << 11) | 0x2D

def split_lui_addiu(addr: int):
    lo = addr & 0xFFFF
    hi = ((addr >> 16) + (1 if lo >= 0x8000 else 0)) & 0xFFFF
    return hi, lo

def build_shch_block(base_va: int, num_chapters: int, sc_table_bytes: bytes):
    """
    Builds the 4 KB SHCH extension block mapped into PH[1]:
      +0x000..+0x00F: Header ("SHCH", version=1, size=0x1000, num_chapters)
      +0x080..+0x17F: Story state machine hook (states 32..24+N-1 -> chapters 9..N)
      +0x180..+0x27F: Script VM custom opcode -32 (0xFFE0) Jump to Chapter hook
      +0x280..+0x67F: Expanded SC.AFS sector table (num_chapters x <HH>)
    """
    ZERO, AT, V0, V1, A0, A1, A2, A3 = 0, 1, 2, 3, 4, 5, 6, 7
    block = bytearray(SLPS_CHAP_EXT_SIZE)
    struct.pack_into("<4sIII", block, 0x00, SLPS_CHAP_EXT_MAGIC, 1, SLPS_CHAP_EXT_SIZE, num_chapters)

    story_hook_va = base_va + 0x080
    vm_hook_va = base_va + 0x180
    sc_table_va = base_va + 0x280

    # --- 1. Story State Hook @ +0x080 (entered from 0x001AA3F0 with $at = (state < 32)) ---
    total_states = 24 + num_chapters
    s_insns = []
    def s_pc(): return story_hook_va + len(s_insns) * 4

    idx_bne_stock = len(s_insns); s_insns.append(0)
    s_insns.append(0)
    s_insns.append(_enc_sltiu(AT, V1, total_states))
    idx_bne_extra = len(s_insns); s_insns.append(0)
    s_insns.append(0)
    s_insns.append(_enc_j(0x001AACE0))           # state >= total_states -> End-of-game save/menu
    s_insns.append(0)

    lbl_stock = s_pc()
    s_insns.append(_enc_j(0x001AA3FC))           # stock states 0..31
    s_insns.append(0)

    lbl_extra = s_pc()
    s_insns.append(_enc_addiu(A0, V1, -24))      # ch_id = state - 24 (8..N-1)
    s_insns.append(_enc_move(A1, ZERO))
    s_insns.append(_enc_move(A2, ZERO))
    s_insns.append(_enc_jal(0x001AB9E0))         # set current chapter ID (0x00304826)
    s_insns.append(_enc_move(A3, ZERO))
    s_insns.append(_enc_addiu(A0, ZERO, 11))     # script mode 11
    s_insns.append(_enc_jal(0x001ABAB0))         # start chapter at scene 0
    s_insns.append(_enc_move(A1, ZERO))
    s_insns.append(_enc_lui(A0, 0x0030))
    s_insns.append(_enc_lui(V1, 0x0030))
    s_insns.append(_enc_sh(ZERO, A0, 0x482C))    # normal story mode
    s_insns.append(_enc_j(0x001AACF0))           # stock epilogue
    s_insns.append(_enc_sb(ZERO, V1, 0x4857))    # delay slot

    s_insns[idx_bne_stock] = _enc_bne(AT, ZERO, story_hook_va + idx_bne_stock * 4, lbl_stock)
    s_insns[idx_bne_extra] = _enc_bne(AT, ZERO, story_hook_va + idx_bne_extra * 4, lbl_extra)
    for i, w in enumerate(s_insns):
        struct.pack_into("<I", block, 0x080 + i * 4, w)

    # --- 2. Script VM Custom Opcode -32 (0xFFE0) Hook @ +0x180 (entered from 0x001C2384) ---
    v_insns = []
    def v_pc(): return vm_hook_va + len(v_insns) * 4

    v_insns.append(_enc_ori(A0, ZERO, 0xFFE0))
    idx_beq_m32 = len(v_insns); v_insns.append(0)
    v_insns.append(0)
    v_insns.append(_enc_j(0x001C452C))           # not -32 -> stock fallthrough
    v_insns.append(_enc_addiu(V1, ZERO, 1))

    lbl_m32 = v_pc()
    v_insns.append(_enc_lui(A0, 0x0032))
    v_insns.append(_enc_lw(A1, A0, 0x4EC4))      # script PC
    v_insns.append(_enc_lhu(A2, A1, 0x0002))     # arg: 1..N = Chapter 1..N; 0 or >N = End of Game
    v_insns.append(_enc_addiu(A1, A1, 4))        # advance PC past opcode + arg
    v_insns.append(_enc_sw(A1, A0, 0x4EC4))
    v_insns.append(_enc_lui(V0, 0x0030))
    v_insns.append(_enc_lhu(A0, V0, 0x482C))     # if Album Replay mode != 0, don't alter story state
    idx_bne_replay = len(v_insns); v_insns.append(0)
    v_insns.append(0)
    v_insns.append(_enc_addiu(A2, A2, -1))       # 1-based -> 0-based (0 wraps to 0xFFFFFFFF -> end)
    v_insns.append(_enc_sltiu(AT, A2, num_chapters))
    idx_beq_end = len(v_insns); v_insns.append(0)
    v_insns.append(0)
    v_insns.append(_enc_sltiu(AT, A2, 8))
    idx_beq_extch = len(v_insns); v_insns.append(0)
    v_insns.append(0)
    v_insns.append(_enc_sll(A3, A2, 2))          # ch 0..7 -> state 0,4,8..28
    idx_j_store = len(v_insns); v_insns.append(0)
    v_insns.append(0)

    lbl_extch = v_pc()
    v_insns.append(_enc_addiu(A3, A2, 24))       # ch 8..N-1 -> state 32,33..
    idx_j_store2 = len(v_insns); v_insns.append(0)
    v_insns.append(0)

    lbl_end = v_pc()
    v_insns.append(_enc_addiu(A3, ZERO, 254))    # End of Game state

    lbl_store = v_pc()
    v_insns.append(_enc_addiu(A3, A3, -1))       # pre-decrement for Opcode -1's +1 at 0x001C4618
    v_insns.append(_enc_sb(A3, V0, 0x5B3D))

    lbl_finish = v_pc()
    v_insns.append(_enc_j(0x001C238C))           # stock Opcode -1 teardown ($v0 == 0x00300000)
    v_insns.append(0)

    v_insns[idx_beq_m32]    = _enc_beq(V1, A0, vm_hook_va + idx_beq_m32 * 4, lbl_m32)
    v_insns[idx_bne_replay] = _enc_bne(A0, ZERO, vm_hook_va + idx_bne_replay * 4, lbl_finish)
    v_insns[idx_beq_end]    = _enc_beq(AT, ZERO, vm_hook_va + idx_beq_end * 4, lbl_end)
    v_insns[idx_beq_extch]  = _enc_beq(AT, ZERO, vm_hook_va + idx_beq_extch * 4, lbl_extch)
    v_insns[idx_j_store]    = _enc_beq(ZERO, ZERO, vm_hook_va + idx_j_store * 4, lbl_store)
    v_insns[idx_j_store2]   = _enc_beq(ZERO, ZERO, vm_hook_va + idx_j_store2 * 4, lbl_store)
    for i, w in enumerate(v_insns):
        struct.pack_into("<I", block, 0x180 + i * 4, w)

    block[0x280 : 0x280 + len(sc_table_bytes)] = sc_table_bytes
    return bytes(block), story_hook_va, vm_hook_va, sc_table_va

def parse_elf_load_segs(data: bytes):
    if len(data) < 0x34 or data[:4] != b"\x7fELF":
        raise ValueError("Not a valid PS2 ELF file.")
    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    segs = []
    for i in range(e_phnum):
        p_type, p_off, p_vaddr, _, p_filesz, _, _, _ = struct.unpack_from("<8I", data, e_phoff + i * e_phentsize)
        if p_type == 1:
            segs.append((p_vaddr, p_off, p_filesz))
    return segs

def elf_vaddr_to_file(vaddr: int, segs):
    for p_vaddr, p_off, p_filesz in segs:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_off + (vaddr - p_vaddr)
    return None

def read_mips_lui_addiu(data: bytes, segs, lui_va: int, addiu_va: int) -> int:
    hi = struct.unpack_from("<I", data, elf_vaddr_to_file(lui_va, segs))[0] & 0xFFFF
    lo = struct.unpack_from("<I", data, elf_vaddr_to_file(addiu_va, segs))[0] & 0xFFFF
    slo = lo - 0x10000 if (lo & 0x8000) else lo
    return ((hi << 16) + slo) & 0xFFFFFFFF

def has_sprite_ext_segment(data: bytes, segs) -> bool:
    return any(p_filesz >= 0x40 and data[p_off:p_off + 4] == SLPS_SPRITE_EXT_MAGIC for _, p_off, p_filesz in segs)

def apply_extended_chapters_patch(slps_path: str, num_chapters: int, sc_table_bytes: bytes):
    """
    Populates (or updates in-place) a 4 KB SHCH block inside PH[1] with:
      - Expanded SC.AFS sector table (up to SLPS_MAX_CHAPTERS)
      - Story state hook for chapters 9..N
      - Custom VM opcode -32 (Jump to Chapter)
    Bumps crt0 SetupHeap so real PS2 hardware never overwrites PH[1].
    """
    with open(slps_path, "rb") as f:
        data = bytearray(f.read())

    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    if e_phnum < 2:
        raise Exception("SLPS_255.99 does not have a second program header slot (PH[1]).")

    ph1_hdr_off = e_phoff + e_phentsize
    p_type, p_off, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, p_align = struct.unpack_from("<8I", data, ph1_hdr_off)
    if p_type != 1:
        raise Exception(f"PH[1] is not PT_LOAD (type={p_type}).")

    # Reuse existing SHCH slot inside PH[1] if present (idempotent on rebuilds)
    shch_rel = None
    if p_filesz >= SLPS_CHAP_EXT_SIZE:
        for rel in range(0, p_filesz - SLPS_CHAP_EXT_SIZE + 1, 0x40):
            if data[p_off + rel : p_off + rel + 4] == SLPS_CHAP_EXT_MAGIC:
                shch_rel = rel
                break

    if shch_rel is not None:
        shch_va = p_vaddr + shch_rel
        shch_foff = p_off + shch_rel
        new_filesz, new_memsz = p_filesz, p_memsz
        if (p_flags & 1) == 0:
            struct.pack_into("<I", data, ph1_hdr_off + 24, p_flags | 7)
    elif p_filesz == 0 and p_memsz == 0:
        # Stock empty PH[1] @ 0x00352B80 -> append 4 KB RWX block after EOF
        new_off = (len(data) + 0x7F) & ~0x7F
        if new_off > len(data):
            data.extend(b"\x00" * (new_off - len(data)))
        data.extend(b"\x00" * SLPS_CHAP_EXT_SIZE)
        p_off = new_off
        shch_va = p_vaddr
        shch_foff = p_off
        new_filesz = SLPS_CHAP_EXT_SIZE
        new_memsz = SLPS_CHAP_EXT_SIZE
        struct.pack_into(
            "<8I", data, ph1_hdr_off,
            1, p_off, p_vaddr, p_vaddr, new_filesz, new_memsz, 7, 0x80
        )
    else:
        # Coexist with an existing PH[1] payload (e.g., SHSP sprite extension)
        rel_off = (max(p_filesz, p_memsz) + 0x7F) & ~0x7F
        if p_off + p_filesz == len(data):
            pad = rel_off - p_filesz
            if pad > 0:
                data.extend(b"\x00" * pad)
            data.extend(b"\x00" * SLPS_CHAP_EXT_SIZE)
        else:
            existing = bytes(data[p_off : p_off + p_filesz])
            new_off = (len(data) + 0x7F) & ~0x7F
            if new_off > len(data):
                data.extend(b"\x00" * (new_off - len(data)))
            data.extend(existing)
            if rel_off > len(existing):
                data.extend(b"\x00" * (rel_off - len(existing)))
            data.extend(b"\x00" * SLPS_CHAP_EXT_SIZE)
            p_off = new_off
        shch_va = p_vaddr + rel_off
        shch_foff = p_off + rel_off
        new_filesz = rel_off + SLPS_CHAP_EXT_SIZE
        new_memsz = rel_off + SLPS_CHAP_EXT_SIZE
        struct.pack_into(
            "<8I", data, ph1_hdr_off,
            1, p_off, p_vaddr, p_vaddr, new_filesz, new_memsz, p_flags | 7, max(p_align, 0x80)
        )

    block, story_hook_va, vm_hook_va, sc_table_va = build_shch_block(shch_va, num_chapters, sc_table_bytes)
    data[shch_foff : shch_foff + SLPS_CHAP_EXT_SIZE] = block

    segs = parse_elf_load_segs(data)

    # Bump crt0 SetupHeap (0x001001D0 / 0x001001D8) if PH[1] sits in low RAM right after .bss
    # Bump crt0 SetupHeap (0x001001D0 / 0x001001D8) + libkernl _end (0x001F0294)
    if p_vaddr < 0x01000000:
        cur_heap = read_mips_lui_addiu(data, segs, 0x001001D0, 0x001001D8)
        min_heap = (p_vaddr + new_memsz + 0x7F) & ~0x7F
        if cur_heap < min_heap:
            delta = min_heap - cur_heap
            hi, lo = split_lui_addiu(min_heap)
            struct.pack_into("<I", data, elf_vaddr_to_file(0x001001D0, segs), _enc_lui(4, hi))
            struct.pack_into("<I", data, elf_vaddr_to_file(0x001001D8, segs), _enc_addiu(4, 4, lo))

            # Keep libkernl _end pointer in sync
            struct.pack_into("<I", data, elf_vaddr_to_file(0x001F0294, segs), min_heap)

            # If heap size ($a1) was capped (e.g., by SHSP @ 0x01E80000), shrink it by delta
            cur_size = read_mips_lui_addiu(data, segs, 0x001001D4, 0x001001DC)
            if cur_size != 0xFFFFFFFF and cur_size > delta:
                s_hi, s_lo = split_lui_addiu(cur_size - delta)
                struct.pack_into("<I", data, elf_vaddr_to_file(0x001001D4, segs), _enc_lui(5, s_hi))
                struct.pack_into("<I", data, elf_vaddr_to_file(0x001001DC, segs), _enc_addiu(5, 5, s_lo))

    # Keep stock 8-entry table at 0x00238AE0 in sync for the first 8 chapters
    stock_sc_off = elf_vaddr_to_file(0x00238AE0, segs)
    data[stock_sc_off : stock_sc_off + 32] = sc_table_bytes[:32]

    # Patch PH[0] bounds checks, SC table pointer, Story State hook, and VM -32 hook
    sc_hi, sc_lo = split_lui_addiu(sc_table_va + 2)
    patches = [
        (0x001A7768, _enc_slti(2, 7, num_chapters)),    # slti  $v0, $a3, num_chapters
        (0x001A777C, _enc_lui(2, sc_hi)),               # lui   $v0, hi(sc_table_va + 2)
        (0x001A7788, _enc_addiu(2, 2, sc_lo)),          # addiu $v0, $v0, lo(sc_table_va + 2)
        (0x001C7D90, _enc_slti(1, 16, num_chapters)),   # slti  $at, $s0, num_chapters
        (0x001AA3F0, _enc_j(story_hook_va)),            # j     story_hook_va
        (0x001AA3F4, _enc_sltiu(1, 3, 32)),             # sltiu $at, $v1, 32 (delay slot)
        (0x001C2384, _enc_j(vm_hook_va)),               # j     vm_hook_va
        (0x001C2388, 0x00000000),                       # nop
    ]
    for va, word in patches:
        struct.pack_into("<I", data, elf_vaddr_to_file(va, segs), word)

    with open(slps_path, "wb") as f:
        f.write(data)
    return shch_va

def restore_stock_chapters_hooks_if_needed(slps_path: str):
    """Restores stock PH[0] hooks if SLPS was previously expanded and SC.AFS is back to 8 files."""
    with open(slps_path, "rb") as f:
        data = bytearray(f.read())
    segs = parse_elf_load_segs(data)
    changed = False
    for va, stock_word in STOCK_CHAP_INSNS:
        foff = elf_vaddr_to_file(va, segs)
        if struct.unpack_from("<I", data, foff)[0] != stock_word:
            struct.pack_into("<I", data, foff, stock_word)
            changed = True
    if changed:
        with open(slps_path, "wb") as f:
            f.write(data)


class ShanaIsoHandler(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana ISO Studio")
        self.geometry("500x380")
        self.resizable(False, False)
        
        import ctypes
        myappid = 'shana.iso.handler'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        
        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "domino.ico")
        if os.path.exists(icon_path):
            self.iconbitmap(icon_path)
            
        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        self.rebuilder_path = None 
        
        self.setup_ui()

    def setup_ui(self):
        tk.Label(self, text="Dump/Rebuild Shana ISO", font=("Georgia", 14, "bold")).pack(pady=(15, 5))
        
        # --- ISO Selection Frame ---
        frame1 = tk.Frame(self)
        frame1.pack(pady=5)
        
        tk.Label(frame1, text="Base ISO File:", font=("Georgia", 10)).grid(row=0, column=0, padx=5)
        
        self.cbo_iso = ttk.Combobox(frame1, state="readonly", width=37, font=("Georgia", 9))
        self.cbo_iso.grid(row=0, column=1, padx=5)
        self.cbo_iso.bind("<<ComboboxSelected>>", self.on_iso_selected)
        
        tk.Button(frame1, text="Refresh", command=self.refresh_iso_list, font=("Georgia", 9)).grid(row=0, column=2, padx=5)
        
        self.btn_extract = tk.Button(self, text="Dump ISO and patch MD5", command=self.run_extract_patch, bg="lightblue", font=("Georgia", 11, "bold"), width=35)
        self.btn_extract.pack(pady=10)
        
        # --- Memory Allocator Frame ---
        frame2 = tk.Frame(self)
        frame2.pack(pady=5)
        
        tk.Label(frame2, text="Script files base value (KB):", font=("Georgia", 10)).grid(row=0, column=0, padx=5)
        
        self.ent_kb = tk.Entry(frame2, width=8, font=("Georgia", 10), justify="center")
        self.ent_kb.grid(row=0, column=1, padx=5)
        
        self.btn_patch_mem = tk.Button(frame2, text="Patch SLPS Size", command=self.run_patch_allocator, bg="khaki", font=("Georgia", 10, "bold"), width=18)
        self.btn_patch_mem.grid(row=0, column=2, padx=5)

        # --- Rebuild Frame ---
        self.btn_rebuild = tk.Button(self, text="Rebuild ISO", command=self.run_rebuild, bg="lightgreen", font=("Georgia", 11, "bold"), width=35)
        self.btn_rebuild.pack(pady=10)
        
        self.lbl_status = tk.Label(self, text="Ready.", fg="gray", font=("Georgia", 9))
        self.lbl_status.pack(pady=5)
        
        self.refresh_iso_list()

    def refresh_iso_list(self):
        iso_files = []
        for f in os.listdir(self.base_dir):
            full_path = os.path.join(self.base_dir, f)
            if f.lower().endswith('.iso') and os.path.isfile(full_path):
                iso_files.append(f)

        self.cbo_iso['values'] = iso_files
        
        if iso_files:
            self.cbo_iso.current(0)
            self.on_iso_selected()
        else:
            self.cbo_iso.set("No ISOs found in bin folder")
            self.ent_kb.delete(0, tk.END)
            self.ent_kb.insert(0, "96")

    def on_iso_selected(self, event=None):
        """Reads the SLPS inside the extracted folder to auto-fill the correct KB size."""
        self.ent_kb.delete(0, tk.END)
        self.ent_kb.insert(0, "96")
        
        iso_dir, base_name, name_no_ext, extracted_folder = self.get_iso_paths()
        if not extracted_folder: return
        
        slps_path = os.path.join(extracted_folder, "SLPS_255.99")
        
        if os.path.exists(slps_path):
            try:
                with open(slps_path, 'rb') as f:
                    slps_data = f.read()
                segs = parse_elf_load_segs(slps_data)
                hi_off = elf_vaddr_to_file(0x001AC294, segs)
                lo_off = elf_vaddr_to_file(0x001AC29C, segs)
                upper_half = struct.unpack_from('<H', slps_data, hi_off)[0]
                lower_half = struct.unpack_from('<H', slps_data, lo_off)[0]
                byte_size = (upper_half << 16) | lower_half
                kb_val = byte_size // 1024

                self.ent_kb.delete(0, tk.END)
                self.ent_kb.insert(0, str(kb_val))
            except Exception:
                pass

    def verify_rebuilder_exists(self):
        possible_names = ["ps2_iso_rebuilder.exe", "ps2 iso rebuilder.exe", "PS2_ISO_Rebuilder.exe"]
        for name in possible_names:
            path = os.path.join(self.base_dir, name)
            if os.path.exists(path):
                self.rebuilder_path = path
                return True
                
        messagebox.showerror("Missing Tool", 
            "Cannot find ps2_iso_rebuilder.exe in the bin folder.\n\n"
            "Please download it from the drive link and place it in the same folder as this script.")
        return False

    def get_iso_paths(self):
        base_name = self.cbo_iso.get()
        if not base_name or base_name == "No ISOs found in bin folder":
            return None, None, None, None

        iso_path = os.path.join(self.base_dir, base_name)
        if not os.path.exists(iso_path):
            return None, None, None, None

        iso_dir = self.base_dir 
        name_no_ext = os.path.splitext(base_name)[0]
        
        expected_folder = os.path.join(iso_dir, f"@{base_name}")
        if not os.path.exists(expected_folder):
            expected_folder = os.path.join(iso_dir, f"@{base_name.upper()}")

        return iso_dir, base_name, name_no_ext, expected_folder

    def run_rebuilder_subprocess(self, action_char, name_no_ext, iso_dir):
        if " " in name_no_ext:
            raise Exception(f"The ISO filename '{name_no_ext}' contains spaces.\n\nThe Rebuilder tool will crash if it detects spaces. Please rename your ISO (e.g., 'Shana.iso') and click Refresh.")

        messagebox.showinfo("Automation Ready", 
            "The console window will now open.\n\n"
            "Please DO NOT click your mouse or type anything while the script automatically types the commands.\n\n"
            "The window will automatically close itself when the process is finished.")

        vbs_path = os.path.join(iso_dir, "auto_keys.vbs")

        with open(vbs_path, "w") as f:
            f.write(f'''
Set WshShell = WScript.CreateObject("WScript.Shell")
WScript.Sleep 1000
WshShell.SendKeys "{action_char}"
WScript.Sleep 500
WshShell.SendKeys "{name_no_ext}{{ENTER}}"
WScript.Sleep 1000
WshShell.SendKeys "{{ENTER}}"
''')

        try:
            proc = subprocess.Popen([self.rebuilder_path], cwd=iso_dir, creationflags=subprocess.CREATE_NEW_CONSOLE)
            subprocess.run(["cscript", "//nologo", vbs_path], cwd=iso_dir, creationflags=subprocess.CREATE_NO_WINDOW)
            proc.wait()
        finally:
            if os.path.exists(vbs_path): os.remove(vbs_path)

    # ==========================================
    # PHASE 1: EXTRACT & PATCH SLPS (MD5 Bypass)
    # ==========================================
    def run_extract_patch(self):
        if not self.verify_rebuilder_exists(): return
        
        iso_dir, base_name, name_no_ext, expected_folder = self.get_iso_paths()
        if not iso_dir:
            messagebox.showerror("Error", "Please select a valid ISO file from the dropdown.")
            return

        if os.path.exists(expected_folder):
            overwrite = messagebox.askyesno("Overwrite Warning", 
                f"The extracted folder '{os.path.basename(expected_folder)}' already exists.\n\n"
                "Redumping the ISO will completely OVERWRITE any modified files inside this folder (like your custom scripts, textures, or videos).\n\n"
                "Are you absolutely sure you want to extract and overwrite?")
            if not overwrite:
                return

        self.btn_extract.config(state=tk.DISABLED)
        self.btn_patch_mem.config(state=tk.DISABLED)
        self.btn_rebuild.config(state=tk.DISABLED)
        self.lbl_status.config(text="Extracting ISO contents... (Please wait)", fg="blue")

        def thread_task():
            try:
                self.run_rebuilder_subprocess('e', name_no_ext, iso_dir)
                
                _, _, _, valid_folder = self.get_iso_paths()
                if not os.path.exists(valid_folder):
                    raise Exception(f"Expected extracted directory '{valid_folder}' was not created. Did the rebuilder fail?")

                slps_path = os.path.join(valid_folder, "SLPS_255.99")
                if not os.path.exists(slps_path):
                    raise Exception(f"Could not find SLPS_255.99 in {valid_folder}")

                self.lbl_status.config(text="Applying MD5 Bypass Patch to SLPS...")
                md5_hex = (
                    "000000002D380001FFFFAA240000000003490A000F0049250349090009002129"
                    "0000000000000000F0FFA924000000002D5000000080053C1000A5342A282501"
                    "000000000000000001000A240000000000000000000089DC80FFC62408008DDC"
                    "8100C128180085DC10008CDC20008BDC28008ADC2D700901300089DC2D68ED00"
                    "380088DC2D68A501400087DC2D60CC01480085DC2D608B012D68AA0150008BDC"
                    "58008ADC2D6089012D68A801600089DC2D608701680088DC2D68A501700087DC"
                    "780085DC2D608B012D58AA012D5089012D4868012D4047012D38250100000000"
                    "80008424000000000000000000000000000089DCF0FFC624080085DC2D400901"
                    "2D38E500000000001000842400000000000000000000000000000000"
                )
                md5_bytes = bytes.fromhex(md5_hex)

                with open(slps_path, 'r+b') as f:
                    slps_data = f.read()
                    segs = parse_elf_load_segs(slps_data)
                    md5_off = elf_vaddr_to_file(0x0019BCA0, segs)
                    f.seek(md5_off)
                    f.write(md5_bytes)

                self.lbl_status.config(text="Prerequisite Patch Complete!", fg="green")
                messagebox.showinfo("Success", "ISO Extracted, filelist generated, and MD5 bypassed successfully.")

                self.on_iso_selected()

            except Exception as e:
                self.lbl_status.config(text="An error occurred.", fg="red")
                messagebox.showerror("Process Error", str(e))
            finally:
                self.btn_extract.config(state=tk.NORMAL)
                self.btn_patch_mem.config(state=tk.NORMAL)
                self.btn_rebuild.config(state=tk.NORMAL)

        threading.Thread(target=thread_task, daemon=True).start()

    # ==========================================
    # PHASE 2: SCRIPT SIZE ALLOCATOR PATCH
    # ==========================================
    def run_patch_allocator(self):
        iso_dir, base_name, name_no_ext, extracted_folder = self.get_iso_paths()
        if not iso_dir or not os.path.exists(extracted_folder):
            messagebox.showerror("Error", "Extracted ISO directory not found.\nPlease run the Prerequisite extract step first.")
            return

        slps_path = os.path.join(extracted_folder, "SLPS_255.99")
        if not os.path.exists(slps_path):
            messagebox.showerror("Error", "Could not find SLPS_255.99 inside the extracted directory.")
            return

        try:
            kb_val = int(self.ent_kb.get().strip())
            if kb_val <= 0: raise ValueError
        except ValueError:
            messagebox.showerror("Input Error", "Please enter a valid integer greater than 0 for the KB size.")
            return

        try:
            byte_size = kb_val * 1024
            
            upper_half = (byte_size >> 16) & 0xFFFF
            lower_half = byte_size & 0xFFFF
            
            upper_bytes = struct.pack('<H', upper_half)
            lower_bytes = struct.pack('<H', lower_half)

            with open(slps_path, 'r+b') as f:
                slps_data = f.read()
                segs = parse_elf_load_segs(slps_data)
                hi_off = elf_vaddr_to_file(0x001AC294, segs)
                lo_off = elf_vaddr_to_file(0x001AC29C, segs)
                f.seek(hi_off)
                f.write(upper_bytes)
                f.seek(lo_off)
                f.write(lower_bytes)
                
            self.lbl_status.config(text=f"Allocator patched to {kb_val} KB!", fg="green")
            messagebox.showinfo("Success", f"Script memory allocator successfully expanded to {kb_val} KB.")
            
        except Exception as e:
            self.lbl_status.config(text="An error occurred.", fg="red")
            messagebox.showerror("Patch Error", str(e))

    # ==========================================
    # PHASE 3: RUN AFS SECTOR FIXERS & REBUILD
    # ==========================================
    SLPS_SECTOR_TABLES = [
        ("SC.AFS", 0x00238AE0, 8,   None),
        ("PT.AFS", 0x00238B00, 44,  None),
        ("BK.AFS", 0x002392C0, 212, None),
        ("BU.AFS", 0x00239610, 88,  (0x001B1AC8, 0x001B1AD0)),
        ("SP.AFS", 0x0023B330, 81,  (0x001B1ABC, 0x001B1AF4)),
    ]

    def run_rebuild(self):
        if not self.verify_rebuilder_exists(): return
        
        iso_dir, base_name, name_no_ext, extracted_folder = self.get_iso_paths()
        if not iso_dir or not os.path.exists(extracted_folder):
            messagebox.showerror("Error", "Extracted ISO directory not found.\nPlease run the prerequisite patch first.")
            return

        slps_path = os.path.join(extracted_folder, "SLPS_255.99")
        if not os.path.exists(slps_path):
            messagebox.showerror("Error", "Could not find SLPS_255.99 inside the extracted directory.")
            return

        afs_targets = []
        missing_files = []
        for filename, slps_offset, expected_count, ptr_xref in self.SLPS_SECTOR_TABLES:
            afs_path = os.path.join(extracted_folder, "DATA", filename)
            if not os.path.exists(afs_path):
                missing_files.append(filename)
            else:
                afs_targets.append((filename, afs_path, slps_offset, expected_count, ptr_xref))

        if missing_files:
            messagebox.showerror(
                "Error",
                "Could not find the following archive(s) in DATA:\n" + ", ".join(missing_files)
            )
            return

        # Prompt before spawning the rebuild thread if SC.AFS has more than 8 files
        expand_sc_chapters = False
        sc_path = os.path.join(extracted_folder, "DATA", "SC.AFS")
        try:
            with open(sc_path, "rb") as f:
                if f.read(4) == b"AFS\x00":
                    sc_count, = struct.unpack("<I", f.read(4))
                    if sc_count > 8:
                        expand_sc_chapters = messagebox.askyesno(
                            "Expand Script Chapter Allocation?",
                            f"SC.AFS contains {sc_count} files (the stock game expects 8).\n\n"
                            f"Would you like to expand SLPS_255.99 via PH[1] (4 KB) to support all {sc_count} "
                            f"chapters and enable the custom Jump-to-Chapter opcode (-32)?\n\n"
                            f"• Yes: Expand SLPS for all {sc_count} chapters.\n"
                            f"• No: Keep stock 8-chapter mode and skip the extra {sc_count - 8} file(s)."
                        )
        except Exception as e:
            messagebox.showerror("Error", f"Failed to inspect SC.AFS:\n{str(e)}")
            return

        self.btn_extract.config(state=tk.DISABLED)
        self.btn_patch_mem.config(state=tk.DISABLED)
        self.btn_rebuild.config(state=tk.DISABLED)
        self.lbl_status.config(text="Patching SLPS sector tables (SC, PT, BK, BU, SP)...", fg="blue")

        def thread_task():
            try:
                ext_chap_info = None
                for filename, afs_path, slps_offset, expected_count, ptr_xref in afs_targets:
                    self.lbl_status.config(text=f"Patching SLPS sector table for {filename}...")
                    res = self.patch_slps_file_table(
                        afs_path, slps_path, slps_offset, expected_count,
                        filename, ptr_xref, expand_sc_chapters=expand_sc_chapters
                    )
                    if res is not None:
                        ext_chap_info = res
                
                self.lbl_status.config(text="Compiling New ISO... (Please wait)")
                self.run_rebuilder_subprocess('r', name_no_ext, iso_dir)

                self.lbl_status.config(text="ISO Rebuild Complete!", fg="green")
                extra_msg = ""
                if ext_chap_info is not None:
                    mode, ch_cnt, shch_va = ext_chap_info
                    if mode == "expanded":
                        extra_msg = (
                            f"\n\nExtended Chapter Engine active ({ch_cnt} chapters via PH[1] @ 0x{shch_va:08X}):\n"
                            f"• Custom Opcode -32 (Jump to Chapter: 1..{ch_cnt}, 0=End) enabled."
                        )
                    elif mode == "skipped":
                        extra_msg = (
                            f"\n\nStock 8-chapter mode kept: patched the first 8 SC.AFS entries and "
                            f"skipped the extra {ch_cnt - 8} file(s)."
                        )
                messagebox.showinfo(
                    "Success",
                    f"SLPS sector tables (SC, PT, BK, BU, SP) patched and ISO rebuilt successfully.{extra_msg}\n\n"
                    f"Your new ISO is located at: {iso_dir}"
                )

            except Exception as e:
                self.lbl_status.config(text="An error occurred.", fg="red")
                messagebox.showerror("Rebuild Error", str(e))
            finally:
                self.btn_extract.config(state=tk.NORMAL)
                self.btn_patch_mem.config(state=tk.NORMAL)
                self.btn_rebuild.config(state=tk.NORMAL)

        threading.Thread(target=thread_task, daemon=True).start()

    def patch_slps_file_table(
        self, afs_path, slps_path, stock_vaddr, expected_count,
        label="AFS", ptr_xref=None, expand_sc_chapters=False
    ):
        with open(afs_path, 'rb') as f:
            magic = f.read(4)
            if magic != b'AFS\x00':
                raise Exception(f"Invalid {label} header. File may be corrupted.")

            file_count, = struct.unpack('<I', f.read(4))
            entries = [struct.unpack('<II', f.read(8)) for _ in range(file_count)]

        if label == "SC.AFS":
            if file_count < 8:
                raise Exception(f"SC.AFS reports only {file_count} files (minimum 8 required).")
            if file_count > 8 and expand_sc_chapters:
                if file_count > SLPS_MAX_CHAPTERS:
                    raise Exception(f"SC.AFS has {file_count} files, exceeding extended chapter cap ({SLPS_MAX_CHAPTERS}).")
                entries_to_patch = entries
            else:
                # Stock 8 files, or user declined expansion -> skip any extra files beyond 8
                entries_to_patch = entries[:8]
        else:
            entries_to_patch = entries

        first_offset = next((off for off, _ in entries_to_patch if off > 0), 0)
        new_array = bytearray()

        for idx, (file_offset, file_size) in enumerate(entries_to_patch):
            if file_offset >= first_offset and file_size > 0:
                if (file_offset - first_offset) % 2048 != 0:
                    raise Exception(f"{label} entry #{idx} offset (0x{file_offset:X}) is not 0x800-aligned.")
                relative_offset = (file_offset - first_offset) // 2048
            else:
                relative_offset = 0

            sectors = math.ceil(file_size / 2048)

            if relative_offset > 0xFFFF or sectors > 0xFFFF:
                raise Exception(
                    f"{label} entry #{idx} exceeds 16-bit sector limit "
                    f"(rel_sector={relative_offset}, sectors={sectors})."
                )

            new_array.extend(struct.pack('<HH', relative_offset, sectors))

        if label == "SC.AFS":
            if file_count > 8 and expand_sc_chapters:
                shch_va = apply_extended_chapters_patch(slps_path, file_count, bytes(new_array))
                return ("expanded", file_count, shch_va)
            else:
                with open(slps_path, 'rb') as f:
                    slps_data = f.read()
                segs = parse_elf_load_segs(slps_data)
                injection_offset = elf_vaddr_to_file(stock_vaddr, segs)
                if injection_offset is None:
                    raise Exception(f"Could not resolve {label} table RAM 0x{stock_vaddr:08X} in SLPS_255.99.")
                with open(slps_path, 'r+b') as f:
                    f.seek(injection_offset)
                    f.write(new_array)
                restore_stock_chapters_hooks_if_needed(slps_path)
                if file_count > 8:
                    return ("skipped", file_count, None)
                return None

        with open(slps_path, 'rb') as f:
            slps_data = f.read()
        segs = parse_elf_load_segs(slps_data)
        is_expanded = (ptr_xref is not None) and has_sprite_ext_segment(slps_data, segs)
        table_va = read_mips_lui_addiu(slps_data, segs, *ptr_xref) if ptr_xref else stock_vaddr
        injection_offset = elf_vaddr_to_file(table_va, segs)
        if injection_offset is None:
            raise Exception(f"Could not resolve {label} table RAM 0x{table_va:08X} in SLPS_255.99.")

        if is_expanded:
            if file_count > SLPS_MAX_POSES:
                raise Exception(f"{label} has {file_count} files, exceeding expanded SLPS cap ({SLPS_MAX_POSES}).")
        elif file_count != expected_count:
            raise Exception(
                f"{label} reports {file_count} files, but stock SLPS table at 0x{table_va:08X} expects {expected_count}.\n"
                f"Use 'Append New ID to SLPS' in Shana Texture Studio first to expand the {label} table."
            )

        with open(slps_path, 'r+b') as f:
            f.seek(injection_offset)
            f.write(new_array)
        return None

if __name__ == "__main__":
    app = ShanaIsoHandler()
    app.mainloop()