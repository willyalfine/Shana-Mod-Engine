import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import subprocess
import os
import threading
import struct
import math
import json
from datetime import datetime

SLPS_SPRITE_EXT_MAGIC = b"SHSP"
SLPS_UI_EXT_MAGIC     = b"SHUI"
SLPS_ALBM_EXT_MAGIC   = b"SHANALBM"
SLPS_MAX_POSES        = 512

SLPS_CHAP_EXT_MAGIC   = b"SHCH"
SLPS_CHAP_EXT_SIZE    = 0x1000  # 4 KB in PH[1] (code + up to 256-entry SC sector table)
SLPS_MAX_CHAPTERS     = 64
CODE_XREF_CACHE_FILE  = "slps_code_xrefs.json"

# Stock retail values at key .text sites in SLPS_255.99
STOCK_SC_TABLE_VA     = 0x00238AE0
STOCK_PT_TABLE_VA     = 0x00238B00
STOCK_BK_TABLE_VA     = 0x002392C0
STOCK_BU_TABLE_VA     = 0x00239610
STOCK_SP_TABLE_VA     = 0x0023B330
STOCK_PR_TABLE_VA     = 0x00238900

STOCK_HEAP_BASE_VA    = 0x00352B80
STOCK_HEAP_SIZE_VAL   = 0xFFFFFFFF
STOCK_SCRIPT_KB       = 96
STOCK_PR_HEAP_BYTES   = 0x00231000
STOCK_PR_PAL0_OFF     = 0x00225800

MD5_BYPASS_HEX = (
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
MD5_BYPASS_BYTES = bytes.fromhex(MD5_BYPASS_HEX)

# Original PH[0] instructions modified when SC.AFS has > 8 chapters
STOCK_CHAP_INSNS = [
    (0x001A7768, 0x28E20008),  # slti  $v0, $a3, 8
    (0x001A777C, 0x3C020024),  # lui   $v0, 0x0024
    (0x001A7788, 0x24428AE2),  # addiu $v0, $v0, -29982 (0x00238AE2 = STOCK_SC_TABLE_VA + 2)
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


# ==========================================
# ELF & CODE-POINTER-FIRST RESOLUTION HELPERS
# ==========================================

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


def parse_elf_all_phdrs(data: bytes):
    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    phdrs = []
    for i in range(e_phnum):
        fields = struct.unpack_from("<8I", data, e_phoff + i * e_phentsize)
        phdrs.append({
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
    return e_phoff, e_phentsize, e_phnum, phdrs


def elf_vaddr_to_file(vaddr: int, segs):
    for p_vaddr, p_off, p_filesz in segs:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_off + (vaddr - p_vaddr)
    return None


def find_containing_seg(vaddr: int, segs):
    for p_vaddr, p_off, p_filesz in segs:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_vaddr, p_off, p_filesz
    return None


def read_u32_at_va(data: bytes, segs, va: int):
    fo = elf_vaddr_to_file(va, segs)
    if fo is None or fo + 4 > len(data):
        return None
    return struct.unpack_from("<I", data, fo)[0]


def read_mips_lui_addiu(data: bytes, segs, lui_va: int, addiu_va: int) -> int:
    """Resolves a MIPS LUI + signed-offset (ADDIU/LW/LHU/SW/SH) pair in .text."""
    f_hi = elf_vaddr_to_file(lui_va, segs)
    f_lo = elf_vaddr_to_file(addiu_va, segs)
    if f_hi is None or f_lo is None:
        raise ValueError(f"Code pointer site (0x{lui_va:08X}, 0x{addiu_va:08X}) is outside ELF segments.")
    hi = struct.unpack_from("<I", data, f_hi)[0] & 0xFFFF
    lo = struct.unpack_from("<I", data, f_lo)[0] & 0xFFFF
    slo = lo - 0x10000 if (lo & 0x8000) else lo
    return ((hi << 16) + slo) & 0xFFFFFFFF


def read_mips_lui_ori(data: bytes, segs, lui_va: int, ori_va: int) -> int:
    """Resolves a MIPS LUI + unsigned-immediate (ORI) pair in .text."""
    f_hi = elf_vaddr_to_file(lui_va, segs)
    f_lo = elf_vaddr_to_file(ori_va, segs)
    if f_hi is None or f_lo is None:
        raise ValueError(f"Code immediate site (0x{lui_va:08X}, 0x{ori_va:08X}) is outside ELF segments.")
    hi = struct.unpack_from("<I", data, f_hi)[0] & 0xFFFF
    lo = struct.unpack_from("<I", data, f_lo)[0] & 0xFFFF
    return ((hi << 16) | lo) & 0xFFFFFFFF


def decode_mips_jump_target(insn_word: int, insn_va: int):
    """Returns jump target VA if insn_word is J (op=2) or JAL (op=3), else None."""
    op = (insn_word >> 26) & 0x3F
    if op in (2, 3):
        return ((insn_va + 4) & 0xF0000000) | ((insn_word & 0x03FFFFFF) << 2)
    return None


def discover_or_load_extra_sector_xrefs(data: bytes, segs, cache_dir: str = None) -> dict:
    """
    Auto-discovers & caches .text LUI/ADDIU pointer sites for PT.AFS (0x00238B00) and
    BK.AFS (0x002392C0) when they are at stock addresses so that if they are later
    relocated in code, ISOHandler still follows the .text code pointer automatically.
    """
    cache_path = os.path.join(cache_dir, CODE_XREF_CACHE_FILE) if cache_dir else None
    cached = {}
    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                raw_c = json.load(f)
            for k, v in raw_c.items():
                if isinstance(v, list) and len(v) == 3:
                    cached[k] = (int(v[0]), int(v[1]), int(v[2]))
        except Exception:
            cached = {}

    need = {
        "PT.AFS": STOCK_PT_TABLE_VA,
        "BK.AFS": STOCK_BK_TABLE_VA,
    }
    missing = {lbl: sva for lbl, sva in need.items() if lbl not in cached}
    if not missing:
        return cached

    # Scan .text (0x00100000 .. 0x001EFE00) for LUI + ADDIU/LHU pairs targeting stock_va or stock_va + 2
    text_lo = 0x00100000
    text_hi = 0x001EFE00
    fo_lo = elf_vaddr_to_file(text_lo, segs)
    fo_hi = elf_vaddr_to_file(text_hi - 4, segs)
    if fo_lo is None or fo_hi is None or fo_hi <= fo_lo:
        return cached

    n_words = (fo_hi - fo_lo) // 4 + 1
    words = struct.unpack_from(f"<{n_words}I", data, fo_lo)
    reg_lui = {}
    updated = False

    for idx, w in enumerate(words):
        va = text_lo + idx * 4
        if w == 0x03E00008:  # jr $ra
            reg_lui.clear()
            continue
        op = (w >> 26) & 0x3F
        if op == 0x03:  # jal
            reg_lui.clear()
            continue
        rs = (w >> 21) & 0x1F
        rt = (w >> 16) & 0x1F
        rd = (w >> 11) & 0x1F
        imm = w & 0xFFFF
        simm = imm - 0x10000 if (imm & 0x8000) else imm

        if op == 0x0F and rt != 0:  # lui
            reg_lui[rt] = (imm << 16, va, idx)
        elif op == 0x00 and (w & 0x3F) in (0x21, 0x25, 0x2D) and rs in reg_lui:
            # addu/move/daddu propagating upper half into indexed base reg for lhu/lw
            hi_val, hi_va, hi_idx = reg_lui[rs]
            if idx - hi_idx <= 24 and rd != 0:
                reg_lui[rd] = (hi_val, hi_va, hi_idx)
        elif op in (0x09, 0x23, 0x25) and rs in reg_lui:  # addiu, lw, lhu
            hi_val, hi_va, hi_idx = reg_lui[rs]
            if idx - hi_idx <= 28:
                resolved = (hi_val + simm) & 0xFFFFFFFF
                for lbl, sva in list(missing.items()):
                    if resolved in (sva, sva + 2):
                        cached[lbl] = (hi_va, va, resolved - sva)
                        del missing[lbl]
                        updated = True
            if rt in reg_lui:
                del reg_lui[rt]
            if not missing:
                break

    if updated and cache_path:
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump({k: list(v) for k, v in cached.items()}, f, indent=2)
        except Exception:
            pass
    return cached


def resolve_live_sc_code_state(data: bytes, segs) -> dict:
    """
    Checks the SC.AFS loader & story/VM hook instructions in .text FIRST (before scanning PH[1]):
      - (0x001A777C, 0x001A7788) -> live SC.AFS sector table address (+2 in code)
      - 0x001A7768 & 0x001C7D90  -> live SC.AFS chapter count cap
      - 0x001AA3F0 & 0x001C2384  -> live Story State & Opcode -32 jump targets
    """
    ptr_plus2 = read_mips_lui_addiu(data, segs, 0x001A777C, 0x001A7788)
    live_table_va = (ptr_plus2 - 2) & 0xFFFFFFFF

    w_cap1 = read_u32_at_va(data, segs, 0x001A7768) or 0x28E20008
    w_cap2 = read_u32_at_va(data, segs, 0x001C7D90) or 0x2A010008
    cap1 = w_cap1 & 0xFFFF
    cap2 = w_cap2 & 0xFFFF

    w_story = read_u32_at_va(data, segs, 0x001AA3F0) or 0x2C610020
    w_vm    = read_u32_at_va(data, segs, 0x001C2384) or 0x10000869
    story_jmp = decode_mips_jump_target(w_story, 0x001AA3F0) if w_story != 0x2C610020 else None
    vm_jmp    = decode_mips_jump_target(w_vm, 0x001C2384) if w_vm != 0x10000869 else None

    is_relocated = (live_table_va != STOCK_SC_TABLE_VA)
    shch_va = None
    shch_foff = None
    shch_chapters = None
    if is_relocated and live_table_va >= 0x280:
        cand_va = live_table_va - 0x280
        cand_fo = elf_vaddr_to_file(cand_va, segs)
        if cand_fo is not None and cand_fo + 16 <= len(data) and data[cand_fo : cand_fo + 4] == SLPS_CHAP_EXT_MAGIC:
            shch_va = cand_va
            shch_foff = cand_fo
            shch_chapters = struct.unpack_from("<I", data, cand_fo + 12)[0]

    is_modded = (
        is_relocated
        or cap1 != 8
        or cap2 != 8
        or story_jmp is not None
        or vm_jmp is not None
    )
    return {
        "table_va": live_table_va,
        "is_relocated": is_relocated,
        "cap_loader": cap1,
        "cap_scene": cap2,
        "story_hook_va": story_jmp,
        "vm_op32_hook_va": vm_jmp,
        "shch_va": shch_va,
        "shch_foff": shch_foff,
        "shch_chapters": shch_chapters,
        "is_modded": is_modded,
    }


def apply_extended_chapters_patch(slps_path: str, num_chapters: int, sc_table_bytes: bytes):
    """
    Code-pointer-first extended chapter patcher:
      1. Checks (0x001A777C, 0x001A7788) in .text FIRST to see where the SC.AFS sector table
         currently points.
         - If it already points to an SHCH block (live_table_va - 0x280 == 'SHCH'), updates that
           exact SHCH block in place without blind-scanning PH[1].
         - If it points to a custom external non-SHCH relocated table that fits `sc_table_bytes`,
           updates that relocated table directly in place and updates the chapter count caps.
      2. Otherwise allocates (or reuses) a 4 KB SHCH block in PH[1], updates crt0 SetupHeap,
         and repoints (0x001A777C, 0x001A7788) + Story/VM hooks.
    Returns (mode_tag, target_va).
    """
    with open(slps_path, "rb") as f:
        data = bytearray(f.read())

    segs = parse_elf_load_segs(data)
    sc_state = resolve_live_sc_code_state(data, segs)

    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    if e_phnum < 2:
        raise Exception("SLPS_255.99 does not have a second program header slot (PH[1]).")

    ph1_hdr_off = e_phoff + e_phentsize
    p_type, p_off, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, p_align = struct.unpack_from("<8I", data, ph1_hdr_off)

    # --- PATH A: Code pointer ALREADY points to a custom non-SHCH relocated table ---
    if sc_state["is_relocated"] and sc_state["shch_va"] is None:
        live_va = sc_state["table_va"]
        fo_start = elf_vaddr_to_file(live_va, segs)
        fo_end = elf_vaddr_to_file(live_va + len(sc_table_bytes) - 1, segs)
        if fo_start is not None and fo_end is not None:
            data[fo_start : fo_start + len(sc_table_bytes)] = sc_table_bytes
            stock_sc_off = elf_vaddr_to_file(STOCK_SC_TABLE_VA, segs)
            if stock_sc_off is not None:
                data[stock_sc_off : stock_sc_off + 32] = sc_table_bytes[:32]
            struct.pack_into("<I", data, elf_vaddr_to_file(0x001A7768, segs), _enc_slti(2, 7, num_chapters))
            struct.pack_into("<I", data, elf_vaddr_to_file(0x001C7D90, segs), _enc_slti(1, 16, num_chapters))
            with open(slps_path, "wb") as f:
                f.write(data)
            return ("custom_ptr", live_va)

    # --- PATH B: Code pointer ALREADY points directly to an active SHCH block ---
    shch_va = None
    shch_foff = None
    new_filesz, new_memsz = p_filesz, p_memsz

    if sc_state["shch_va"] is not None and sc_state["shch_foff"] is not None:
        shch_va = sc_state["shch_va"]
        shch_foff = sc_state["shch_foff"]
        if p_type == 1 and p_vaddr <= shch_va < p_vaddr + max(p_filesz, SLPS_CHAP_EXT_SIZE):
            if (p_flags & 1) == 0:
                struct.pack_into("<I", data, ph1_hdr_off + 24, p_flags | 7)
    else:
        # --- PATH C: Code pointer is still stock (0x00238AE0) -> check PH[1] to reuse or allocate SHCH ---
        if p_type != 1:
            raise Exception(f"PH[1] is not PT_LOAD (type={p_type}).")

        shch_rel = None
        if p_filesz >= SLPS_CHAP_EXT_SIZE:
            for rel in range(0, p_filesz - SLPS_CHAP_EXT_SIZE + 1, 0x40):
                if data[p_off + rel : p_off + rel + 4] == SLPS_CHAP_EXT_MAGIC:
                    shch_rel = rel
                    break

        if shch_rel is not None:
            shch_va = p_vaddr + shch_rel
            shch_foff = p_off + shch_rel
            if (p_flags & 1) == 0:
                struct.pack_into("<I", data, ph1_hdr_off + 24, p_flags | 7)
        elif p_filesz == 0 and p_memsz == 0:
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

    # Bump crt0 SetupHeap (0x001001D0 / 0x001001D8) + libkernl _end (0x001F0294) if PH[1] sits in low RAM
    if p_type == 1 and p_vaddr < 0x01000000 and new_memsz > 0:
        cur_heap = read_mips_lui_addiu(data, segs, 0x001001D0, 0x001001D8)
        min_heap = (p_vaddr + new_memsz + 0x7F) & ~0x7F
        if cur_heap < min_heap:
            delta = min_heap - cur_heap
            hi, lo = split_lui_addiu(min_heap)
            struct.pack_into("<I", data, elf_vaddr_to_file(0x001001D0, segs), _enc_lui(4, hi))
            struct.pack_into("<I", data, elf_vaddr_to_file(0x001001D8, segs), _enc_addiu(4, 4, lo))
            struct.pack_into("<I", data, elf_vaddr_to_file(0x001F0294, segs), min_heap)

            cur_size = read_mips_lui_addiu(data, segs, 0x001001D4, 0x001001DC)
            if cur_size != 0xFFFFFFFF and cur_size > delta:
                s_hi, s_lo = split_lui_addiu(cur_size - delta)
                struct.pack_into("<I", data, elf_vaddr_to_file(0x001001D4, segs), _enc_lui(5, s_hi))
                struct.pack_into("<I", data, elf_vaddr_to_file(0x001001DC, segs), _enc_addiu(5, 5, s_lo))

    # Keep stock 8-entry table at 0x00238AE0 mirrored for the first 8 chapters
    stock_sc_off = elf_vaddr_to_file(STOCK_SC_TABLE_VA, segs)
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
    return ("shch", shch_va)


def restore_stock_chapters_hooks_if_needed(slps_path: str):
    """Restores stock PH[0] hooks ONLY if SLPS previously used SHCH and SC.AFS is back to 8 files."""
    with open(slps_path, "rb") as f:
        data = bytearray(f.read())
    segs = parse_elf_load_segs(data)
    sc_state = resolve_live_sc_code_state(data, segs)
    # If pointing to a custom external non-SHCH table, do not wipe custom pointers
    if sc_state["is_relocated"] and sc_state["shch_va"] is None:
        return
    changed = False
    for va, stock_word in STOCK_CHAP_INSNS:
        foff = elf_vaddr_to_file(va, segs)
        if struct.unpack_from("<I", data, foff)[0] != stock_word:
            struct.pack_into("<I", data, foff, stock_word)
            changed = True
    if changed:
        with open(slps_path, "wb") as f:
            f.write(data)


# ==========================================
# COMPREHENSIVE CODE-FIRST SLPS INSPECTOR
# ==========================================

def inspect_slps_executable(data: bytes, cache_dir: str = None) -> dict:
    """
    Inspects SLPS_255.99 by checking .text MIPS code pointers & patch sites FIRST,
    then cross-checking ELF PT_LOAD segments so non-stock modifications are unmistakable.
    """
    segs = parse_elf_load_segs(data)
    e_phoff, e_phentsize, e_phnum, phdrs = parse_elf_all_phdrs(data)
    extra_xrefs = discover_or_load_extra_sector_xrefs(data, segs, cache_dir=cache_dir)

    mods = []

    # 1. MD5 Check @ 0x0019BCA0
    md5_fo = elf_vaddr_to_file(0x0019BCA0, segs)
    md5_bypassed = False
    if md5_fo is not None and md5_fo + len(MD5_BYPASS_BYTES) <= len(data):
        md5_bypassed = (data[md5_fo : md5_fo + 16] == MD5_BYPASS_BYTES[:16])
    if md5_bypassed:
        mods.append("MD5 Filelist Bypass (0x0019BCA0)")

    # 2. Script Buffer Allocator @ 0x001AC294 / 0x001AC29C
    script_alloc_bytes = read_mips_lui_ori(data, segs, 0x001AC294, 0x001AC29C)
    script_kb = script_alloc_bytes // 1024
    script_modded = (script_kb != STOCK_SCRIPT_KB)
    if script_modded:
        mods.append(f"Script RAM Buffer = {script_kb} KB (stock {STOCK_SCRIPT_KB} KB)")

    # 3. crt0 SetupHeap & _end
    heap_base = read_mips_lui_addiu(data, segs, 0x001001D0, 0x001001D8)
    heap_size = read_mips_lui_addiu(data, segs, 0x001001D4, 0x001001DC)
    kern_end  = read_u32_at_va(data, segs, 0x001F0294) or STOCK_HEAP_BASE_VA
    heap_modded = (heap_base != STOCK_HEAP_BASE_VA or heap_size != STOCK_HEAP_SIZE_VAL)

    # 4. SC.AFS Chapter Loader & Hooks (checked via .text code pointers!)
    sc = resolve_live_sc_code_state(data, segs)
    if sc["is_modded"]:
        op32_tag = " + Opcode -32" if sc["vm_op32_hook_va"] else ""
        mods.append(f"SC.AFS Chapters = {sc['cap_loader']}{op32_tag} (table @ 0x{sc['table_va']:08X})")

    # 5. Archive Sector Table Code Pointers (SC, PT, BK, BU, SP)
    bu_sec_va = read_mips_lui_addiu(data, segs, 0x001B1AC8, 0x001B1AD0)
    sp_sec_va = read_mips_lui_addiu(data, segs, 0x001B1ABC, 0x001B1AF4)

    pt_xref = extra_xrefs.get("PT.AFS")
    pt_sec_va = ((read_mips_lui_addiu(data, segs, pt_xref[0], pt_xref[1]) - pt_xref[2]) & 0xFFFFFFFF) if pt_xref else STOCK_PT_TABLE_VA
    bk_xref = extra_xrefs.get("BK.AFS")
    bk_sec_va = ((read_mips_lui_addiu(data, segs, bk_xref[0], bk_xref[1]) - bk_xref[2]) & 0xFFFFFFFF) if bk_xref else STOCK_BK_TABLE_VA

    if pt_sec_va != STOCK_PT_TABLE_VA:
        mods.append(f"PT.AFS Sector Table relocated -> 0x{pt_sec_va:08X}")
    if bk_sec_va != STOCK_BK_TABLE_VA:
        mods.append(f"BK.AFS Sector Table relocated -> 0x{bk_sec_va:08X}")

    # 6. BU / SP Sprite Tables (checked via .text code pointers FIRST!)
    bu_t44_va = read_mips_lui_addiu(data, segs, 0x001AE500, 0x001AE508)
    bu_sub_va = read_mips_lui_addiu(data, segs, 0x001B1E04, 0x001B1E0C)
    bu_sp_cap = (read_u32_at_va(data, segs, 0x001AD998) or 152) & 0xFFFF

    sp_t44_va = read_mips_lui_addiu(data, segs, 0x001AE428, 0x001AE430)
    sp_sub_va = read_mips_lui_addiu(data, segs, 0x001B1EA8, 0x001B1EB0)
    sp_sp_cap = (read_u32_at_va(data, segs, 0x001AC3B0) or 136) & 0xFFFF

    bu_poses, sp_poses = 88, 81
    shsp_seg = find_containing_seg(bu_sec_va, segs) if bu_sec_va != STOCK_BU_TABLE_VA else None
    if shsp_seg and shsp_seg[2] >= 0x40 and data[shsp_seg[1] : shsp_seg[1] + 4] == SLPS_SPRITE_EXT_MAGIC:
        bu_poses, sp_poses = struct.unpack_from("<2H", data, shsp_seg[1] + 4)

    bu_modded = (bu_sec_va != STOCK_BU_TABLE_VA or bu_t44_va != 0x002398D0 or bu_sp_cap != 152)
    sp_modded = (sp_sec_va != STOCK_SP_TABLE_VA or sp_t44_va != 0x0023B5D0 or sp_sp_cap != 136)
    if bu_modded or sp_modded:
        mods.append(f"Character Sprites Expanded (BU {bu_sp_cap} IDs/{bu_poses} poses, SP {sp_sp_cap} IDs/{sp_poses} poses)")

    # 7. PR.BIN Heap Cap & Offset Table Pointers in .text (0x001AC25C/64 & 0x001A7A20/28)
    pr_heap_cap = read_mips_lui_ori(data, segs, 0x001AC25C, 0x001AC264)
    pr_tbl_va   = read_mips_lui_addiu(data, segs, 0x001A7A20, 0x001A7A28)
    pr_tbl_fo   = elf_vaddr_to_file(pr_tbl_va, segs)
    pr_pal0_off = struct.unpack_from("<I", data, pr_tbl_fo + 61 * 4)[0] if (pr_tbl_fo is not None and pr_tbl_fo + 62 * 4 <= len(data)) else STOCK_PR_PAL0_OFF
    pr_modded   = (pr_heap_cap != STOCK_PR_HEAP_BYTES or pr_tbl_va != STOCK_PR_TABLE_VA or pr_pal0_off != STOCK_PR_PAL0_OFF)
    if pr_modded:
        mods.append(f"PR.BIN Expanded/Relocated (Heap 0x{pr_heap_cap:X}, Pal0 0x{pr_pal0_off:X})")

    # 8. UI Cutout Tables & Save/Load Chapter Hooks (checked via .text code pointers FIRST!)
    m_uv_va  = read_mips_lui_addiu(data, segs, 0x001B5760, 0x001B5764)
    m_sz_va  = read_mips_lui_addiu(data, segs, 0x001B5814, 0x001B581C)
    m_cap_raw = (read_u32_at_va(data, segs, 0x001B5724) or 351) & 0xFFFF
    m_cut_cnt = 352 if m_cap_raw == 351 else m_cap_raw

    p0_uv_va = read_mips_lui_addiu(data, segs, 0x001CC96C, 0x001CC9C0)
    p0_sz_va = read_mips_lui_addiu(data, segs, 0x001CCA04, 0x001CCA0C)
    p0_cnt   = (read_u32_at_va(data, segs, 0x001CC964) or 57) & 0xFFFF

    p1_uv_va = read_mips_lui_addiu(data, segs, 0x001DCBDC, 0x001DCBE4)
    p1_sz_va = read_mips_lui_addiu(data, segs, 0x001DCBF8, 0x001DCBFC)
    p1_cnt   = (read_u32_at_va(data, segs, 0x001DCB5C) or 21) & 0xFFFF

    ch_num_w   = read_u32_at_va(data, segs, 0x001D18F4) or 0x0C06D99C
    ch_sub_w   = read_u32_at_va(data, segs, 0x001D191C) or 0x0C06D99C
    ch_xadv_va = read_mips_lui_addiu(data, segs, 0x001D1960, 0x001D1964)
    ch_num_tgt = decode_mips_jump_target(ch_num_w, 0x001D18F4)
    saveload_ui_hooked = (ch_num_tgt is not None and ch_num_tgt != 0x001B6670)

    ui_ch_cnt = 8
    shui_ver = None
    if saveload_ui_hooked:
        shui_seg = find_containing_seg(ch_num_tgt, segs)
        if shui_seg and shui_seg[2] >= 16 and data[shui_seg[1] : shui_seg[1] + 4] == SLPS_UI_EXT_MAGIC:
            shui_ver, hdr_m_cnt, ui_ch_cnt = struct.unpack_from("<3H", data, shui_seg[1] + 4)
            m_cut_cnt = max(m_cut_cnt, hdr_m_cnt)

    ui_cuts_modded = (
        m_uv_va != 0x0023D830
        or p0_uv_va != 0x0023EA60
        or p1_uv_va != 0x002421B0
        or saveload_ui_hooked
        or ch_xadv_va != 0x0023FC40
    )
    if ui_cuts_modded:
        v_lbl = f"SHUI v{shui_ver}" if shui_ver else "Relocated"
        mods.append(f"UI Cutouts & Save/Load Titles ({v_lbl}: {m_cut_cnt} Master, {ui_ch_cnt} Save/Load Ch)")

    # 9. Album String Overflow Segment (SHANALBM)
    albm_va = None
    for ph in phdrs:
        po, pfsz = ph["offset"], ph["filesz"]
        if ph["type"] == 1 and pfsz >= 16 and po + 16 <= len(data) and data[po : po + 8] == SLPS_ALBM_EXT_MAGIC:
            albm_va = ph["vaddr"]
            mods.append(f"Album String Overflow Segment (@ 0x{albm_va:08X})")
            break

    if heap_modded and not mods:
        mods.append(f"crt0 SetupHeap modified (base 0x{heap_base:08X}, size 0x{heap_size:08X})")

    return {
        "file_size": len(data),
        "e_phnum": e_phnum,
        "phdrs": phdrs,
        "is_stock": (len(mods) == 0),
        "mods": mods,
        "md5_bypassed": md5_bypassed,
        "script_kb": script_kb,
        "script_alloc_bytes": script_alloc_bytes,
        "script_modded": script_modded,
        "heap_base": heap_base,
        "heap_size": heap_size,
        "kern_end": kern_end,
        "heap_modded": heap_modded,
        "sc": sc,
        "pt_sec_va": pt_sec_va, "pt_xref": pt_xref,
        "bk_sec_va": bk_sec_va, "bk_xref": bk_xref,
        "bu_sec_va": bu_sec_va, "bu_t44_va": bu_t44_va, "bu_sub_va": bu_sub_va,
        "bu_sp_cap": bu_sp_cap, "bu_poses": bu_poses, "bu_modded": bu_modded,
        "sp_sec_va": sp_sec_va, "sp_t44_va": sp_t44_va, "sp_sub_va": sp_sub_va,
        "sp_sp_cap": sp_sp_cap, "sp_poses": sp_poses, "sp_modded": sp_modded,
        "pr_heap_cap": pr_heap_cap, "pr_tbl_va": pr_tbl_va, "pr_pal0_off": pr_pal0_off, "pr_modded": pr_modded,
        "m_uv_va": m_uv_va, "m_sz_va": m_sz_va, "m_cut_cnt": m_cut_cnt,
        "p0_uv_va": p0_uv_va, "p0_sz_va": p0_sz_va, "p0_cnt": p0_cnt,
        "p1_uv_va": p1_uv_va, "p1_sz_va": p1_sz_va, "p1_cnt": p1_cnt,
        "saveload_ui_hooked": saveload_ui_hooked, "ch_num_tgt": ch_num_tgt,
        "ch_xadv_va": ch_xadv_va, "ui_ch_cnt": ui_ch_cnt, "shui_ver": shui_ver,
        "ui_cuts_modded": ui_cuts_modded,
        "albm_va": albm_va,
    }


def format_slps_inspection_lines(info: dict, raw_data: bytes, source_path: str = "SLPS_255.99") -> list:
    """
    Returns [(line_text, style_tag), ...] with concise <=88-col lines so nothing clips off-screen,
    and color tags ('verdict_mod', 'verdict_stock', 'hdr', 'mod', 'stock', 'warn', 'plain').
    """
    out = []
    bname = os.path.basename(source_path)

    if info["is_stock"]:
        out.append(("==============================================================================", "verdict_stock"))
        out.append((f"  VERDICT: [STOCK]  {bname} is UNMODIFIED ({info['file_size']:,} B)", "verdict_stock"))
        out.append(("  All .text code pointers, chapter caps, heap bounds, and MD5 checks are retail.", "verdict_stock"))
        out.append(("==============================================================================", "verdict_stock"))
    else:
        out.append(("==============================================================================", "verdict_mod"))
        out.append((f"  VERDICT: [MODDED / NON-STOCK]  {bname} ({info['file_size']:,} B)", "verdict_mod"))
        out.append((f"  Active Modifications Detected ({len(info['mods'])}):", "verdict_mod"))
        for m in info["mods"]:
            out.append((f"    * {m}", "mod"))
        out.append(("==============================================================================", "verdict_mod"))

    out.append(("", "plain"))
    out.append(("=== 1. CORE ENGINE & CHAPTER HOOKS (CHECKED VIA .TEXT CODE) ===", "hdr"))

    out.append((
        f"  [{'MODDED' if info['md5_bypassed'] else 'STOCK ':6s}] MD5 Filelist Check (0x0019BCA0) : "
        + ("Bypassed (Custom files allowed)" if info["md5_bypassed"] else "Retail MD5 Verification Active"),
        "mod" if info["md5_bypassed"] else "stock",
    ))
    out.append((
        f"  [{'MODDED' if info['script_modded'] else 'STOCK ':6s}] Script RAM Buffer  (0x001AC294) : "
        f"{info['script_kb']} KB (0x{info['script_alloc_bytes']:X} B; stock = 96 KB)",
        "mod" if info["script_modded"] else "stock",
    ))

    sc = info["sc"]
    out.append((
        f"  [{'MODDED' if sc['is_modded'] else 'STOCK ':6s}] SC.AFS Engine Cap  (0x001A7768) : "
        f"{sc['cap_loader']} Chapters (Scene check @ 0x001C7D90 = {sc['cap_scene']}; stock = 8)",
        "mod" if sc["is_modded"] else "stock",
    ))
    out.append((
        f"  [{'MODDED' if sc['story_hook_va'] else 'STOCK ':6s}] Story State Hook   (0x001AA3F0) : "
        + (f"j 0x{sc['story_hook_va']:08X} (States 32..{23 + sc['cap_loader']} -> Ch.9..{sc['cap_loader']})"
           if sc["story_hook_va"] else "Stock 8-Chapter State Machine (states 0..31)"),
        "mod" if sc["story_hook_va"] else "stock",
    ))
    out.append((
        f"  [{'MODDED' if sc['vm_op32_hook_va'] else 'STOCK ':6s}] Custom Opcode -32  (0x001C2384) : "
        + (f"j 0x{sc['vm_op32_hook_va']:08X} (Jump-to-Chapter 1..{sc['cap_loader']}, 0=EOF)"
           if sc["vm_op32_hook_va"] else "Disabled (Stock Opcode -1 fallthrough)"),
        "mod" if sc["vm_op32_hook_va"] else "stock",
    ))
    heap_s = "0xFFFFFFFF (Uncapped)" if info["heap_size"] == 0xFFFFFFFF else f"0x{info['heap_size']:08X} (Top 0x{(info['heap_base'] + info['heap_size']) & 0xFFFFFFFF:08X})"
    out.append((
        f"  [{'MODDED' if info['heap_modded'] else 'STOCK ':6s}] crt0 SetupHeap     (0x001001D0) : "
        f"base=0x{info['heap_base']:08X}, size={heap_s}",
        "mod" if info["heap_modded"] else "stock",
    ))

    out.append(("", "plain"))
    out.append(("=== 2. ARCHIVE SECTOR & OFFSET POINTERS (LIVE .TEXT CODE -> TARGET) ===", "hdr"))

    sc_origin = f"SHCH @ 0x{sc['shch_va']:08X}" if sc["shch_va"] else ("Custom Relocated" if sc["is_relocated"] else "Stock .data")
    out.append((
        f"  [{'RELOC ' if sc['is_relocated'] else 'STOCK ':6s}] SC.AFS (code 0x001A777C/88) -> 0x{sc['table_va']:08X} "
        f"({sc['cap_loader']} slots, {sc_origin})",
        "mod" if sc["is_relocated"] else "stock",
    ))

    pt_rel = (info["pt_sec_va"] != STOCK_PT_TABLE_VA)
    pt_code_lbl = f"code 0x{info['pt_xref'][0]:08X}" if info["pt_xref"] else "stock .data    "
    out.append((
        f"  [{'RELOC ' if pt_rel else 'STOCK ':6s}] PT.AFS ({pt_code_lbl})   -> 0x{info['pt_sec_va']:08X} (44 slots)",
        "mod" if pt_rel else "stock",
    ))

    bk_rel = (info["bk_sec_va"] != STOCK_BK_TABLE_VA)
    bk_code_lbl = f"code 0x{info['bk_xref'][0]:08X}" if info["bk_xref"] else "stock .data    "
    out.append((
        f"  [{'RELOC ' if bk_rel else 'STOCK ':6s}] BK.AFS ({bk_code_lbl})   -> 0x{info['bk_sec_va']:08X} (212 slots)",
        "mod" if bk_rel else "stock",
    ))

    bu_sec_rel = (info["bu_sec_va"] != STOCK_BU_TABLE_VA)
    out.append((
        f"  [{'RELOC ' if bu_sec_rel else 'STOCK ':6s}] BU.AFS (code 0x001B1AC8/D0) -> 0x{info['bu_sec_va']:08X} ({info['bu_poses']} poses)",
        "mod" if bu_sec_rel else "stock",
    ))

    sp_sec_rel = (info["sp_sec_va"] != STOCK_SP_TABLE_VA)
    out.append((
        f"  [{'RELOC ' if sp_sec_rel else 'STOCK ':6s}] SP.AFS (code 0x001B1ABC/F4) -> 0x{info['sp_sec_va']:08X} ({info['sp_poses']} poses)",
        "mod" if sp_sec_rel else "stock",
    ))

    out.append((
        f"  [{'MODDED' if info['pr_modded'] else 'STOCK ':6s}] PR.BIN (code 0x001A7A20/28) -> 0x{info['pr_tbl_va']:08X} "
        f"| Heap=0x{info['pr_heap_cap']:X} | Pal0=0x{info['pr_pal0_off']:X}",
        "mod" if info["pr_modded"] else "stock",
    ))

    out.append(("", "plain"))
    out.append(("=== 3. SAVE/LOAD UI GRAPHICS, CUTOUTS & SPRITE TABLES (LIVE .TEXT CODE) ===", "hdr"))

    out.append((
        f"  [{'MODDED' if info['saveload_ui_hooked'] else 'STOCK ':6s}] Save/Load Chapter UI (0x001D18F4) : "
        + (f"SHUI v{info['shui_ver'] or '?'} @ 0x{info['ch_num_tgt']:08X} ({info['ui_ch_cnt']} / 64 Save-Slot Chapters)"
           if info["saveload_ui_hooked"] else "Stock 8 Save-Slot Chapter Cutouts (IDs 180..198)"),
        "mod" if info["saveload_ui_hooked"] else "stock",
    ))
    if sc["cap_loader"] > 8 and not info["saveload_ui_hooked"]:
        out.append((
            f"           ^ Info: SC.AFS scripts 1..{sc['cap_loader']} WILL load & play! Save/Load menu titles are still",
            "warn",
        ))
        out.append((
            f"             stock 8 chapters until you click '+ Add Chapter' in Shana Texture Studio.",
            "warn",
        ))

    m_rel = (info["m_uv_va"] != 0x0023D830 or info["m_cut_cnt"] != 352)
    out.append((
        f"  [{'RELOC ' if m_rel else 'STOCK ':6s}] Master UI Cuts (code 0x001B5760) : "
        f"{info['m_cut_cnt']:3d} / 512 (UV @ 0x{info['m_uv_va']:08X}, Size @ 0x{info['m_sz_va']:08X})",
        "mod" if m_rel else "stock",
    ))
    p0_rel = (info["p0_uv_va"] != 0x0023EA60 or info["p0_cnt"] != 57)
    out.append((
        f"  [{'RELOC ' if p0_rel else 'STOCK ':6s}] PR 000 UI Cuts (code 0x001CC96C) : "
        f"{info['p0_cnt']:3d} / 128 (UV @ 0x{info['p0_uv_va']:08X}, Size @ 0x{info['p0_sz_va']:08X})",
        "mod" if p0_rel else "stock",
    ))
    p1_rel = (info["p1_uv_va"] != 0x002421B0 or info["p1_cnt"] != 21)
    out.append((
        f"  [{'RELOC ' if p1_rel else 'STOCK ':6s}] PR 001 UI Cuts (code 0x001DCBDC) : "
        f"{info['p1_cnt']:3d} / 128 (UV @ 0x{info['p1_uv_va']:08X}, Size @ 0x{info['p1_sz_va']:08X})",
        "mod" if p1_rel else "stock",
    ))
    out.append((
        f"  [{'RELOC ' if info['bu_modded'] else 'STOCK ':6s}] BU Sprite 44B  (code 0x001AE500) : "
        f"{info['bu_sp_cap']:3d} / 512 IDs (@ 0x{info['bu_t44_va']:08X}, Sub @ 0x{info['bu_sub_va']:08X})",
        "mod" if info["bu_modded"] else "stock",
    ))
    out.append((
        f"  [{'RELOC ' if info['sp_modded'] else 'STOCK ':6s}] SP Sprite 44B  (code 0x001AE428) : "
        f"{info['sp_sp_cap']:3d} / 512 IDs (@ 0x{info['sp_t44_va']:08X}, Sub @ 0x{info['sp_sub_va']:08X})",
        "mod" if info["sp_modded"] else "stock",
    ))
    out.append((
        f"  [{'MODDED' if info['albm_va'] else 'STOCK ':6s}] Album Titles   (ScriptCreator)  : "
        + (f"Extended SHANALBM Pool @ 0x{info['albm_va']:08X}" if info["albm_va"] else "Fits inside stock string pool"),
        "mod" if info["albm_va"] else "stock",
    ))

    out.append(("", "plain"))
    out.append((f"=== 4. ELF PROGRAM HEADERS ({info['e_phnum']} PT_LOAD SEGMENTS) ===", "hdr"))
    for ph in info["phdrs"]:
        i, pt, po, pva, pfsz, pmsz, pflg = (
            ph["idx"], ph["type"], ph["offset"], ph["vaddr"], ph["filesz"], ph["memsz"], ph["flags"]
        )
        role = "Stock Empty PH[1] (Reserved for ISOHandler SHCH)" if (i == 1 and pfsz == 0) else "Main Executable (.text + .data + .bss)" if i == 0 else "Extension Segment"
        is_ext_active = False
        if pt == 1 and pfsz >= 8 and po + 8 <= len(raw_data):
            sig = raw_data[po : po + 8]
            if sig[:4] == SLPS_CHAP_EXT_MAGIC:
                shch_n = struct.unpack_from("<I", raw_data, po + 12)[0] if pfsz >= 16 else 0
                role = f"ACTIVE -> ISOHandler SHCH ({shch_n} SC.AFS Chapters + Custom Opcode -32)"
                is_ext_active = True
            elif sig[:4] == SLPS_SPRITE_EXT_MAGIC:
                role = "ACTIVE -> TextureHandler SHSP (Expanded BU/SP Sprite & Sector Tables)"
                is_ext_active = True
            elif sig[:4] == SLPS_UI_EXT_MAGIC:
                sv = struct.unpack_from("<H", raw_data, po + 4)[0]
                role = f"ACTIVE -> TextureHandler SHUI v{sv} (Expanded UI Cutouts & Save/Load Titles)"
                is_ext_active = True
            elif sig == SLPS_ALBM_EXT_MAGIC:
                role = "ACTIVE -> ScriptCreator SHANALBM (Expanded Album String Pool)"
                is_ext_active = True
        elif i >= 1 and pfsz > 0:
            is_ext_active = True

        out.append((
            f"  PH[{i}] flags={pflg} | File 0x{po:06X}..0x{po+pfsz:06X} (0x{pfsz:X} B) | RAM 0x{pva:08X}..0x{pva+pmsz:08X}",
            "mod" if is_ext_active else "stock",
        ))
        out.append((
            f"        Role: {role}",
            "mod" if is_ext_active else "stock",
        ))

    return out


# ==========================================
# FOLDER SCANNING & SLPS PATCH HELPERS
# ==========================================

def find_entry_ci(directory: str, target_name: str):
    """Case-insensitive file or subfolder lookup inside `directory`."""
    if not directory or not os.path.isdir(directory):
        return None
    direct = os.path.join(directory, target_name)
    if os.path.exists(direct):
        return direct
    t_low = target_name.lower()
    try:
        for entry in os.listdir(directory):
            if entry.lower() == t_low:
                return os.path.join(directory, entry)
    except OSError:
        pass
    return None


def find_slps_in_folder(folder_path: str):
    """
    Returns the full path to SLPS_255.99 inside `folder_path` if present as a file,
    or None if the folder does not contain SLPS_255.99.
    """
    cand = find_entry_ci(folder_path, "SLPS_255.99")
    if cand and os.path.isfile(cand):
        return cand
    return None


def scan_slps_folders(base_dir: str, extra_folders=None):
    """
    Scans `base_dir` (plus any user-browsed `extra_folders`) and returns a list of
    (display_label, full_folder_path) ONLY for directories that contain SLPS_255.99.
    Folders without SLPS_255.99 are skipped.
    """
    found = []
    seen_norm = set()

    if base_dir and os.path.isdir(base_dir):
        try:
            entries = sorted(
                os.listdir(base_dir),
                key=lambda s: (not s.startswith("@"), s.lower()),
            )
        except OSError:
            entries = []

        for entry in entries:
            full_path = os.path.abspath(os.path.join(base_dir, entry))
            if os.path.isdir(full_path) and find_slps_in_folder(full_path):
                norm = os.path.normcase(full_path)
                if norm not in seen_norm:
                    seen_norm.add(norm)
                    found.append((entry, full_path))

    if extra_folders:
        for ext_path in list(extra_folders):
            if not ext_path:
                continue
            full_path = os.path.abspath(ext_path)
            if os.path.isdir(full_path) and find_slps_in_folder(full_path):
                norm = os.path.normcase(full_path)
                if norm not in seen_norm:
                    seen_norm.add(norm)
                    bname = os.path.basename(full_path) or full_path
                    found.append((f"{bname}  [{full_path}]", full_path))

    return found


def resolve_dump_folder_and_slps(selected_dir: str):
    """
    Validates a user-selected game dump directory and locates SLPS_255.99.
    Automatically steps up one level if the user accidentally selected DATA/.
    """
    norm_dir = os.path.abspath(selected_dir)
    slps_path = find_slps_in_folder(norm_dir)
    if slps_path:
        return norm_dir, slps_path

    # Handle accidental selection of the DATA subfolder inside a valid game dump
    if os.path.basename(norm_dir).upper() in ("DATA", "MODULES", "IOP"):
        parent_dir = os.path.dirname(norm_dir)
        parent_slps = find_slps_in_folder(parent_dir)
        if parent_slps:
            return parent_dir, parent_slps

    if find_entry_ci(norm_dir, "SLPS_255.99;1"):
        raise FileNotFoundError(
            f"Found 'SLPS_255.99;1' with an ISO9660 ';1' suffix in:\n{norm_dir}\n\n"
            "Please extract your game files without ';1' version suffixes (or rename it to 'SLPS_255.99')."
        )

    raise FileNotFoundError(
        f"Could not find SLPS_255.99 inside:\n{norm_dir}\n\n"
        "Only folders containing SLPS_255.99 can be loaded."
    )


def find_data_afs_path(dump_folder: str, afs_filename: str) -> str:
    """Resolves DATA/<afs_filename> case-insensitively inside `dump_folder`."""
    data_dir = find_entry_ci(dump_folder, "DATA")
    if data_dir and os.path.isdir(data_dir):
        found = find_entry_ci(data_dir, afs_filename)
        if found and os.path.isfile(found):
            return found
        return os.path.join(data_dir, afs_filename)
    return os.path.join(dump_folder, "DATA", afs_filename)


def is_md5_bypass_active(slps_data: bytes) -> bool:
    """Returns True if MD5_BYPASS_BYTES is already patched at 0x0019BCA0."""
    segs = parse_elf_load_segs(slps_data)
    md5_off = elf_vaddr_to_file(0x0019BCA0, segs)
    if md5_off is None or md5_off + len(MD5_BYPASS_BYTES) > len(slps_data):
        return False
    return slps_data[md5_off : md5_off + 16] == MD5_BYPASS_BYTES[:16]


def apply_md5_bypass_patch(slps_path: str, cache_dir: str = None) -> bool:
    """
    Applies MD5_BYPASS_BYTES at 0x0019BCA0 in SLPS_255.99.
    Returns True if MD5 bypass was already active before patching, False otherwise.
    """
    with open(slps_path, "r+b") as f:
        slps_data = f.read()
        segs = parse_elf_load_segs(slps_data)
        discover_or_load_extra_sector_xrefs(slps_data, segs, cache_dir=cache_dir)
        md5_off = elf_vaddr_to_file(0x0019BCA0, segs)
        if md5_off is None or md5_off + len(MD5_BYPASS_BYTES) > len(slps_data):
            raise ValueError("Could not resolve MD5 check address (0x0019BCA0) in SLPS_255.99.")
        already_patched = (slps_data[md5_off : md5_off + len(MD5_BYPASS_BYTES)] == MD5_BYPASS_BYTES)
        f.seek(md5_off)
        f.write(MD5_BYPASS_BYTES)
    return already_patched


def resolve_rebuilder_target_from_folder(dump_folder: str):
    """
    Extracts (rebuilder_dir, name_no_ext, has_filelist) from a PS2 ISO Rebuilder
    dump folder (e.g., '<dir>/@Shana.iso' -> ('<dir>', 'Shana', True/False)).
    Raises ValueError if `dump_folder` is not formatted as an '@<Name>' folder
    or contains spaces incompatible with PS2 ISO Rebuilder.
    """
    norm_folder = os.path.abspath(dump_folder)
    folder_name = os.path.basename(norm_folder)
    rebuilder_dir = os.path.dirname(norm_folder)

    if not folder_name.startswith("@") or len(folder_name) <= 1:
        raise ValueError(
            f"The selected folder '{folder_name}' is not a PS2 ISO Rebuilder dump folder "
            "(expected a folder named '@<ISO_Name>.iso').\n\n"
            "PS2 ISO Rebuilder needs the '@<ISO_Name>.iso' folder and FILELIST created by 'Dump ISO...'.\n\n"
            "To patch SLPS_255.99 without building an ISO, click 'Update SLPS; Don't Rebuild ISO' instead."
        )

    raw_iso_name = folder_name[1:]
    if raw_iso_name.lower().endswith(".iso"):
        name_no_ext = raw_iso_name[:-4]
    else:
        name_no_ext = raw_iso_name

    if not name_no_ext or " " in name_no_ext:
        raise ValueError(
            f"The dump target name '{name_no_ext}' contains spaces (or is empty).\n\n"
            "PS2 ISO Rebuilder crashes if filenames contain spaces."
        )

    has_filelist = False
    if os.path.isdir(rebuilder_dir):
        try:
            for fn in os.listdir(rebuilder_dir):
                if "filelist" in fn.lower() and os.path.isfile(os.path.join(rebuilder_dir, fn)):
                    has_filelist = True
                    break
        except OSError:
            pass

    return rebuilder_dir, name_no_ext, has_filelist


def _escape_vbs_sendkeys(text: str) -> str:
    """Escapes special VBScript WshShell.SendKeys metacharacters."""
    specials = set("+^%~()[]{}")
    return "".join(f"{{{ch}}}" if ch in specials else ch for ch in text)


# ==========================================
# SHANA ISO STUDIO GUI (WITH SLPS INFO TAB)
# ==========================================

NO_FOLDERS_PLACEHOLDER = "No folders with SLPS_255.99 found"


class ShanaIsoHandler(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana ISO Studio")
        self.geometry("760x560")
        self.minsize(680, 500)

        try:
            import ctypes
            myappid = "shana.iso.handler"
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        except Exception:
            pass

        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "domino.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        self.rebuilder_path = None
        self.folder_map = {}
        self.extra_folders = []
        self.custom_inspect_slps_path = None

        self.setup_ui()

    def setup_ui(self):
        # --- Persistent Top Live SLPS Verdict Banner ---
        self.banner_frame = tk.Frame(self, bg="#e9ecef", bd=1, relief="groove", padx=10, pady=6)
        self.banner_frame.pack(fill=tk.X, padx=10, pady=(8, 4))

        self.lbl_banner_badge = tk.Label(
            self.banner_frame,
            text="[NO SLPS]",
            font=("Consolas", 10, "bold"),
            bg="#e9ecef",
            fg="#495057",
        )
        self.lbl_banner_badge.pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_banner_detail = tk.Label(
            self.banner_frame,
            text="Select a game folder with SLPS_255.99, click 'Browse...', or dump an ISO.",
            font=("Segoe UI", 9, "bold"),
            bg="#e9ecef",
            fg="#343a40",
            anchor="w",
        )
        self.lbl_banner_detail.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.btn_jump_info = tk.Button(
            self.banner_frame,
            text="View SLPS Info",
            command=lambda: self.notebook.select(self.tab_info),
            font=("Segoe UI", 8, "bold"),
            bg="#ffffff",
        )
        self.btn_jump_info.pack(side=tk.RIGHT, padx=(6, 0))

        # --- Main Notebook ---
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=(2, 8))

        self.tab_main = ttk.Frame(self.notebook)
        self.tab_info = ttk.Frame(self.notebook)

        self.notebook.add(self.tab_main, text="1. Folder & SLPS Patcher")
        self.notebook.add(self.tab_info, text="2. SLPS Info (Live Code Inspector)")

        self._build_main_tab()
        self._build_info_tab()

        self.refresh_folder_list()

    def _build_main_tab(self):
        tk.Label(self.tab_main, text="Dump / Patch / Rebuild Shana ISO", font=("Georgia", 14, "bold")).pack(pady=(16, 8))

        # --- Game Folder Selection Frame (only lists folders containing SLPS_255.99) ---
        frame1 = tk.Frame(self.tab_main)
        frame1.pack(pady=6)

        tk.Label(frame1, text="Game Folder:", font=("Georgia", 10)).grid(row=0, column=0, padx=5)

        self.cbo_folder = ttk.Combobox(frame1, state="readonly", width=36, font=("Georgia", 9))
        self.cbo_folder.grid(row=0, column=1, padx=5)
        self.cbo_folder.bind("<<ComboboxSelected>>", self.on_folder_selected)

        self.btn_refresh = tk.Button(frame1, text="Refresh", command=self.refresh_folder_list, font=("Georgia", 9))
        self.btn_refresh.grid(row=0, column=2, padx=3)

        self.btn_browse_folder = tk.Button(frame1, text="Browse...", command=self.browse_dump_folder, font=("Georgia", 9))
        self.btn_browse_folder.grid(row=0, column=3, padx=3)

        # --- Separate Dump ISO & Patch MD5 Buttons ---
        frame_prereq = tk.Frame(self.tab_main)
        frame_prereq.pack(pady=10)

        self.btn_dump_iso = tk.Button(
            frame_prereq,
            text="Dump ISO...",
            command=self.run_dump_iso,
            bg="#d0ebff",
            font=("Georgia", 11, "bold"),
            width=17,
        )
        self.btn_dump_iso.grid(row=0, column=0, padx=(0, 6))

        self.btn_patch_md5 = tk.Button(
            frame_prereq,
            text="Patch MD5",
            command=self.run_patch_md5,
            bg="lightblue",
            font=("Georgia", 11, "bold"),
            width=17,
        )
        self.btn_patch_md5.grid(row=0, column=1, padx=(6, 0))

        # --- Memory Allocator Frame ---
        frame2 = tk.Frame(self.tab_main)
        frame2.pack(pady=6)

        tk.Label(frame2, text="Script files base value (KB):", font=("Georgia", 10)).grid(row=0, column=0, padx=5)

        self.ent_kb = tk.Entry(frame2, width=8, font=("Georgia", 10), justify="center")
        self.ent_kb.grid(row=0, column=1, padx=5)

        self.btn_patch_mem = tk.Button(
            frame2,
            text="Patch SLPS Size",
            command=self.run_patch_allocator,
            bg="khaki",
            font=("Georgia", 10, "bold"),
            width=18,
        )
        self.btn_patch_mem.grid(row=0, column=2, padx=5)

        # --- SLPS Update & ISO Rebuild Buttons ---
        self.btn_update_slps = tk.Button(
            self.tab_main,
            text="Update SLPS; Don't Rebuild ISO",
            command=self.run_update_slps_only,
            bg="#b3d9ff",
            font=("Georgia", 11, "bold"),
            width=36,
        )
        self.btn_update_slps.pack(pady=(12, 4))

        self.btn_rebuild = tk.Button(
            self.tab_main,
            text="Rebuild ISO",
            command=self.run_rebuild,
            bg="lightgreen",
            font=("Georgia", 11, "bold"),
            width=36,
        )
        self.btn_rebuild.pack(pady=(4, 10))

        self.lbl_status = tk.Label(self.tab_main, text="Ready.", fg="gray", font=("Georgia", 9))
        self.lbl_status.pack(pady=6)

    def _build_info_tab(self):
        bar = tk.Frame(self.tab_info, padx=6, pady=6)
        bar.pack(fill=tk.X)

        tk.Button(
            bar,
            text="Reload Folder's SLPS",
            command=self.reload_folder_slps_info,
            bg="lightblue",
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 4))

        tk.Button(
            bar,
            text="Browse Other SLPS_255.99...",
            command=self.browse_custom_slps_info,
            bg="lightyellow",
            font=("Segoe UI", 9),
        ).pack(side=tk.LEFT, padx=4)

        tk.Button(
            bar,
            text="Copy Report",
            command=self.copy_slps_info_report,
            font=("Segoe UI", 9),
        ).pack(side=tk.RIGHT, padx=(4, 0))

        self.lbl_info_path = tk.Label(bar, text="No SLPS loaded", fg="gray35", anchor="w", font=("Segoe UI", 8))
        self.lbl_info_path.pack(side=tk.LEFT, padx=8, fill=tk.X, expand=True)

        txt_wrap = tk.Frame(self.tab_info)
        txt_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))

        self.txt_info = tk.Text(
            txt_wrap,
            wrap=tk.NONE,
            font=("Consolas", 9),
            bg="#1b1d24",
            fg="#e6e9ef",
            padx=10,
            pady=8,
        )
        ysb = tk.Scrollbar(txt_wrap, orient=tk.VERTICAL, command=self.txt_info.yview)
        xsb = tk.Scrollbar(txt_wrap, orient=tk.HORIZONTAL, command=self.txt_info.xview)
        self.txt_info.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)

        ysb.pack(side=tk.RIGHT, fill=tk.Y)
        xsb.pack(side=tk.BOTTOM, fill=tk.X)
        self.txt_info.pack(fill=tk.BOTH, expand=True)

        # Color tags so [MODDED] vs [STOCK] jumps off the screen immediately
        self.txt_info.tag_config("verdict_mod",   foreground="#6dff8e", font=("Consolas", 9, "bold"))
        self.txt_info.tag_config("verdict_stock", foreground="#b0bec5", font=("Consolas", 9, "bold"))
        self.txt_info.tag_config("hdr",           foreground="#66d9ef", font=("Consolas", 9, "bold"))
        self.txt_info.tag_config("mod",           foreground="#ffd866", font=("Consolas", 9, "bold"))
        self.txt_info.tag_config("stock",         foreground="#9aa5b1")
        self.txt_info.tag_config("warn",          foreground="#ffb86c")
        self.txt_info.tag_config("plain",         foreground="#e6e9ef")

    def _set_action_buttons_state(self, state):
        self.btn_dump_iso.config(state=state)
        self.btn_patch_md5.config(state=state)
        self.btn_patch_mem.config(state=state)
        self.btn_update_slps.config(state=state)
        self.btn_rebuild.config(state=state)
        self.btn_refresh.config(state=state)
        self.btn_browse_folder.config(state=state)
        self.cbo_folder.config(state="disabled" if state == tk.DISABLED else "readonly")

    def _set_banner_appearance(self, bg_col: str, badge_txt: str, badge_fg: str, detail_txt: str, detail_fg: str = "#1f2933"):
        self.banner_frame.config(bg=bg_col)
        self.lbl_banner_badge.config(text=badge_txt, bg=bg_col, fg=badge_fg)
        self.lbl_banner_detail.config(text=detail_txt, bg=bg_col, fg=detail_fg)

    def get_selected_folder_path(self):
        """Returns the full path of the currently selected SLPS game folder, or None."""
        lbl = self.cbo_folder.get()
        if not lbl or lbl == NO_FOLDERS_PLACEHOLDER:
            return None
        folder_path = self.folder_map.get(lbl)
        if folder_path and os.path.isdir(folder_path) and find_slps_in_folder(folder_path):
            return folder_path
        return None

    def refresh_folder_list(self, select_path: str = None):
        """
        Scans `self.base_dir` (and any browsed external folders) for folders that
        contain SLPS_255.99, skipping all unrelated folders.
        """
        prev_selected = select_path or self.get_selected_folder_path()

        # Prune any browsed external folders that no longer exist or lost SLPS_255.99
        self.extra_folders = [
            p for p in self.extra_folders
            if p and os.path.isdir(p) and find_slps_in_folder(p)
        ]

        discovered = scan_slps_folders(self.base_dir, extra_folders=self.extra_folders)
        self.folder_map = {label: full_path for label, full_path in discovered}
        labels = [label for label, _ in discovered]
        self.cbo_folder["values"] = labels

        if labels:
            target_idx = 0
            if prev_selected:
                prev_norm = os.path.normcase(os.path.abspath(prev_selected))
                for idx, (_, fpath) in enumerate(discovered):
                    if os.path.normcase(fpath) == prev_norm:
                        target_idx = idx
                        break
            self.cbo_folder.current(target_idx)
            self.on_folder_selected()
        else:
            self.cbo_folder.set(NO_FOLDERS_PLACEHOLDER)
            self.ent_kb.delete(0, tk.END)
            self.ent_kb.insert(0, "96")
            self.refresh_slps_info_view()

    def browse_dump_folder(self):
        """Allows selecting a game dump folder located outside `self.base_dir` (must contain SLPS_255.99)."""
        selected_dir = filedialog.askdirectory(
            title="Select Extracted Game Folder (containing SLPS_255.99)",
            initialdir=self.get_selected_folder_path() or self.base_dir,
        )
        if not selected_dir:
            return
        try:
            dump_folder, _ = resolve_dump_folder_and_slps(selected_dir)
            base_norm = os.path.normcase(os.path.abspath(self.base_dir))
            parent_norm = os.path.normcase(os.path.dirname(dump_folder))
            if parent_norm != base_norm:
                existing_norms = {os.path.normcase(os.path.abspath(p)) for p in self.extra_folders}
                if os.path.normcase(dump_folder) not in existing_norms:
                    self.extra_folders.append(dump_folder)
            self.refresh_folder_list(select_path=dump_folder)
            self.lbl_status.config(text=f"Selected folder: {os.path.basename(dump_folder)}", fg="green")
        except Exception as e:
            messagebox.showerror("Invalid Game Folder", str(e))

    def on_folder_selected(self, event=None):
        """Reads SLPS_255.99 inside the selected folder to auto-fill KB size and refresh SLPS Info."""
        self.custom_inspect_slps_path = None
        self.ent_kb.delete(0, tk.END)
        self.ent_kb.insert(0, "96")

        selected_folder = self.get_selected_folder_path()
        if selected_folder:
            slps_path = find_slps_in_folder(selected_folder)
            if slps_path:
                try:
                    with open(slps_path, "rb") as f:
                        slps_data = f.read()
                    segs = parse_elf_load_segs(slps_data)
                    byte_size = read_mips_lui_ori(slps_data, segs, 0x001AC294, 0x001AC29C)
                    self.ent_kb.delete(0, tk.END)
                    self.ent_kb.insert(0, str(byte_size // 1024))
                except Exception:
                    pass

        self.refresh_slps_info_view()

    def reload_folder_slps_info(self):
        self.custom_inspect_slps_path = None
        self.refresh_slps_info_view()

    def browse_custom_slps_info(self):
        p = filedialog.askopenfilename(
            title="Select SLPS_255.99 to Inspect",
            initialdir=self.get_selected_folder_path() or self.base_dir,
            filetypes=[("PS2 Executable", "SLPS_*.*"), ("All Files", "*.*")],
        )
        if not p:
            return
        self.custom_inspect_slps_path = p
        self.refresh_slps_info_view()
        self.notebook.select(self.tab_info)

    def copy_slps_info_report(self):
        content = self.txt_info.get("1.0", "end-1c")
        if not content.strip():
            return
        self.clipboard_clear()
        self.clipboard_append(content)
        messagebox.showinfo("Copied", "SLPS Info report copied to clipboard.")

    def _resolve_active_inspect_slps_path(self):
        if self.custom_inspect_slps_path and os.path.exists(self.custom_inspect_slps_path):
            return self.custom_inspect_slps_path, True
        selected_folder = self.get_selected_folder_path()
        if selected_folder:
            slps_path = find_slps_in_folder(selected_folder)
            if slps_path:
                return slps_path, False
        return None, False

    def refresh_slps_info_view(self):
        slps_path, is_custom = self._resolve_active_inspect_slps_path()
        self.txt_info.config(state=tk.NORMAL)
        self.txt_info.delete("1.0", tk.END)

        if not slps_path:
            self._set_banner_appearance(
                "#e9ecef",
                "[NO SLPS]",
                "#495057",
                "No folder with SLPS_255.99 selected (place a dump folder here, click 'Browse...', or run 'Dump ISO...').",
                "#495057",
            )
            self.lbl_info_path.config(text="No SLPS_255.99 loaded")
            self.txt_info.insert(
                tk.END,
                "No SLPS_255.99 loaded yet.\n\n"
                "• Select a game folder containing SLPS_255.99 on Tab 1 (or click 'Browse...'),\n"
                "• Click 'Dump ISO...' on Tab 1 to extract a PS2 ISO with PS2 ISO Rebuilder, or\n"
                "• Click 'Browse Other SLPS_255.99...' above to inspect any standalone SLPS_255.99 file.",
                "stock",
            )
            self.txt_info.config(state=tk.DISABLED)
            return

        try:
            with open(slps_path, "rb") as f:
                raw = f.read()
            mtime_s = datetime.fromtimestamp(os.path.getmtime(slps_path)).strftime("%Y-%m-%d %H:%M:%S")
            src_prefix = "[Custom File] " if is_custom else ""
            self.lbl_info_path.config(text=f"{src_prefix}{slps_path}  (Updated {mtime_s})")

            info = inspect_slps_executable(raw, cache_dir=self.base_dir)
            for line_txt, tag in format_slps_inspection_lines(info, raw, slps_path):
                self.txt_info.insert(tk.END, line_txt + "\n", tag)

            if info["is_stock"]:
                self._set_banner_appearance(
                    "#e9ecef",
                    "[STOCK SLPS]",
                    "#374151",
                    f"{os.path.basename(slps_path)} is UNMODIFIED retail (8 SC.AFS chapters, 96 KB alloc, MD5 active).",
                    "#374151",
                )
            else:
                short_mods = " • ".join(info["mods"][:3])
                if len(info["mods"]) > 3:
                    short_mods += f" (+{len(info['mods']) - 3} more)"
                self._set_banner_appearance(
                    "#d8f3dc",
                    f"[MODDED: {len(info['mods'])} PATCH{'ES' if len(info['mods']) != 1 else ''}]",
                    "#0b5d1e",
                    short_mods,
                    "#0f3d19",
                )
        except Exception as e:
            self._set_banner_appearance("#fde2e4", "[SLPS ERROR]", "#9b1c1c", str(e), "#7f1d1d")
            self.txt_info.insert(tk.END, f"Failed to inspect {slps_path}:\n{e}\n", "warn")

        self.txt_info.config(state=tk.DISABLED)

    def verify_rebuilder_exists(self):
        possible_names = ["ps2_iso_rebuilder.exe", "ps2 iso rebuilder.exe", "PS2_ISO_Rebuilder.exe"]
        for name in possible_names:
            path = os.path.join(self.base_dir, name)
            if os.path.exists(path):
                self.rebuilder_path = path
                return True

        messagebox.showerror(
            "Missing Tool",
            "Cannot find ps2_iso_rebuilder.exe in the bin folder.\n\n"
            "Please download it from the drive link and place it in the same folder as this script.",
        )
        return False

    def run_rebuilder_subprocess(self, action_char, name_no_ext, working_dir):
        if " " in name_no_ext:
            raise Exception(
                f"The ISO filename '{name_no_ext}' contains spaces.\n\n"
                "The Rebuilder tool will crash if it detects spaces. Please rename your ISO (e.g., 'Shana.iso') and try again."
            )

        ready_evt = threading.Event()

        def _prompt_ready():
            messagebox.showinfo(
                "Automation Ready",
                "The console window will now open.\n\n"
                "Please DO NOT click your mouse or type anything while the script automatically types the commands.\n\n"
                "The window will automatically close itself when the process is finished.",
            )
            ready_evt.set()

        self.after(0, _prompt_ready)
        ready_evt.wait()

        escaped_name = _escape_vbs_sendkeys(name_no_ext)
        vbs_path = os.path.join(working_dir, "auto_keys.vbs")
        with open(vbs_path, "w", encoding="utf-8") as f:
            f.write(f"""
Set WshShell = WScript.CreateObject("WScript.Shell")
WScript.Sleep 1000
WshShell.SendKeys "{action_char}"
WScript.Sleep 500
WshShell.SendKeys "{escaped_name}{{ENTER}}"
WScript.Sleep 1000
WshShell.SendKeys "{{ENTER}}"
""")

        try:
            proc = subprocess.Popen([self.rebuilder_path], cwd=working_dir, creationflags=subprocess.CREATE_NEW_CONSOLE)
            subprocess.run(["cscript", "//nologo", vbs_path], cwd=working_dir, creationflags=subprocess.CREATE_NO_WINDOW)
            proc.wait()
        finally:
            if os.path.exists(vbs_path):
                os.remove(vbs_path)

    # ==========================================
    # PHASE 1A: DUMP ISO (PS2 ISO Rebuilder)
    # ==========================================
    def run_dump_iso(self):
        if not self.verify_rebuilder_exists():
            return

        iso_path = filedialog.askopenfilename(
            title="Select Shana ISO to Dump",
            initialdir=self.base_dir,
            filetypes=[("PS2 ISO Files", "*.iso *.ISO"), ("All Files", "*.*")],
        )
        if not iso_path:
            return

        iso_path = os.path.abspath(iso_path)
        iso_dir = os.path.dirname(iso_path)
        base_name = os.path.basename(iso_path)
        name_no_ext = os.path.splitext(base_name)[0]

        if " " in name_no_ext:
            messagebox.showerror(
                "Invalid ISO Filename",
                f"The ISO filename '{base_name}' contains spaces.\n\n"
                "PS2 ISO Rebuilder will crash if it detects spaces. Please rename your ISO (e.g., 'Shana.iso') and try again.",
            )
            return

        existing_folder = find_entry_ci(iso_dir, f"@{base_name}")
        if existing_folder and os.path.isdir(existing_folder):
            overwrite = messagebox.askyesno(
                "Overwrite Warning",
                f"The extracted folder '{os.path.basename(existing_folder)}' already exists.\n\n"
                "Redumping the ISO will completely OVERWRITE any modified files inside this folder (like your custom scripts, textures, or videos).\n\n"
                "Are you absolutely sure you want to extract and overwrite?",
            )
            if not overwrite:
                return

        self._set_action_buttons_state(tk.DISABLED)
        self.lbl_status.config(text="Extracting ISO contents... (Please wait)", fg="blue")

        def thread_task():
            try:
                self.run_rebuilder_subprocess("e", name_no_ext, iso_dir)

                valid_folder = find_entry_ci(iso_dir, f"@{base_name}")
                if not valid_folder or not os.path.isdir(valid_folder):
                    expected_hint = os.path.join(iso_dir, f"@{base_name}")
                    raise Exception(f"Expected extracted directory '{expected_hint}' was not created. Did the rebuilder fail?")

                slps_path = find_slps_in_folder(valid_folder)
                if not slps_path:
                    raise Exception(f"Could not find SLPS_255.99 in {valid_folder}")

                def _on_ok():
                    if os.path.normcase(iso_dir) != os.path.normcase(os.path.abspath(self.base_dir)):
                        existing_norms = {os.path.normcase(os.path.abspath(p)) for p in self.extra_folders}
                        if os.path.normcase(valid_folder) not in existing_norms:
                            self.extra_folders.append(valid_folder)
                    self.refresh_folder_list(select_path=valid_folder)
                    self.lbl_status.config(text="ISO Dump Complete! Click 'Patch MD5' next.", fg="green")
                    messagebox.showinfo(
                        "Dump Complete",
                        f"ISO extracted and FILELIST generated successfully:\n{valid_folder}\n\n"
                        "Click 'Patch MD5' next to bypass the filelist MD5 check in SLPS_255.99.",
                    )

                self.after(0, _on_ok)
            except Exception as e:
                err_s = str(e)
                self.after(0, lambda: (
                    self.lbl_status.config(text="An error occurred.", fg="red"),
                    messagebox.showerror("Dump Error", err_s),
                ))
            finally:
                self.after(0, lambda: self._set_action_buttons_state(tk.NORMAL))

        threading.Thread(target=thread_task, daemon=True).start()

    # ==========================================
    # PHASE 1B: PATCH MD5 (Folder-Direct, No ISO Needed)
    # ==========================================
    def run_patch_md5(self):
        extracted_folder = self.get_selected_folder_path()
        if not extracted_folder:
            messagebox.showerror(
                "No Game Folder Selected",
                "No valid game folder with SLPS_255.99 is currently selected.\n\n"
                "Place an extracted game folder in this directory and click 'Refresh', "
                "click 'Browse...' to pick a folder, or run 'Dump ISO...' first.",
            )
            return

        slps_path = find_slps_in_folder(extracted_folder)
        if not slps_path:
            messagebox.showerror("Error", "Could not find SLPS_255.99 inside the selected folder.")
            return

        try:
            self.lbl_status.config(text="Applying MD5 Bypass Patch to SLPS...", fg="blue")
            already_patched = apply_md5_bypass_patch(slps_path, cache_dir=self.base_dir)
            self.custom_inspect_slps_path = None
            self.lbl_status.config(text="MD5 Bypass Patch Complete!", fg="green")
            self.refresh_slps_info_view()

            note = (
                "MD5 filelist bypass was already active on SLPS_255.99 and has been re-verified."
                if already_patched
                else "MD5 filelist check bypassed successfully in SLPS_255.99!"
            )
            messagebox.showinfo("Success", f"{note}\n\nTarget:\n{slps_path}")
        except Exception as e:
            self.lbl_status.config(text="An error occurred.", fg="red")
            messagebox.showerror("MD5 Patch Error", str(e))

    # ==========================================
    # PHASE 2: SCRIPT SIZE ALLOCATOR PATCH
    # ==========================================
    def run_patch_allocator(self):
        extracted_folder = self.get_selected_folder_path()
        if not extracted_folder:
            messagebox.showerror(
                "No Game Folder Selected",
                "No valid game folder with SLPS_255.99 is currently selected.\n"
                "Select a game folder from the dropdown (or click 'Browse...') first.",
            )
            return

        slps_path = find_slps_in_folder(extracted_folder)
        if not slps_path:
            messagebox.showerror("Error", "Could not find SLPS_255.99 inside the selected folder.")
            return

        try:
            kb_val = int(self.ent_kb.get().strip())
            if kb_val <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Input Error", "Please enter a valid integer greater than 0 for the KB size.")
            return

        try:
            byte_size = kb_val * 1024
            upper_bytes = struct.pack("<H", (byte_size >> 16) & 0xFFFF)
            lower_bytes = struct.pack("<H", byte_size & 0xFFFF)

            with open(slps_path, "r+b") as f:
                slps_data = f.read()
                segs = parse_elf_load_segs(slps_data)
                hi_off = elf_vaddr_to_file(0x001AC294, segs)
                lo_off = elf_vaddr_to_file(0x001AC29C, segs)
                if hi_off is None or lo_off is None:
                    raise ValueError("Could not resolve script allocator instructions in SLPS_255.99.")
                f.seek(hi_off)
                f.write(upper_bytes)
                f.seek(lo_off)
                f.write(lower_bytes)

            self.custom_inspect_slps_path = None
            self.lbl_status.config(text=f"Allocator patched to {kb_val} KB!", fg="green")
            self.refresh_slps_info_view()
            messagebox.showinfo("Success", f"Script memory allocator successfully expanded to {kb_val} KB.")
        except Exception as e:
            self.lbl_status.config(text="An error occurred.", fg="red")
            messagebox.showerror("Patch Error", str(e))

    # ==========================================
    # PHASE 3: CODE-POINTER-FIRST AFS SECTOR SYNC & REBUILD
    # ==========================================
    SLPS_SECTOR_TABLES = [
        ("SC.AFS", STOCK_SC_TABLE_VA, 8,   (0x001A777C, 0x001A7788), 2),
        ("PT.AFS", STOCK_PT_TABLE_VA, 44,  None,                     0),
        ("BK.AFS", STOCK_BK_TABLE_VA, 212, None,                     0),
        ("BU.AFS", STOCK_BU_TABLE_VA, 88,  (0x001B1AC8, 0x001B1AD0), 0),
        ("SP.AFS", STOCK_SP_TABLE_VA, 81,  (0x001B1ABC, 0x001B1AF4), 0),
    ]

    def run_update_slps_only(self):
        self._run_slps_and_optional_rebuild(rebuild_iso=False)

    def run_rebuild(self):
        self._run_slps_and_optional_rebuild(rebuild_iso=True)

    def _run_slps_and_optional_rebuild(self, rebuild_iso=True):
        extracted_folder = self.get_selected_folder_path()
        if not extracted_folder:
            messagebox.showerror(
                "No Game Folder Selected",
                "No valid game folder with SLPS_255.99 is currently selected.\n"
                "Select a game folder from the dropdown (or click 'Browse...') first.",
            )
            return

        rebuilder_dir = None
        name_no_ext = None
        if rebuild_iso:
            try:
                rebuilder_dir, name_no_ext, has_filelist = resolve_rebuilder_target_from_folder(extracted_folder)
            except ValueError as e:
                messagebox.showerror("Cannot Rebuild Folder", str(e))
                return

            if not self.verify_rebuilder_exists():
                return

            if not has_filelist:
                proceed = messagebox.askyesno(
                    "FILELIST Not Found",
                    f"Could not detect a PS2 ISO Rebuilder FILELIST file in:\n{rebuilder_dir}\n\n"
                    "PS2 ISO Rebuilder normally needs the FILELIST file generated during 'Dump ISO...'.\n\n"
                    "Do you want to attempt rebuilding anyway?",
                )
                if not proceed:
                    return

        slps_path = find_slps_in_folder(extracted_folder)
        if not slps_path:
            messagebox.showerror("Error", "Could not find SLPS_255.99 inside the selected folder.")
            return

        afs_targets = []
        missing_files = []
        for filename, slps_offset, expected_count, ptr_xref, ptr_delta in self.SLPS_SECTOR_TABLES:
            afs_path = find_data_afs_path(extracted_folder, filename)
            if not os.path.isfile(afs_path):
                missing_files.append(filename)
            else:
                afs_targets.append((filename, afs_path, slps_offset, expected_count, ptr_xref, ptr_delta))

        if missing_files:
            messagebox.showerror(
                "Error",
                "Could not find the following archive(s) in DATA:\n" + ", ".join(missing_files),
            )
            return

        # Check live .text code pointer for SC.AFS & MD5 status FIRST before starting worker thread
        expand_sc_chapters = False
        auto_patch_md5 = False
        sc_path = find_data_afs_path(extracted_folder, "SC.AFS")
        try:
            with open(slps_path, "rb") as sf:
                cur_slps = sf.read()
            cur_segs = parse_elf_load_segs(cur_slps)
            sc_code_state = resolve_live_sc_code_state(cur_slps, cur_segs)

            if not is_md5_bypass_active(cur_slps):
                auto_patch_md5 = messagebox.askyesno(
                    "MD5 Check Still Active",
                    "The retail MD5 filelist check (0x0019BCA0) in SLPS_255.99 has not been patched yet.\n"
                    "Modified game files will fail to boot unless MD5 verification is bypassed.\n\n"
                    "Would you like to apply the MD5 bypass patch right now as well?",
                )

            with open(sc_path, "rb") as f:
                if f.read(4) == b"AFS\x00":
                    sc_count, = struct.unpack("<I", f.read(4))
                    if sc_count > 8:
                        if sc_code_state["is_relocated"]:
                            # Code pointer ALREADY points to relocated chapter table -> update it automatically!
                            expand_sc_chapters = True
                        else:
                            expand_sc_chapters = messagebox.askyesno(
                                "Expand Script Chapter Allocation?",
                                f"SC.AFS contains {sc_count} files (stock code @ 0x001A777C currently points to 8-chapter 0x00238AE0).\n\n"
                                f"Would you like to expand SLPS_255.99 via PH[1] (4 KB) to support all {sc_count} "
                                f"chapters and enable the custom Jump-to-Chapter opcode (-32)?\n\n"
                                f"• Yes: Expand SLPS for all {sc_count} chapters.\n"
                                f"• No: Keep stock 8-chapter mode and skip the extra {sc_count - 8} file(s).",
                            )
        except Exception as e:
            messagebox.showerror("Error", f"Failed to inspect SLPS_255.99 / SC.AFS:\n{str(e)}")
            return

        self._set_action_buttons_state(tk.DISABLED)
        self.lbl_status.config(text="Checking .text pointers & patching SLPS sector tables...", fg="blue")

        def thread_task():
            try:
                if auto_patch_md5:
                    self.after(0, lambda: self.lbl_status.config(text="Applying MD5 Bypass Patch to SLPS..."))
                    apply_md5_bypass_patch(slps_path, cache_dir=self.base_dir)

                ext_chap_info = None
                reloc_updates = []
                for filename, afs_path, slps_offset, expected_count, ptr_xref, ptr_delta in afs_targets:
                    self.after(0, lambda fn=filename: self.lbl_status.config(text=f"Updating SLPS sector table for {fn}..."))
                    res = self.patch_slps_file_table(
                        afs_path, slps_path, slps_offset, expected_count,
                        filename, ptr_xref, ptr_delta=ptr_delta, expand_sc_chapters=expand_sc_chapters,
                    )
                    if filename == "SC.AFS" and res is not None:
                        ext_chap_info = res
                    elif isinstance(res, tuple) and res[0] == "relocated_ptr":
                        reloc_updates.append(f"• {filename} updated at relocated code target 0x{res[2]:08X} ({res[1]} entries)")

                extra_msg = ""
                if auto_patch_md5:
                    extra_msg += "\n\n• MD5 filelist check (0x0019BCA0) bypassed."
                if ext_chap_info is not None:
                    mode, ch_cnt, tgt_va = ext_chap_info
                    if mode == "shch":
                        extra_msg += (
                            f"\n\nExtended Chapter Engine active ({ch_cnt} chapters via SHCH @ 0x{tgt_va:08X}):\n"
                            f"• SC.AFS code pointer (0x001A777C/88) -> 0x{tgt_va + 0x280:08X}\n"
                            f"• Custom Opcode -32 (Jump to Chapter: 1..{ch_cnt}, 0=End) enabled."
                        )
                    elif mode == "custom_ptr":
                        extra_msg += (
                            f"\n\nUpdated relocated SC.AFS table directly via code pointer (0x001A777C/88 -> 0x{tgt_va:08X}, {ch_cnt} chapters)."
                        )
                    elif mode == "skipped":
                        extra_msg += (
                            f"\n\nStock 8-chapter mode kept: patched the first 8 SC.AFS entries and "
                            f"skipped the extra {ch_cnt - 8} file(s)."
                        )
                if reloc_updates:
                    extra_msg += "\n\nRelocated Code Pointers Followed:\n" + "\n".join(reloc_updates)

                if rebuild_iso:
                    self.after(0, lambda: self.lbl_status.config(text="Compiling New ISO... (Please wait)"))
                    self.run_rebuilder_subprocess("r", name_no_ext, rebuilder_dir)

                    def _done_rebuild():
                        self.lbl_status.config(text="ISO Rebuild Complete!", fg="green")
                        self.custom_inspect_slps_path = None
                        self.refresh_slps_info_view()
                        messagebox.showinfo(
                            "Success",
                            f"SLPS sector tables (SC, PT, BK, BU, SP) patched and ISO rebuilt successfully.{extra_msg}\n\n"
                            f"Your rebuilt ISO is located in: {rebuilder_dir}",
                        )
                    self.after(0, _done_rebuild)
                else:
                    def _done_slps():
                        self.lbl_status.config(text="SLPS Update Complete! (ISO rebuild skipped)", fg="green")
                        self.custom_inspect_slps_path = None
                        self.refresh_slps_info_view()
                        messagebox.showinfo(
                            "SLPS Updated",
                            f"SLPS_255.99 sector tables (SC, PT, BK, BU, SP) updated without rebuilding an ISO.{extra_msg}\n\n"
                            f"Target: {slps_path}\n"
                            f"Check the '2. SLPS Info' tab to review all live code pointers!",
                        )
                    self.after(0, _done_slps)

            except Exception as e:
                err_s = str(e)
                err_title = "Rebuild Error" if rebuild_iso else "SLPS Update Error"
                self.after(0, lambda: (
                    self.lbl_status.config(text="An error occurred.", fg="red"),
                    messagebox.showerror(err_title, err_s),
                ))
            finally:
                self.after(0, lambda: self._set_action_buttons_state(tk.NORMAL))

        threading.Thread(target=thread_task, daemon=True).start()

    def patch_slps_file_table(
        self, afs_path, slps_path, stock_vaddr, expected_count,
        label="AFS", ptr_xref=None, ptr_delta=0, expand_sc_chapters=False,
    ):
        with open(afs_path, "rb") as f:
            magic = f.read(4)
            if magic != b"AFS\x00":
                raise Exception(f"Invalid {label} header. File may be corrupted.")

            file_count, = struct.unpack("<I", f.read(4))
            entries = [struct.unpack("<II", f.read(8)) for _ in range(file_count)]

        if label == "SC.AFS":
            if file_count < 8:
                raise Exception(f"SC.AFS reports only {file_count} files (minimum 8 required).")
            if file_count > 8 and expand_sc_chapters:
                if file_count > SLPS_MAX_CHAPTERS:
                    raise Exception(f"SC.AFS has {file_count} files, exceeding extended chapter cap ({SLPS_MAX_CHAPTERS}).")
                entries_to_patch = entries
            else:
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
            new_array.extend(struct.pack("<HH", relative_offset, sectors))

        if label == "SC.AFS":
            if file_count > 8 and expand_sc_chapters:
                mode_tag, tgt_va = apply_extended_chapters_patch(slps_path, file_count, bytes(new_array))
                return (mode_tag, file_count, tgt_va)
            else:
                with open(slps_path, "rb") as f:
                    slps_data = bytearray(f.read())
                segs = parse_elf_load_segs(slps_data)
                sc_state = resolve_live_sc_code_state(slps_data, segs)

                # Check live code pointer FIRST: if relocated to a custom non-SHCH table, update where it points now!
                if sc_state["is_relocated"] and sc_state["shch_va"] is None:
                    live_off = elf_vaddr_to_file(sc_state["table_va"], segs)
                    if live_off is None or live_off + len(new_array) > len(slps_data):
                        raise Exception(f"Could not resolve relocated SC.AFS table @ 0x{sc_state['table_va']:08X}.")
                    slps_data[live_off : live_off + len(new_array)] = new_array
                    stock_off = elf_vaddr_to_file(stock_vaddr, segs)
                    if stock_off is not None:
                        slps_data[stock_off : stock_off + 32] = new_array[:32]
                    with open(slps_path, "wb") as f:
                        f.write(slps_data)
                    return ("custom_ptr", len(entries_to_patch), sc_state["table_va"])

                injection_offset = elf_vaddr_to_file(stock_vaddr, segs)
                if injection_offset is None:
                    raise Exception(f"Could not resolve {label} table RAM 0x{stock_vaddr:08X} in SLPS_255.99.")
                with open(slps_path, "r+b") as f:
                    f.seek(injection_offset)
                    f.write(new_array)
                restore_stock_chapters_hooks_if_needed(slps_path)
                if file_count > 8:
                    return ("skipped", file_count, None)
                return None

        # --- Non-SC archives (PT, BK, BU, SP): Check .text code pointer FIRST before assuming stock .data! ---
        with open(slps_path, "rb") as f:
            slps_data = bytearray(f.read())
        segs = parse_elf_load_segs(slps_data)

        active_xref = ptr_xref
        active_delta = ptr_delta
        if active_xref is None:
            extra_map = discover_or_load_extra_sector_xrefs(slps_data, segs, cache_dir=self.base_dir)
            if label in extra_map:
                active_xref = (extra_map[label][0], extra_map[label][1])
                active_delta = extra_map[label][2]

        if active_xref is not None:
            table_va = (read_mips_lui_addiu(slps_data, segs, *active_xref) - active_delta) & 0xFFFFFFFF
        else:
            table_va = stock_vaddr

        is_relocated = (table_va != stock_vaddr)
        injection_offset = elf_vaddr_to_file(table_va, segs)
        end_offset = elf_vaddr_to_file(table_va + max(0, len(new_array) - 1), segs)
        if injection_offset is None or end_offset is None:
            raise Exception(f"Could not resolve {label} table RAM 0x{table_va:08X} in SLPS_255.99.")

        if is_relocated:
            if file_count > SLPS_MAX_POSES:
                raise Exception(f"{label} has {file_count} files, exceeding relocated table cap ({SLPS_MAX_POSES}).")
            slps_data[injection_offset : injection_offset + len(new_array)] = new_array
            # Mirror first stock_count entries into stock .data so direct readers stay synced
            stock_off = elf_vaddr_to_file(stock_vaddr, segs)
            if stock_off is not None:
                mirror_len = min(len(new_array), expected_count * 4)
                slps_data[stock_off : stock_off + mirror_len] = new_array[:mirror_len]
            # If the relocated target lives inside an SHSP segment, keep its pose count header synced
            c_seg = find_containing_seg(table_va, segs)
            if c_seg and c_seg[2] >= 0x40 and slps_data[c_seg[1] : c_seg[1] + 4] == SLPS_SPRITE_EXT_MAGIC:
                if label == "BU.AFS":
                    struct.pack_into("<H", slps_data, c_seg[1] + 4, file_count)
                elif label == "SP.AFS":
                    struct.pack_into("<H", slps_data, c_seg[1] + 6, file_count)
            with open(slps_path, "wb") as f:
                f.write(slps_data)
            return ("relocated_ptr", file_count, table_va)

        if file_count != expected_count:
            raise Exception(
                f"{label} reports {file_count} files, but code currently points to stock table 0x{table_va:08X} "
                f"(expects {expected_count}).\n"
                f"Use 'Append New ID to SLPS' in Shana Texture Studio first to relocate & expand the {label} table."
            )

        slps_data[injection_offset : injection_offset + len(new_array)] = new_array
        with open(slps_path, "wb") as f:
            f.write(slps_data)
        return None


if __name__ == "__main__":
    app = ShanaIsoHandler()
    app.mainloop()