import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from PIL import Image, ImageTk
import struct
import shutil
import re
import os
import json
from datetime import datetime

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

# ==========================================
# THREADED UI & MULTI-CORE LZSS CHUNK ENGINE
# (Calls decompress_vridge_lzss / compress_vridge_lzss untouched)
# ==========================================

import sys
import time
import queue
import atexit
import threading
import multiprocessing
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

_LZSS_PROCESS_POOL = None
_LZSS_POOL_LOCK = threading.Lock()
_LZSS_USE_THREADS_FALLBACK = False


class _TitledError(Exception):
    """Carries a specific messagebox title back from a background worker thread."""
    def __init__(self, title: str, message: str):
        super().__init__(message)
        self.title = title
        self.message = message


def _lzss_decompress_worker(args):
    comp_slice, expected_size = args
    return decompress_vridge_lzss(comp_slice, expected_size)


def _get_lzss_executor(max_workers: int):
    global _LZSS_PROCESS_POOL, _LZSS_USE_THREADS_FALLBACK
    with _LZSS_POOL_LOCK:
        if not _LZSS_USE_THREADS_FALLBACK:
            if _LZSS_PROCESS_POOL is None:
                try:
                    workers = max(2, min(8, os.cpu_count() or 4))
                    _LZSS_PROCESS_POOL = ProcessPoolExecutor(max_workers=workers)
                except Exception:
                    _LZSS_USE_THREADS_FALLBACK = True
            if _LZSS_PROCESS_POOL is not None:
                return _LZSS_PROCESS_POOL, False
    return ThreadPoolExecutor(max_workers=max_workers), True


def shutdown_lzss_pool():
    global _LZSS_PROCESS_POOL
    with _LZSS_POOL_LOCK:
        if _LZSS_PROCESS_POOL is not None:
            try:
                _LZSS_PROCESS_POOL.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                _LZSS_PROCESS_POOL.shutdown(wait=False)
            except Exception:
                pass
            _LZSS_PROCESS_POOL = None


atexit.register(shutdown_lzss_pool)


def parallel_compress_vridge_chunks(raw_chunks: list) -> list:
    """Compresses independent Vridge LZSS chunks concurrently without modifying compress_vridge_lzss."""
    global _LZSS_USE_THREADS_FALLBACK
    n = len(raw_chunks)
    if n == 0:
        return []
    if n == 1:
        return [compress_vridge_lzss(raw_chunks[0])]
    workers = min(n, max(2, min(8, os.cpu_count() or 4)))
    ex, is_temp = _get_lzss_executor(workers)
    try:
        return list(ex.map(compress_vridge_lzss, raw_chunks))
    except Exception:
        _LZSS_USE_THREADS_FALLBACK = True
        shutdown_lzss_pool()
        with ThreadPoolExecutor(max_workers=workers) as tex:
            return list(tex.map(compress_vridge_lzss, raw_chunks))
    finally:
        if is_temp:
            ex.shutdown(wait=True)


def parallel_decompress_vridge_chunks(chunk_pairs: list) -> list:
    """Decompresses [(comp_slice_with_4B_hdr, uncomp_size), ...] concurrently without modifying decompress_vridge_lzss."""
    n = len(chunk_pairs)
    if n == 0:
        return []
    if n == 1:
        comp_b, exp_sz = chunk_pairs[0]
        return [decompress_vridge_lzss(comp_b, exp_sz)]
    if _LZSS_PROCESS_POOL is not None and not _LZSS_USE_THREADS_FALLBACK and n >= 3:
        try:
            return list(_LZSS_PROCESS_POOL.map(_lzss_decompress_worker, chunk_pairs))
        except Exception:
            pass
    workers = min(n, max(2, min(8, os.cpu_count() or 4)))
    with ThreadPoolExecutor(max_workers=workers) as tex:
        return list(tex.map(_lzss_decompress_worker, chunk_pairs))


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
    rel_offs = [struct.unpack_from("<I", data, table_base + 4 + i * 4)[0] for i in range(num_sections)]
    chunk_pairs = []
    for i, part_off_rel in enumerate(rel_offs):
        part_off_abs = table_base + part_off_rel
        end_abs = (table_base + rel_offs[i + 1]) if (i + 1 < num_sections) else len(data)
        uncomp_size = struct.unpack_from("<I", data, part_off_abs)[0]
        chunk_pairs.append((data[part_off_abs:end_abs], uncomp_size))
    full_pixels = bytearray(b"".join(parallel_decompress_vridge_chunks(chunk_pairs)))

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

def _sync_slps_setup_heap_cap(data: bytearray, segs: list):
    """Caps SetupHeap() ($a1 @ 0x001001D4/0x001001DC) below the lowest high-RAM extension PT_LOAD without loosening tighter caps."""
    high_vaddrs = [v for v, _, fsz, _ in segs if fsz > 0 and v >= 0x01000000]
    if not high_vaddrs:
        return
    min_ext_va = min(high_vaddrs)
    cur_heap_base = read_mips_lui_addiu(data, segs, 0x001001D0, 0x001001D8)
    cur_heap_size = read_mips_lui_addiu(data, segs, 0x001001D4, 0x001001DC)
    if min_ext_va > cur_heap_base:
        max_size = min_ext_va - cur_heap_base
        if cur_heap_size == 0xFFFFFFFF or cur_heap_size > max_size:
            patch_mips_lui_addiu(data, segs, 0x001001D4, 0x001001DC, max_size)


def _allocate_slps_ext_pt_load(data: bytearray, seg_vaddr: int, blob: bytes, p_flags: int = 6):
    """
    Appends a 128B-aligned extension PT_LOAD payload to SLPS_255.99 as a dedicated Program Header.
    Leaves PH[1] (0x00352B80) reserved exclusively for ShanaISOHandler's SHCH extended-chapter block
    so ISOHandler, ScriptCreator (SHANALBM @ 0x01EE0000), BattleManager, and TextureHandler commute in any order.
    """
    seg_size = len(blob)
    if seg_size == 0 or (seg_size % 0x80) != 0:
        raise ValueError(f"Extension PT_LOAD size (0x{seg_size:X}) must be a non-zero multiple of 0x80.")

    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_shoff = struct.unpack_from("<I", data, 0x20)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    e_shentsize, e_shnum = struct.unpack_from("<HH", data, 0x2E)

    reuse_slot = None
    ph_offsets = []
    for i in range(e_phnum):
        p_type, p_off, p_va, _, p_filesz, p_memsz, _, _ = struct.unpack_from("<8I", data, e_phoff + i * e_phentsize)
        if i >= 2 and p_type == 1 and p_filesz == 0 and p_memsz == 0 and reuse_slot is None:
            reuse_slot = i
        elif p_off > 0 and p_filesz > 0:
            ph_offsets.append(p_off)

    if reuse_slot is None:
        min_seg_off = min(ph_offsets) if ph_offsets else 0x80
        needed_end = e_phoff + (e_phnum + 1) * e_phentsize
        if needed_end > min_seg_off:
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
        target_slot = e_phnum
        struct.pack_into("<H", data, 0x2C, e_phnum + 1)
    else:
        target_slot = reuse_slot

    if len(data) % 0x80:
        data.extend(b"\x00" * (0x80 - (len(data) % 0x80)))
    new_seg_foff = len(data)
    data.extend(blob)

    new_phdr = struct.pack(
        "<8I",
        1,              # p_type = PT_LOAD
        new_seg_foff,   # p_offset (128B aligned)
        seg_vaddr,      # p_vaddr
        seg_vaddr,      # p_paddr
        seg_size,       # p_filesz
        seg_size,       # p_memsz
        p_flags,        # p_flags (6 = RW, 7 = RWX)
        0x80,           # p_align = 128B PS2 EE standard
    )
    ph_write_off = e_phoff + target_slot * e_phentsize
    data[ph_write_off : ph_write_off + e_phentsize] = new_phdr

    new_segs = parse_elf_load_segs(data)
    _sync_slps_setup_heap_cap(data, new_segs)
    return new_segs


def ensure_sprite_tables_relocated(data: bytearray):
    """One-time hardware-safe ELF PT_LOAD expansion for BU/SP sprite tables (SHSP @ 0x01E80000)."""
    segs = parse_elf_load_segs(data)
    if find_sprite_ext_header(data, segs) is not None:
        return

    bu_info = get_slps_sprite_table_info(data, "BU")
    sp_info = get_slps_sprite_table_info(data, "SP")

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

    new_segs = _allocate_slps_ext_pt_load(data, SLPS_SPRITE_EXT_VADDR, blob, p_flags=6)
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
# CRI AFS ARCHIVE HELPER (BK / SP / BU / PT)
# ==========================================

def align_2048(val: int) -> int:
    return (val + 0x7FF) & ~0x7FF


def format_file_size(num_bytes: int) -> str:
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

    def read_entry(self, idx: int) -> bytes:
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

    def read_entry_prefix(self, idx: int, max_bytes: int = 0x1810) -> bytes:
        if not self.path or not (0 <= idx < len(self.entries)):
            raise IndexError(f"AFS entry index {idx} out of range.")
        ent = self.entries[idx]
        if ent["size"] == 0:
            return b""
        with open(self.path, "rb") as f:
            f.seek(ent["offset"])
            return f.read(min(ent["size"], max_bytes))

    def suggest_next_filename(self, default_ext=".obj") -> str:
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
            cand = f"file_{num:03d}{default_ext}"
            if cand.lower() not in existing_lower:
                return cand
            num += 1

    def _build_dir_meta(self, size: int) -> bytes:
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

    def replace_entry_and_save(self, target_idx: int, new_bytes: bytes, make_backup=True):
        if not (0 <= target_idx < len(self.entries)):
            raise IndexError(f"AFS entry index {target_idx} out of range.")
        target_entries = [dict(e) for e in self.entries]
        self._write_archive(target_entries, {target_idx: new_bytes}, make_backup=make_backup)

    def append_entry_and_save(self, new_name: str, new_bytes: bytes, make_backup=True) -> int:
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


PT_GRAPHIC_PRESETS = [
    {
        "key": "battle_mae",
        "label": "battle_mae graphics (512w | 0x400 | 0xC000 chunks)",
        "width": 512,
        "table_base": 0x400,
        "chunk_size": 0xC000,   # 49,152 B (512x96 per chunk; 2 chunks = 512x192)
    },
    {
        "key": "bg",
        "label": "bg graphics (768w | 0x400 | 0xA800 chunks)",
        "width": 768,
        "table_base": 0x400,
        "chunk_size": 0xA800,   # 43,008 B (768x56 per chunk; 8 chunks = 768x448)
    },
    {
        "key": "sd",
        "label": "sd graphics (256w | 0x400 | 0x10000 chunks)",
        "width": 256,
        "table_base": 0x400,
        "chunk_size": 0x10000,  # 65,536 B (256x256 per chunk; 12 chunks = 256x3072)
    },
    {
        "key": "bk_1800",
        "label": "BK-style / 0x1800 (640w | 0x1800 | 0xA000 chunks)",
        "width": 640,
        "table_base": 0x1800,
        "chunk_size": 0xA000,   # 40,960 B (640x64 per chunk)
    },
]


def detect_lzss_graphic_mode(data: bytes, total_size: int = None) -> str:
    """Detects SFD video vs LZSS_0x400 vs LZSS_0x1800 in PT.AFS / BK.AFS entries."""
    if len(data) >= 4 and data[:4] == b"\x00\x00\x01\xBA":
        return "SFD"
    full_len = total_size if total_size is not None else len(data)
    for table_base in (0x400, 0x1800):
        if len(data) >= table_base + 8:
            num_sections = struct.unpack_from("<I", data, table_base)[0]
            if 0 < num_sections < 50:
                first_offset_rel = struct.unpack_from("<I", data, table_base + 4)[0]
                abs_offset = table_base + first_offset_rel
                expected_min = 4 + (num_sections + 1) * 4
                if first_offset_rel >= expected_min and abs_offset < full_len:
                    return f"LZSS_0x{table_base:X}"
    return "UNKNOWN"


def guess_pt_preset_index(name: str = "", prefix: bytes = b"", total_size: int = None) -> int:
    """
    Infers the PT_GRAPHIC_PRESETS index (0=battle_mae, 1=bg, 2=sd, 3=bk_1800)
    from chunk-0 uncompressed size first, then filename, then table base.
    """
    mode = detect_lzss_graphic_mode(prefix, total_size=total_size) if prefix else "UNKNOWN"
    if mode.startswith("LZSS_"):
        tb = int(mode.split("_")[1], 16)
        if tb == 0x1800:
            return 3
        if len(prefix) >= tb + 8:
            first_rel = struct.unpack_from("<I", prefix, tb + 4)[0]
            c0_off = tb + first_rel
            if c0_off + 4 <= len(prefix):
                c0_sz = struct.unpack_from("<I", prefix, c0_off)[0]
                if c0_sz == 0xC000:
                    return 0  # battle_mae
                if c0_sz == 0xA800:
                    return 1  # bg
                if c0_sz == 0x10000:
                    return 2  # sd

    nm = (name or "").lower()
    if "battle_mae" in nm or "mae" in nm:
        return 0
    if nm.startswith("bg") or "_bg" in nm or "bg_" in nm:
        return 1
    if nm.startswith("sd") or "_sd" in nm or "sd_" in nm:
        return 2
    return 0


def extract_vridge_indexed_png(data: bytes, width: int, table_base: int, out_png: str) -> tuple:
    """Decodes an 8bpp Vridge LZSS graphic (BK.AFS or PT.AFS) in parallel and writes an indexed PNG."""
    if width <= 0:
        raise ValueError("Canvas width must be a positive integer.")
    if len(data) < table_base + 8:
        raise ValueError("File is too small to contain a valid LZSS table.")

    pal_data = data[0:1024]
    rgb_palette = []
    alpha_palette = []
    for i in range(256):
        swiz_i = swizzle_index(i)
        r, g, b, a = struct.unpack_from("<BBBB", pal_data, swiz_i * 4)
        rgb_palette.extend((r, g, b))
        alpha_palette.append(min(255, round((a / 128.0) * 255.0)))

    num_sections = struct.unpack_from("<I", data, table_base)[0]
    if num_sections <= 0 or table_base + 4 + num_sections * 4 > len(data):
        raise ValueError(f"Invalid LZSS section count ({num_sections}) at 0x{table_base:X}.")

    rel_offs = [struct.unpack_from("<I", data, table_base + 4 + i * 4)[0] for i in range(num_sections)]
    chunk_pairs = []
    for i, part_off_rel in enumerate(rel_offs):
        part_off_abs = table_base + part_off_rel
        end_abs = (table_base + rel_offs[i + 1]) if (i + 1 < num_sections) else len(data)
        uncomp_size = struct.unpack_from("<I", data, part_off_abs)[0]
        chunk_pairs.append((data[part_off_abs:end_abs], uncomp_size))
    full_pixels = bytearray(b"".join(parallel_decompress_vridge_chunks(chunk_pairs)))

    height = len(full_pixels) // width
    if height <= 0:
        raise ValueError(f"Decoded {len(full_pixels)} pixels, which is smaller than width {width}.")
    pixel_bytes = bytes(full_pixels[: width * height])

    img = Image.frombytes("P", (width, height), pixel_bytes)
    img.putpalette(rgb_palette)

    has_transparency = any(alpha_palette[idx] < 255 for idx in set(pixel_bytes))
    if has_transparency:
        img.save(out_png, transparency=bytes(alpha_palette))
    else:
        img.save(out_png)
    return width, height, num_sections


def build_vridge_indexed_obj(
    png_path: str,
    table_base: int = 0x1800,
    metadata: bytes = None,
    chunk_sizes=None,
    default_chunk_size: int = 0xA000,
):
    """Donor-free Vridge 8bpp indexed graphic builder shared by BK.AFS and PT.AFS (multi-chunk parallel)."""
    img = Image.open(png_path).convert("RGBA")
    width, height = img.size
    pixels = list(img.getdata())

    unique_colors = list(dict.fromkeys(pixels))
    if len(unique_colors) > 256:
        raise ValueError(
            f"Image has {len(unique_colors)} unique colors! Max is 256.\n\n"
            "Reduce/index the PNG to 256 colors or fewer before building.\n"
            "No .obj file was generated."
        )

    color_count = len(unique_colors)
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

    if chunk_sizes and sum(chunk_sizes) == len(indexed_pixels):
        chunks = []
        p_idx = 0
        for sz in chunk_sizes:
            chunks.append(indexed_pixels[p_idx : p_idx + sz])
            p_idx += sz
    else:
        chunks = [
            indexed_pixels[i : i + default_chunk_size]
            for i in range(0, len(indexed_pixels), default_chunk_size)
        ]

    num_sections = len(chunks)
    compiled_chunks = bytearray()
    offsets = []
    table_size = 4 + ((num_sections + 1) * 4)
    initial_padding = (16 - (table_size % 16)) % 16
    current_offset = table_size + initial_padding
    compiled_chunks.extend(b"\x00" * initial_padding)

    compressed_list = parallel_compress_vridge_chunks(chunks)
    for c, compressed_c in zip(chunks, compressed_list):
        payload = struct.pack("<I", len(c)) + compressed_c
        padding_len = (16 - (len(payload) % 16)) % 16
        payload += b"\x00" * padding_len
        offsets.append(current_offset)
        compiled_chunks.extend(payload)
        current_offset += len(payload)
    offsets.append(current_offset)

    out_file = bytearray()
    out_file.extend(palette_data)
    if table_base == 0x1800:
        if metadata is not None and len(metadata) == 0x1400:
            out_file.extend(metadata)
        else:
            out_file.extend(b"\x00" * 0x1400)
    elif table_base != 0x400:
        raise ValueError(f"Unsupported Vridge LZSS table base: 0x{table_base:X}")

    out_file.extend(struct.pack("<I", num_sections))
    for off in offsets:
        out_file.extend(struct.pack("<I", off))
    out_file.extend(compiled_chunks)
    out_file.extend(b"\x00" * 16)

    meta_out = {
        "width": width,
        "height": height,
        "num_sections": num_sections,
        "colors": color_count,
        "table_base": table_base,
    }
    return bytes(out_file), meta_out


def sync_slps_sprite_sectors_from_afs(
    data: bytearray,
    sprite_type: str,
    afs: AFSArchive,
    old_first_sector: int = None,
) -> int:
    """
    Syncs SLPS_255.99's BU_SECTORS / SP_SECTORS table (u16 start_sector, u16 len_sectors)
    against the current 2048-byte aligned layout of BU.AFS / SP.AFS.
    Returns the number of sector entries updated.
    """
    info = get_slps_sprite_table_info(data, sprite_type)
    count = min(info["pose_count"], len(afs.entries))
    if count <= 0:
        return 0

    orig_start_0 = struct.unpack_from("<H", data, info["sec_foff"])[0]
    first_off = afs.entries[0]["offset"]
    use_abs = orig_start_0 > 0 and (old_first_sector is None or orig_start_0 == old_first_sector)

    updated = 0
    for i in range(count):
        ent = afs.entries[i]
        sec_len = (ent["size"] + 2047) // 2048
        if orig_start_0 == 0:
            sec_start = (ent["offset"] - first_off) // 2048
        elif use_abs:
            sec_start = ent["offset"] // 2048
        else:
            sec_start = orig_start_0 + ((ent["offset"] - first_off) // 2048)

        if sec_start > 0xFFFF or sec_len > 0xFFFF:
            raise ValueError(
                f"{sprite_type} pose #{i} sector entry ({sec_start}, {sec_len}) exceeds 16-bit SLPS table limit."
            )
        off = info["sec_foff"] + i * 4
        prev_s, prev_l = struct.unpack_from("<2H", data, off)
        if prev_s != sec_start or prev_l != sec_len:
            struct.pack_into("<2H", data, off, sec_start, sec_len)
            updated += 1
    return updated



# ==========================================
# PR.BIN HARDWARE SPECS, CUT TABLES & REPACKER
# ==========================================

PR_SLPS_OFFSET_TABLE_VA = 0x00238900  # 118 x u32: IDs 0..60 data blocks, IDs 61..117 palettes
PR_SLPS_TOTAL_ENTRIES   = 118
PR_SLPS_FIRST_PAL_ID    = 61
PR_SLPS_HEAP_LUI_VA     = 0x001AC25C  # lui $v0, HI16(pr_bin_byte_size)
PR_SLPS_HEAP_ORI_VA     = 0x001AC264  # ori $a0, $v0, LO16(pr_bin_byte_size)
PR_STOCK_PALETTE_BASE   = 0x00225800

# Stock 57 palettes (PR_ID 61..117): (pr_id, stock_rel_offset_from_0x225800, bpp)
PR_PALETTE_SPECS = [
    (61,  0x0000, 4), (62,  0x0100, 4), (63,  0x0200, 8), (64,  0x0600, 8),
    (65,  0x0A00, 8), (66,  0x0E00, 8), (67,  0x1200, 8), (68,  0x1600, 8),
    (69,  0x1A00, 4), (70,  0x1B00, 4), (71,  0x1C00, 8), (72,  0x2000, 4),
    (73,  0x2100, 4), (74,  0x2200, 4), (75,  0x2300, 4), (76,  0x2400, 4),
    (77,  0x2500, 4), (78,  0x2600, 4), (79,  0x2700, 4), (80,  0x2800, 4),
    (81,  0x2900, 4), (82,  0x2A00, 4), (83,  0x2B00, 8), (84,  0x2F00, 8),
    (85,  0x3300, 8), (86,  0x3700, 8), (87,  0x3B00, 8), (88,  0x3F00, 8),
    (89,  0x4300, 8), (90,  0x4700, 8), (91,  0x4B00, 8), (92,  0x4F00, 8),
    (93,  0x5300, 8), (94,  0x5700, 8), (95,  0x5B00, 8), (96,  0x5F00, 8),
    (97,  0x6300, 8), (98,  0x6700, 4), (99,  0x6800, 8), (100, 0x6C00, 8),
    (101, 0x7000, 8), (102, 0x7400, 8), (103, 0x7800, 8), (104, 0x7C00, 8),
    (105, 0x8000, 8), (106, 0x8400, 8), (107, 0x8800, 8), (108, 0x8C00, 8),
    (109, 0x9000, 8), (110, 0x9400, 8), (111, 0x9800, 8), (112, 0x9C00, 4),
    (113, 0x9D00, 8), (114, 0xA100, 8), (115, 0xA500, 8), (116, 0xA900, 8),
    (117, 0xAD00, 8),
]

def _build_pr_block_specs():
    """
    Returns dict mapping PR_ID (0..60, excluding non-LZSS ID 2) -> hardware spec dict:
      label, width, total_h, chunk_h, n_subs, bpp, pal_id, pal_ids, desc_va, dedicated_desc, max_vram_h
    """
    s = {}
    def add(pid, label, w, th, ch, nsub, bpp, pal_ids, desc_va, dedicated=True, max_vh=None):
        p_list = list(pal_ids) if isinstance(pal_ids, (list, tuple)) else [int(pal_ids)]
        s[pid] = {
            "label": label, "width": w, "total_h": th, "chunk_h": ch, "n_subs": nsub,
            "bpp": bpp, "pal_id": p_list[0], "pal_ids": p_list, "desc_va": desc_va,
            "dedicated_desc": dedicated, "max_vram_h": max_vh or th,
        }

    add(0,  "Save/Load Text",                    512, 512, 256, 2, 4, [61],             0x00228C90, True,  512)
    add(1,  "Menu Option Text",                  256, 256, 256, 1, 4, [61],             0x00229740, True,  256)
    for i in range(11):
        add(3 + i, f"Battle UI Icon #{i+1:02d}", 128, 128, 128, 1, 8, [83 + i],
            0x002299A0 if i == 0 else 0x002299C0, i == 0, 128)
    add(14, "Menu UI 1",                         256, 128, 128, 1, 8, [63],             0x002274C0, True,  128)
    add(15, "Dialogue UI",                       512, 192,  64, 3, 8, [64, 65],         0x00228940, True,  192)
    # PR_ID 16 sits at TBP0=0x3F00 (top of 4MB GS VRAM 0x3F00..0x3FFF), expandable up to 256x512!
    add(16, "Chapter Text",                      256, 192, 192, 1, 4, [61],             0x00228D00, True,  512)
    add(17, "Ruby Text (?)",                     256, 192, 192, 1, 4, [69, 70],         0x00229880, True,  192)
    for i in range(3):
        add(18 + i, f"Extra / Gallery Overlay #{i+1}", 512, 256, 128, 2, 4, [80 + i], 0x00229AC0 + i * 0x20, True, 256)
    add(21, "Dialogue Circle Anims",             384, 256, 128, 2, 8, [71],             0x002285D0, True,  256)
    add(22, "Menu UI 2",                         256, 512, 256, 2, 8, [67, 68],         0x00228490, True,  512)
    add(23, "Static Overlay (?)",                512, 448, 224, 2, 4, [62],             0x00228770, True,  448)
    add(24, "Seal Overlay",                      512, 448, 224, 2, 4, [72],             0x002284D0, True,  448)
    add(25, "Menu Parts Sheet C",                256, 512, 512, 1, 4, [73, 75],         0x002284F0, True,  512)
    add(26, "Menu Parts Sheet D",                256, 448, 448, 1, 4, [74],             0x00228510, True,  448)
    add(27, "Menu Sub-Sheet E",                  256, 448, 448, 1, 4, [76],             0x00228550, True,  448)
    add(28, "Menu Sub-Sheet F",                  256, 256, 256, 1, 4, [77],             0x00228570, True,  256)
    add(29, "Menu Sub-Sheet G",                  512, 512, 256, 2, 4, [78],             0x00228590, True,  512)
    add(30, "Menu Sub-Sheet H",                  256, 512, 512, 1, 4, [79],             0x002285B0, True,  512)
    for i in range(9):
        add(31 + i, f"Battle Slash #{i+1:02d}", 640, 448, 112, 4, 8, [101 + i],       0x00229A40, False, 448)
    add(40, "Battle UI",                         640, 384, 128, 3, 8, [94, 95, 96, 97], 0x00229920, True,  384)
    add(41, "QTE UI",                            640, 512,  64, 8, 8, [66],             0x00228980, True,  512)
    for i in range(11):
        add(42 + i, f"Weapons Text #{i+1:02d} (176x112)", 176, 112, 112, 1, 4, [98],
            0x00229A60 if i == 0 else 0x00229A80, False, 128)
    add(53, "Battle-Related Graphic (?)",        384, 448, 112, 4, 8, [99, 100],        0x00229A20, True,  448)
    add(54, "Title / Menu Graphic A (640x256)",  640, 256, 128, 2, 8, [110],            0x00228FC0, True,  256)
    add(55, "Title / Menu Graphic B (640x128)",  640, 128, 128, 1, 8, [111],            0x00228FE0, True,  128)
    add(56, "Extras Battle Chars",               256, 800, 200, 4, 8, [116, 117],       0x00228DC0, True,  800)
    add(57, "Mea Overlay",                       640, 448, 112, 4, 4, [112],            0x002289A0, True,  448)
    for i in range(3):
        add(58 + i, f"Album Graphic #{i+1} (400x224)", 400, 224, 112, 2, 8, [113 + i], 0x00228D60 + i * 0x20, True, 224)
    return s

PR_BLOCK_SPECS = _build_pr_block_specs()

# Stock fallback UV/Size cut tables when SLPS_255.99 is not linked
PR_STOCK_CUTS_000 = [
    (0, 0, 208, 20), (310, 0, 76, 20), (0, 20, 188, 20), (196, 20, 212, 20),
    (0, 40, 168, 20), (176, 40, 204, 20), (0, 60, 320, 20), (0, 80, 172, 20),
    (192, 80, 280, 20), (0, 100, 152, 20), (164, 100, 96, 20), (0, 120, 364, 20),
    (0, 140, 224, 20), (232, 140, 204, 20), (0, 160, 260, 20), (268, 160, 208, 20),
    (0, 180, 148, 20), (160, 180, 168, 20), (340, 180, 132, 20), (0, 200, 188, 20),
    (196, 200, 276, 20), (0, 220, 224, 20), (232, 220, 204, 20), (0, 240, 260, 20),
    (268, 240, 204, 20), (0, 260, 484, 20), (0, 280, 468, 20), (0, 300, 224, 20),
    (232, 300, 132, 20), (0, 320, 204, 20), (212, 320, 224, 20), (0, 340, 260, 20),
    (208, 280, 260, 20), (0, 360, 168, 20), (176, 360, 336, 20), (0, 380, 328, 20),
    (444, 320, 56, 20), (376, 300, 20, 20), (412, 300, 20, 20), (448, 300, 20, 20),
    (460, 100, 40, 20), (432, 20, 20, 20), (456, 20, 36, 20), (356, 60, 12, 20),
    (368, 60, 12, 20), (380, 60, 12, 20), (376, 120, 40, 20), (432, 120, 56, 20),
    (180, 380, 148, 20), (272, 100, 60, 20), (332, 100, 60, 20), (392, 100, 60, 20),
    (324, 240, 148, 20), (272, 340, 96, 20), (0, 400, 166, 20), (0, 420, 236, 20),
    (248, 420, 164, 20),
]

PR_STOCK_CUTS_001 = [
    (120, 0, 12, 20), (128, 20, 40, 20), (168, 20, 56, 20), (0, 0, 58, 20),
    (58, 0, 58, 20), (116, 0, 90, 20), (0, 20, 126, 20), (206, 0, 42, 20),
    (0, 40, 248, 20), (194, 40, 54, 20), (58, 60, 146, 20), (0, 60, 208, 20),
    (0, 80, 208, 20), (0, 100, 170, 20), (0, 100, 166, 20), (168, 60, 36, 20),
    (0, 120, 236, 20), (0, 140, 208, 20), (0, 160, 164, 20), (0, 180, 152, 20),
    (0, 200, 152, 20),
]

# Full 352-entry Master UI Cut Table (0x0023D830 UVs + 0x0023CD30 SizeQuads): (u, v, w, h, scr_w, scr_h)
PR_STOCK_CUTS_MASTER = [
    (60, 48, 12, 24, 12, 24), (72, 48, 12, 24, 12, 24), (84, 48, 12, 24, 12, 24), (60, 48, 12, 24, 12, 24),
    (72, 48, 12, 24, 12, 24), (84, 48, 12, 24, 12, 24), (60, 48, 12, 24, 12, 24), (72, 48, 12, 24, 12, 24),
    (84, 48, 12, 24, 12, 24), (60, 48, 12, 24, 12, 24), (72, 48, 12, 24, 12, 24), (84, 48, 12, 24, 12, 24),
    (60, 48, 12, 24, 12, 24), (72, 48, 12, 24, 12, 24), (84, 48, 12, 24, 12, 24), (212, 200, 20, 16, 20, 16),
    (232, 200, 20, 16, 20, 16), (236, 216, 16, 20, 16, 20), (236, 236, 16, 20, 16, 20), (24, 168, 24, 20, 24, 20),
    (72, 168, 24, 20, 24, 20), (120, 168, 24, 20, 24, 20), (168, 168, 24, 20, 24, 20), (192, 168, 24, 20, 24, 20),
    (496, 8, 16, 8, 16, 8), (496, 8, 16, 8, 16, 8), (496, 0, 16, 8, 16, 8), (496, 0, 16, 8, 16, 8),
    (496, 60, 12, 16, 12, 16), (156, 200, 28, 20, 28, 20), (184, 200, 28, 20, 28, 20), (0, 0, 48, 28, 48, 28),
    (48, 0, 8, 28, 8, 28), (56, 0, 48, 28, 48, 28), (104, 0, 48, 28, 48, 28), (152, 0, 8, 28, 8, 28),
    (160, 0, 48, 28, 48, 28), (0, 28, 16, 20, 16, 20), (16, 28, 16, 20, 16, 20), (32, 28, 16, 20, 16, 20),
    (48, 28, 16, 20, 16, 20), (64, 28, 16, 20, 16, 20), (80, 28, 16, 20, 16, 20), (96, 28, 16, 20, 16, 20),
    (112, 28, 16, 20, 16, 20), (128, 28, 16, 20, 16, 20), (144, 28, 16, 20, 16, 20), (160, 28, 16, 20, 16, 20),
    (176, 28, 16, 20, 16, 20), (192, 28, 16, 20, 16, 20), (208, 28, 16, 20, 16, 20), (224, 28, 16, 20, 16, 20),
    (208, 0, 12, 8, 640, 8), (208, 8, 12, 8, 640, 8), (0, 0, 640, 448, 640, 448), (0, 0, 268, 168, 268, 168),
    (268, 0, 48, 168, 284, 168), (316, 0, 68, 168, 68, 168), (440, 0, 20, 52, 20, 52), (460, 0, 16, 52, 16, 52),
    (476, 0, 20, 52, 20, 52), (384, 0, 20, 52, 20, 52), (404, 0, 16, 52, 16, 52), (420, 0, 20, 52, 20, 52),
    (0, 168, 24, 20, 24, 20), (384, 52, 48, 52, 48, 52), (412, 84, 32, 16, 32, 16), (384, 52, 16, 32, 16, 32),
    (216, 168, 24, 20, 24, 20), (240, 168, 24, 20, 24, 20), (0, 0, 240, 216, 240, 216), (480, 104, 56, 52, 56, 52),
    (480, 0, 56, 52, 56, 52), (480, 52, 56, 52, 56, 52), (480, 156, 56, 52, 56, 52), (536, 0, 56, 52, 56, 52),
    (536, 156, 56, 52, 56, 52), (536, 52, 56, 52, 56, 52), (536, 104, 56, 52, 56, 52), (520, 372, 56, 52, 56, 52),
    (576, 372, 56, 52, 56, 52), (424, 372, 96, 96, 96, 96), (0, 216, 96, 96, 96, 96), (96, 216, 96, 96, 96, 96),
    (192, 216, 96, 96, 96, 96), (288, 216, 96, 96, 96, 96), (0, 312, 96, 96, 96, 96), (96, 312, 96, 96, 96, 96),
    (192, 312, 96, 96, 96, 96), (288, 312, 96, 96, 96, 96), (384, 248, 36, 32, 36, 32), (384, 280, 28, 32, 28, 32),
    (384, 312, 36, 24, 36, 24), (384, 336, 32, 36, 32, 36), (384, 216, 36, 32, 36, 32), (0, 408, 236, 56, 236, 56),
    (236, 408, 188, 56, 188, 56), (0, 0, 640, 448, 640, 448), (192, 0, 356, 40, 356, 40), (192, 40, 160, 32, 160, 32),
    (192, 72, 160, 32, 160, 32), (352, 40, 128, 32, 128, 32), (352, 72, 104, 32, 104, 32), (0, 0, 640, 32, 640, 32),
    (0, 32, 640, 32, 640, 32), (0, 64, 640, 32, 640, 32), (0, 96, 640, 32, 640, 32), (0, 0, 192, 56, 192, 56),
    (0, 56, 192, 56, 192, 56), (0, 112, 192, 56, 192, 56), (0, 168, 192, 56, 192, 56), (208, 0, 40, 56, 40, 56),
    (248, 0, 4, 56, 4, 56), (208, 120, 40, 56, 40, 56), (208, 56, 40, 4, 40, 4), (208, 176, 40, 4, 40, 4),
    (208, 64, 40, 56, 40, 56), (248, 64, 4, 56, 4, 56), (208, 184, 40, 56, 40, 56), (192, 0, 8, 8, 8, 8),
    (192, 8, 8, 8, 8, 8), (192, 16, 8, 8, 8, 8), (216, 392, 20, 20, 20, 20), (236, 392, 20, 20, 20, 20),
    (96, 160, 4, 16, 4, 16), (100, 160, 4, 16, 4, 16), (104, 160, 20, 16, 20, 16), (0, 216, 168, 32, 168, 32),
    (0, 0, 160, 24, 160, 24), (0, 24, 192, 24, 192, 24), (0, 48, 148, 24, 148, 24), (0, 72, 192, 24, 192, 24),
    (0, 96, 148, 24, 148, 24), (0, 120, 100, 24, 100, 24), (100, 120, 68, 24, 68, 24), (160, 0, 32, 24, 32, 24),
    (148, 48, 52, 24, 52, 24), (148, 96, 28, 12, 28, 12), (148, 108, 28, 12, 28, 12), (176, 96, 28, 16, 28, 16),
    (0, 364, 48, 28, 48, 28), (48, 364, 8, 28, 8, 28), (56, 364, 68, 28, 68, 28), (124, 364, 48, 28, 48, 28),
    (172, 364, 8, 28, 8, 28), (180, 364, 68, 28, 68, 28), (144, 280, 112, 32, 112, 32), (140, 312, 112, 32, 112, 32),
    (168, 120, 32, 16, 32, 16), (0, 144, 72, 16, 72, 16), (72, 144, 52, 16, 52, 16), (124, 144, 84, 16, 84, 16),
    (124, 160, 72, 16, 72, 16), (216, 412, 10, 16, 10, 16), (226, 412, 12, 16, 12, 16), (238, 412, 10, 16, 10, 16),
    (48, 160, 16, 28, 16, 28), (48, 188, 16, 28, 16, 28), (64, 160, 16, 28, 16, 28), (64, 188, 16, 28, 16, 28),
    (80, 160, 16, 28, 16, 28), (80, 188, 16, 28, 16, 28), (96, 176, 112, 20, 112, 20), (96, 196, 112, 20, 112, 20),
    (144, 344, 92, 20, 92, 20), (168, 240, 64, 24, 64, 24), (232, 240, 16, 24, 16, 24), (168, 216, 16, 24, 16, 24),
    (0, 160, 20, 40, 20, 40), (20, 160, 8, 40, 8, 40), (28, 160, 20, 40, 20, 40), (0, 344, 12, 20, 12, 20),
    (120, 344, 12, 20, 12, 20), (132, 344, 12, 20, 12, 20), (180, 392, 12, 16, 12, 16), (192, 392, 12, 16, 96, 16),
    (204, 392, 12, 16, 12, 16), (180, 416, 12, 12, 12, 12), (192, 416, 12, 12, 96, 12), (204, 416, 12, 12, 12, 12),
    (0, 0, 124, 24, 124, 24), (0, 24, 104, 24, 104, 24), (0, 48, 124, 24, 124, 24), (0, 72, 144, 24, 144, 24),
    (0, 96, 64, 24, 64, 24), (0, 120, 124, 24, 124, 24), (0, 144, 84, 24, 84, 24), (0, 168, 104, 24, 104, 24),
    (124, 0, 64, 24, 64, 24), (124, 24, 64, 24, 64, 24), (124, 48, 64, 24, 64, 24), (188, 0, 60, 20, 60, 20),
    (188, 20, 60, 20, 60, 20), (188, 40, 60, 20, 60, 20), (188, 60, 60, 20, 60, 20), (188, 80, 60, 20, 60, 20),
    (188, 100, 60, 20, 60, 20), (188, 120, 60, 20, 60, 20), (188, 140, 60, 20, 60, 20), (0, 280, 144, 32, 144, 32),
    (0, 312, 140, 32, 140, 32), (0, 248, 168, 32, 168, 32), (0, 0, 24, 24, 20, 20), (0, 0, 24, 24, 20, 20),
    (80, 392, 24, 36, 24, 36), (104, 392, 16, 36, 16, 36), (120, 392, 24, 36, 24, 36), (72, 428, 80, 56, 80, 56),
    (180, 392, 12, 12, 12, 12), (192, 392, 12, 12, 64, 12), (204, 392, 12, 12, 12, 12), (180, 404, 12, 12, 12, 40),
    (192, 404, 12, 12, 64, 40), (204, 404, 12, 12, 12, 40), (180, 416, 12, 12, 12, 12), (192, 416, 12, 12, 64, 12),
    (204, 416, 12, 12, 12, 12), (144, 392, 12, 12, 12, 12), (156, 392, 12, 12, 72, 12), (168, 392, 12, 12, 12, 12),
    (144, 404, 12, 12, 12, 48), (156, 404, 12, 12, 72, 48), (168, 404, 12, 12, 12, 48), (144, 416, 12, 12, 12, 12),
    (156, 416, 12, 12, 72, 12), (168, 416, 12, 12, 12, 12), (40, 392, 12, 36, 12, 36), (52, 392, 16, 36, 16, 36),
    (68, 392, 12, 36, 12, 36), (0, 392, 12, 36, 12, 36), (12, 392, 16, 36, 16, 36), (28, 392, 12, 36, 12, 36),
    (0, 0, 80, 56, 80, 56), (0, 0, 256, 80, 256, 80), (0, 0, 512, 192, 512, 192), (0, 76, 40, 44, 40, 44),
    (40, 76, 40, 44, 40, 44), (80, 76, 40, 44, 40, 44), (80, 76, 40, 44, 40, 44), (120, 76, 40, 44, 40, 44),
    (160, 76, 40, 44, 40, 44), (200, 76, 40, 44, 40, 44), (80, 76, 40, 44, 40, 44), (40, 76, 40, 44, 40, 44),
    (240, 76, 40, 44, 40, 44), (80, 76, 40, 44, 40, 44), (200, 76, 40, 44, 40, 44), (80, 76, 40, 44, 40, 44),
    (40, 76, 40, 44, 40, 44), (280, 76, 40, 44, 40, 44), (160, 76, 40, 44, 40, 44), (320, 76, 40, 44, 40, 44),
    (120, 76, 40, 44, 40, 44), (160, 76, 40, 44, 40, 44), (40, 76, 40, 44, 40, 44), (240, 76, 40, 44, 40, 44),
    (280, 76, 40, 44, 40, 44), (40, 76, 40, 44, 40, 44), (360, 76, 40, 44, 40, 44), (160, 76, 40, 44, 40, 44),
    (400, 76, 40, 44, 40, 44), (440, 76, 40, 44, 40, 44), (160, 76, 40, 44, 40, 44), (240, 76, 40, 44, 40, 44),
    (372, 196, 76, 76, 46, 46), (372, 120, 76, 76, 46, 46), (372, 272, 76, 76, 46, 46), (372, 196, 76, 76, 76, 76),
    (372, 120, 76, 76, 76, 76), (372, 272, 76, 76, 76, 76), (0, 120, 32, 40, 32, 40), (116, 228, 108, 108, 108, 108),
    (228, 160, 136, 136, 136, 136), (116, 160, 56, 68, 56, 68), (172, 160, 56, 68, 56, 68), (88, 324, 28, 20, 28, 20),
    (88, 344, 28, 16, 28, 16), (0, 324, 12, 12, 12, 12), (12, 324, 8, 12, 8, 12), (20, 324, 12, 12, 12, 12),
    (0, 336, 28, 12, 28, 12), (140, 360, 28, 12, 28, 12), (480, 76, 32, 100, 32, 100), (480, 176, 32, 156, 32, 156),
    (512, 76, 32, 152, 32, 152), (448, 120, 32, 176, 32, 176), (448, 296, 32, 88, 32, 88), (116, 336, 224, 24, 224, 24),
    (544, 76, 24, 308, 24, 308), (520, 228, 24, 140, 24, 140), (320, 120, 16, 8, 16, 8), (568, 76, 38, 24, 38, 24),
    (568, 100, 38, 24, 38, 24), (568, 124, 38, 24, 38, 24), (568, 148, 38, 24, 38, 24), (606, 76, 26, 24, 26, 24),
    (606, 100, 26, 24, 26, 24), (606, 124, 26, 24, 26, 24), (606, 148, 26, 24, 26, 24), (568, 220, 12, 12, 12, 12),
    (580, 220, 12, 12, 80, 12), (592, 220, 12, 12, 12, 12), (568, 232, 12, 12, 12, 100), (580, 232, 12, 12, 80, 100),
    (592, 232, 12, 12, 12, 100), (568, 244, 12, 12, 12, 12), (580, 244, 12, 12, 80, 12), (592, 244, 12, 12, 12, 12),
    (568, 100, 38, 24, 38, 24), (568, 172, 38, 24, 38, 24), (568, 196, 38, 24, 38, 24), (606, 172, 26, 24, 26, 24),
    (606, 76, 26, 24, 26, 24), (606, 148, 26, 24, 26, 24), (568, 220, 12, 12, 12, 12), (580, 220, 12, 12, 80, 12),
    (592, 220, 12, 12, 12, 12), (568, 232, 12, 12, 12, 72), (580, 232, 12, 12, 80, 72), (592, 232, 12, 12, 12, 72),
    (568, 244, 12, 12, 12, 12), (580, 244, 12, 12, 80, 12), (592, 244, 12, 12, 12, 12), (340, 348, 108, 32, 108, 32),
    (168, 360, 12, 12, 12, 12), (288, 360, 12, 12, 12, 12), (300, 360, 12, 12, 12, 12), (312, 360, 12, 12, 12, 12),
    (324, 360, 12, 12, 12, 12), (32, 324, 8, 12, 8, 12), (140, 372, 68, 12, 68, 12), (208, 372, 64, 12, 64, 12),
    (272, 372, 64, 4, 88, 4), (272, 372, 64, 4, 72, 4), (0, 0, 24, 24, 24, 24), (0, 0, 232, 232, 232, 232),
    (0, 232, 232, 232, 232, 232), (0, 0, 128, 128, 128, 128), (0, 0, 640, 448, 640, 448), (0, 0, 640, 448, 640, 448),
    (0, 0, 768, 224, 768, 224), (0, 0, 176, 28, 176, 28), (0, 28, 176, 28, 176, 28), (0, 56, 176, 28, 176, 28),
    (0, 84, 176, 28, 176, 28), (0, 0, 20, 40, 20, 40), (0, 240, 12, 12, 12, 12), (12, 240, 8, 8, 8, 8),
    (0, 0, 256, 256, 256, 256), (0, 0, 256, 256, 256, 256), (0, 0, 256, 320, 256, 320), (0, 0, 0, 0, 0, 0),
]

# SLPS UI Cut Table definitions: (uv_base_va, size_base_va, count)
PR_SLPS_CUT_TABLES = {
    "pr000":  (0x0023EA60, 0x0023EB50, 57),
    "pr001":  (0x002421B0, 0x00242100, 21),
    "master": (0x0023D830, 0x0023CD30, 352),
}
PR_SLPS_CH_SUB_WIDTHS_VA = 0x0023FC40  # 8 x u16 (*16 px) X-advance for part suffix after Ch Subtitles (IDs 180..187)
PR_STOCK_MASTER_CUTS     = 352
PR_STOCK_CHAPTERS        = 8
PR_DEFAULT_CH_SUFFIX_GAP = 8           # Stock 0x0023FC40 uses (subtitle_w_px + 8) * 16 subpixels

# 10-Slot Master Archive Descriptor Table (decoded from 0x0019F8F0 / 0x0019F9F0)
SLPS_ARCHIVE_DESC_VA     = 0x00237980  # 10 x 0x2C (44-byte) static archive descriptors -> copied to 0x00263DD0
SLPS_ARCHIVE_DESC_COUNT  = 10
SLPS_ARCHIVE_DESC_STRIDE = 0x2C

# SHUI (0x01E90000) PT_LOAD Extension Segment for Master, PR 000, PR 001 Cutout & Chapter Expansion
SLPS_UI_EXT_MAGIC        = b"SHUI"
SLPS_UI_EXT_VERSION      = 3
SLPS_UI_EXT_VADDR        = 0x01E90000  # High EE RAM right above SHSP (0x01E80000..0x01E8D080) and below SHANALBM (0x01EE0000)
SLPS_MAX_MASTER_CUTS     = 512         # IDs 0..511 (ID 351 preserved as Blank Sentinel; 512 used as out-of-range sentinel)
SLPS_MAX_LOCAL_CUTS      = 128         # Max cuts each for relocated PR 000 (stock 57) and PR 001 (stock 21)
SLPS_MAX_CHAPTERS        = 64          # Supports stock SC[0..7] (state 0..31) + ShanaISOHandler SHCH SC[8..63] (state 32..87)

SHUI_OFF_TRAMP_CH_NUM    = 0x0040      # 15-insn SHCH-aware trampoline for Chapter Number draw (0x001D18F4)
SHUI_OFF_TRAMP_CH_SUB    = 0x0080      # 6-insn trampoline for Chapter Subtitle draw (0x001D191C)
SHUI_OFF_TRAMP_CH_SUF    = 0x00A0      # 11-insn SHCH-aware trampoline for Part Suffix draw (0x001D1984)
SHUI_OFF_CH_SUB_IDS      = 0x0100      # 64 x u16 Master Cut IDs for Chapter Subtitles (SC[0..63])
SHUI_OFF_CH_NUM_IDS      = 0x0180      # 64 x u16 Master Cut IDs for Chapter Numbers   (SC[0..63])
SHUI_OFF_CH_SUB_XADV     = 0x0200      # 64 x u16 X-advance (*16 subpx) before Part Suffix (SC[0..63])
SHUI_OFF_CH_SUF_IDS      = 0x0280      # 64 x u16 Part Suffix Cut IDs for extended SC[8..63] (188/189/190 or 512=None)
SHUI_OFF_CUT_OWNER_PR    = 0x0300      # 512 x u8 owning PR_ID (0..60, or 0xFF = stock/unassigned)
SHUI_OFF_CUT_CHAP_TAG    = 0x0500      # 512 x u8 role tag (0=none, 0x40|ch = Ch.Sub, 0x80|ch = Ch.Num)
SHUI_OFF_MASTER_SIZES    = 0x0800      # 512 x 8B SizeQuads (4,096 B: 0x0800..0x17FF)
SHUI_OFF_MASTER_UVS      = 0x1800      # 512 x 4B UVs       (2,048 B: 0x1800..0x1FFF)
SHUI_V1_SEG_SIZE         = 0x2000      # v1 SHUI size (8,192 B)
SHUI_OFF_PR000_SIZES     = 0x2000      # 128 x 8B PR 000 SizeQuads (1,024 B: 0x2000..0x23FF)
SHUI_OFF_PR000_UVS       = 0x2400      # 128 x 4B PR 000 UVs       (  512 B: 0x2400..0x25FF)
SHUI_OFF_PR001_SIZES     = 0x2600      # 128 x 8B PR 001 SizeQuads (1,024 B: 0x2600..0x29FF)
SHUI_OFF_PR001_UVS       = 0x2A00      # 128 x 4B PR 001 UVs       (  512 B: 0x2A00..0x2BFF)
SHUI_SEG_SIZE            = 0x2C00      # v2 SHUI size (11,264 B, 0x80-aligned)

# Local PR 000 (func 0x001CC8F0) & PR 001 (func 0x001DCA50) Cut Table Xrefs & Cap Sites
SLPS_LOCAL_CUT_META = {
    "pr000": {
        "stock_count": 57,
        "uv_xref":   (0x001CC96C, 0x001CC9C0),  # lui $v0 (delay slot) / addiu $v0 -> 0x0023EA60
        "size_xref": (0x001CCA04, 0x001CCA0C),  # lui $a0 / addiu $a0 -> 0x0023EB50
        "cap_va":    0x001CC964,                # sltiu $v0, $v1, 57
        "shui_sz_off": SHUI_OFF_PR000_SIZES,
        "shui_uv_off": SHUI_OFF_PR000_UVS,
        "hdr_cnt_off": 0x0A,                    # u16 count in SHUI header +0x0A
    },
    "pr001": {
        "stock_count": 21,
        "uv_xref":   (0x001DCBDC, 0x001DCBE4),  # lui $v0 / addiu $v0 -> 0x002421B0
        "size_xref": (0x001DCBF8, 0x001DCBFC),  # lui $a0 / addiu $a0 -> 0x00242100
        "cap_va":    0x001DCB5C,                # slti  $at, $v0, 21
        "shui_sz_off": SHUI_OFF_PR001_SIZES,
        "shui_uv_off": SHUI_OFF_PR001_UVS,
        "hdr_cnt_off": 0x0C,                    # u16 count in SHUI header +0x0C
    },
}

# All 34 LUI/ADDIU pointer pairs in 0x001B56F0..0x001B6834 referencing Master UV / Master Size (+0, +4, +6)
SLPS_MASTER_CUT_XREFS = [
    ("UV",   0, 0x001B5760, 0x001B5764),
    ("SIZE", 0, 0x001B5814, 0x001B581C),
    ("SIZE", 6, 0x001B5A18, 0x001B5A1C),  # &g_MasterSizes[0].scr_h8 (0x0023CD36) in 0x001B5970
    ("UV",   0, 0x001B5AD8, 0x001B5AE0),
    ("SIZE", 0, 0x001B5AF0, 0x001B5AF4),
    ("SIZE", 0, 0x001B5B18, 0x001B5B20),
    ("UV",   0, 0x001B5B3C, 0x001B5B44),
    ("UV",   0, 0x001B5B74, 0x001B5B80),
    ("SIZE", 0, 0x001B5B8C, 0x001B5B90),
    ("SIZE", 4, 0x001B5C7C, 0x001B5C80),  # &g_MasterSizes[0].scr_w16 (0x0023CD34) in 0x001B5BD0
    ("UV",   0, 0x001B5D10, 0x001B5D18),
    ("UV",   0, 0x001B5D74, 0x001B5D7C),
    ("UV",   0, 0x001B5DAC, 0x001B5DB8),
    ("SIZE", 0, 0x001B5D28, 0x001B5D2C),
    ("SIZE", 0, 0x001B5D50, 0x001B5D58),
    ("SIZE", 0, 0x001B5DC4, 0x001B5DC8),
    ("SIZE", 0, 0x001B5E1C, 0x001B5E24),
    ("SIZE", 0, 0x001B5E8C, 0x001B5E94),
    ("UV",   0, 0x001B5EA8, 0x001B5EAC),
    ("SIZE", 0, 0x001B5F7C, 0x001B5F84),
    ("UV",   0, 0x001B60A8, 0x001B60B0),
    ("SIZE", 0, 0x001B615C, 0x001B6164),
    ("UV",   0, 0x001B628C, 0x001B6294),
    ("SIZE", 0, 0x001B637C, 0x001B6384),
    ("UV",   0, 0x001B63BC, 0x001B63C0),
    ("SIZE", 0, 0x001B646C, 0x001B6474),
    ("UV",   0, 0x001B64AC, 0x001B64B0),
    ("SIZE", 0, 0x001B65D0, 0x001B65D8),
    ("UV",   0, 0x001B6634, 0x001B663C),
    ("SIZE", 0, 0x001B6638, 0x001B6640),
    ("UV",   0, 0x001B66FC, 0x001B6708),
    ("SIZE", 0, 0x001B6714, 0x001B6718),
    ("SIZE", 0, 0x001B675C, 0x001B676C),
    ("UV",   0, 0x001B682C, 0x001B6834),
]

# All 23 `slti reg, id, <cap>` bounds-check sites across the Master Draw module (0x001B56F0..0x001B6818)
SLPS_MASTER_CUT_CAP_SITES = [
    0x001B5724, 0x001B58A8,
    0x001B59F8, 0x001B5A58, 0x001B5A74, 0x001B5AB0,
    0x001B5C58, 0x001B5CAC, 0x001B5CC0, 0x001B5CE0,
    0x001B5E08, 0x001B5E78, 0x001B5F68, 0x001B6148,
    0x001B6368, 0x001B6374, 0x001B6458, 0x001B6464,
    0x001B6548, 0x001B6618, 0x001B66E8, 0x001B6754,
    0x001B6818,
]

# Chapter Save/Load Renderer patch sites inside func 0x001D1540
SLPS_CH_NUM_JAL_VA        = 0x001D18F4  # jal 0x001B6670 -> jal TRAMP_CH_NUM (0x01E90040)
SLPS_CH_SUB_JAL_VA        = 0x001D191C  # jal 0x001B6670 -> jal TRAMP_CH_SUB (0x01E90080)
SLPS_CH_NO_SUFFIX_IMM_VA  = 0x001D1948  # daddiu $a0, $zero, 351 -> 512 (no-suffix blank sentinel)
SLPS_CH_XADV_LUI_VA       = 0x001D1960  # lui   $v0, HI(g_ChSubXAdv)
SLPS_CH_XADV_ADDIU_VA     = 0x001D1964  # addiu $v0, $v0, LO(g_ChSubXAdv)
SLPS_CH_SUF_JAL_VA        = 0x001D1984  # jal 0x001B6670 -> jal TRAMP_CH_SUF (0x01E900A0)
SLPS_MASTER_DRAW_6670_VA  = 0x001B6670

PR_CHAPTER_SUFFIX_CHOICES = [
    ("None / Blank (No Part Indicator)", SLPS_MAX_MASTER_CUTS),
    ("Part 1 Indicator (Master #188)",   188),
    ("Part 2 Indicator (Master #189)",   189),
    ("Part 3 Indicator (Master #190)",   190),
]

# Complete UI Cutout Sheet Presets (Dropdown label, table_key, id_list_or_None)
# Note: Runtime-stepped 0-9 digit strips (PR 000, PR 022, PR 040) stay off the viewer and are appended
# exclusively when exporting GIMP guides; PR 056 & PR 058..060 use their full grid presets directly.
PR_CUT_SOURCE_PRESETS = [
    ("Auto (Match PR_ID)",                                    "auto",          None),
    ("PR 000: Save/Load Text (57 cuts @ 0x23EA60)",           "pr000",         list(range(0, 57))),
    ("PR 001: Menu Option Text (21 cuts @ 0x242100)",         "pr001",         list(range(0, 21))),
    ("PR 014: Menu UI 1 (38 cuts: Master 0..14, 31..53)",     "master",        list(range(0, 15)) + list(range(31, 54))),
    ("PR 015: Dialogue UI (25 cuts: Master 19..28, 55..69)",  "master",        list(range(19, 29)) + list(range(55, 70))),
    ("PR 016: Chapter Text (19 cuts: Master 180..198)",       "master",        list(range(180, 199))),
    ("PR 022: Menu UI 2 (92 cuts: Master 119..179, 199..231)","master",        list(range(119, 180)) + [199, 200, 201] + list(range(204, 232))),
    ("PR 025: Menu Parts Banners (12 cuts: Master 107..118)", "master",        list(range(107, 119))),
    ("PR 028: Menu Scroll/Arrows (6 cuts: Master 15..18,29..30)", "master",    [15, 16, 17, 18, 29, 30]),
    ("PR 040: Battle UI (99 cuts: Master 235..333)",          "master",        list(range(235, 334))),
    ("PR 041: QTE UI (28 cuts: Master 70..96, 346)",          "master",        list(range(70, 97)) + [346]),
    ("PR 042..052: Weapons Text (4 strips: Master 341..344)", "master",        [341, 342, 343, 344]),
    ("PR 054: Title/Menu Graphic A (5 cuts: Master 98..102)", "master",        list(range(98, 103))),
    ("PR 055: Title/Menu Graphic B (4 banners: Master 103..106)", "master",    [103, 104, 105, 106]),
    ("PR 056: Extras Battle Chars (1x10 Grid, 256x80)",       "grid_pr056",    None),
    ("PR 058..060: Album Graphics (5x4 Grid, 80x56)",         "grid_album",    None),
    ("Master Cut Table (Custom Range 0..351)",                "master_custom", None),
    ("None",                                                  "none",          None),
]

# Auto PR_ID -> index into PR_CUT_SOURCE_PRESETS
PR_AUTO_CUT_PRESET_MAP = {
    0:  1,
    1:  2,
    14: 3,
    15: 4,
    16: 5,
    22: 6,
    25: 7,
    28: 8,
    40: 9,
    41: 10,
    **{pid: 11 for pid in range(42, 53)},
    54: 12,
    55: 13,
    56: 14,
    **{pid: 15 for pid in range(58, 61)},
}


def describe_master_cut_role(cut_id: int) -> str:
    if 0 <= cut_id <= 14:
        return "Menu UI 1 Indicator"
    if cut_id in (15, 16, 17, 18, 29, 30):
        return "Menu Scroll/Arrow"
    if 19 <= cut_id <= 28:
        return "Dialogue UI Prompt"
    if 31 <= cut_id <= 51:
        return "Menu UI 1 Bar/Icon"
    if cut_id in (52, 53):
        return "Menu Divider Bar"
    if cut_id == 54:
        return "Full Overlay Quad"
    if 55 <= cut_id <= 69:
        return "Dialogue UI Box/Part"
    if 70 <= cut_id <= 96:
        return "QTE UI Prompt/Part"
    if cut_id == 97:
        return "Seal Full Overlay"
    if 98 <= cut_id <= 102:
        return "Title/Menu A Part"
    if 103 <= cut_id <= 106:
        return f"Title/Menu B Banner #{cut_id - 102}"
    if 107 <= cut_id <= 118:
        return "Menu Parts Banner/Cap"
    if 119 <= cut_id <= 179:
        return "Menu UI 2 Label/Part"
    if 180 <= cut_id <= 187:
        return f"Ch.{cut_id - 180} Subtitle"
    if 188 <= cut_id <= 190:
        return f"Part Suffix {cut_id - 188}"
    if 191 <= cut_id <= 198:
        return f"Ch.{cut_id - 191} Number"
    if 199 <= cut_id <= 201:
        return "Extra/Gallery Header"
    if cut_id in (202, 203):
        return "Font Glyph Quad"
    if 204 <= cut_id <= 231:
        return "Menu UI 2 Frame/9-Slice"
    if cut_id == 232:
        return "Album Tile Base (80x56)"
    if cut_id == 233:
        return "Extras Char Base (256x80)"
    if cut_id == 234:
        return "Dialogue Full Sheet"
    if 235 <= cut_id <= 333:
        return "Battle UI HUD/Box"
    if cut_id == 334:
        return "Battle Glyph Quad"
    if cut_id in (335, 336):
        return f"Battle Panel Half #{cut_id - 334}"
    if cut_id == 337:
        return "Battle UI Icon Quad"
    if cut_id in (338, 339):
        return "Battle Slash Quad"
    if cut_id == 340:
        return "PT Graphic Quad"
    if 341 <= cut_id <= 344:
        return f"Weapon Text Strip #{cut_id - 340}"
    if 345 <= cut_id <= 347:
        return "QTE/Battle Marker"
    if 348 <= cut_id <= 350:
        return "Sub Graphic Quad"
    if cut_id == 351:
        return "Blank Sentinel"
    return f"Master #{cut_id}"


def read_slps_pr_offsets(slps_bytes: bytes):
    """Reads all 118 PR.BIN byte offsets (IDs 0..117) and heap cap from SLPS_255.99."""
    segs = parse_elf_load_segs(slps_bytes)
    foff = elf_vaddr_to_file(PR_SLPS_OFFSET_TABLE_VA, segs)
    if foff is None or foff + PR_SLPS_TOTAL_ENTRIES * 4 > len(slps_bytes):
        raise ValueError("Could not locate PR.BIN offset table at 0x00238900 in SLPS.")
    offsets = list(struct.unpack_from(f"<{PR_SLPS_TOTAL_ENTRIES}I", slps_bytes, foff))

    f_lui = elf_vaddr_to_file(PR_SLPS_HEAP_LUI_VA, segs)
    f_ori = elf_vaddr_to_file(PR_SLPS_HEAP_ORI_VA, segs)
    heap_cap = None
    if f_lui is not None and f_ori is not None:
        w_hi = struct.unpack_from("<I", slps_bytes, f_lui)[0]
        w_lo = struct.unpack_from("<I", slps_bytes, f_ori)[0]
        heap_cap = ((w_hi & 0xFFFF) << 16) | (w_lo & 0xFFFF)
    return offsets, heap_cap, segs


def read_slps_pr_desc(slps_bytes: bytes, segs, desc_va: int):
    """Reads live (total_bytes, chunk_bytes, total_h, chunk_h, tbp0, tbw, psm, width, cur_h, cbp) from SLPS."""
    if not desc_va:
        return None
    fo = elf_vaddr_to_file(desc_va, segs)
    if fo is None or fo + 0x1C > len(slps_bytes):
        return None
    tot_b, chk_b, tot_h, chk_h, tbp0, tbw, psm, dx, dy, w_px, ch_px, cbp = struct.unpack_from("<II10H", slps_bytes, fo)
    if w_px == 0 or tot_h == 0 or psm not in (19, 20):
        return None
    return {
        "total_bytes": tot_b, "chunk_bytes": chk_b,
        "total_h": tot_h, "chunk_h": chk_h if chk_h > 0 else tot_h,
        "tbp0": tbp0, "tbw": tbw, "bpp": 8 if psm == 19 else 4,
        "width": w_px, "cur_h": ch_px, "cbp": cbp,
    }


def build_procedural_grid_cuts(
    grid_key: str,
    sheet_w: int,
    sheet_h: int,
    slps_bytes: bytes = None,
) -> list:
    """
    Builds procedural stepped grid cuts for sheets whose U/V are stepped in MIPS code
    from a single Master Cut tile size (ID 233 = 256x80 for PR 056; ID 232 = 80x56 for PR 058..060).
    """
    if grid_key == "grid_pr056":
        base_entry = read_slps_cut_entries(slps_bytes, "master", id_list=[233])
        tw = base_entry[0]["w"] if (base_entry and base_entry[0]["w"] > 0) else 256
        th = base_entry[0]["h"] if (base_entry and base_entry[0]["h"] > 0) else 80
        n_rows = max(1, sheet_h // th)
        return [
            {
                "id": r,
                "table": grid_key,
                "role": f"Extras Char Strip #{r:02d} (Master #233 step)",
                "u": 0,
                "v": r * th,
                "w": min(tw, sheet_w),
                "h": th,
                "scr_w": min(tw, sheet_w),
                "scr_h": th,
            }
            for r in range(n_rows)
        ]

    if grid_key == "grid_album":
        base_entry = read_slps_cut_entries(slps_bytes, "master", id_list=[232])
        tw = base_entry[0]["w"] if (base_entry and base_entry[0]["w"] > 0) else 80
        th = base_entry[0]["h"] if (base_entry and base_entry[0]["h"] > 0) else 56
        n_cols = max(1, sheet_w // tw)
        n_rows = max(1, sheet_h // th)
        out = []
        idx = 0
        for r in range(n_rows):
            for c in range(n_cols):
                out.append({
                    "id": idx,
                    "table": grid_key,
                    "role": f"Album CG Slot R{r+1}C{c+1} (Master #232 step)",
                    "u": c * tw,
                    "v": r * th,
                    "w": tw,
                    "h": th,
                    "scr_w": tw,
                    "scr_h": th,
                })
                idx += 1
        return out

    return []


def read_slps_archive_descriptors(slps_bytes: bytes) -> list:
    """
    Decodes the 10 static 44-byte (0x2C) archive descriptors at 0x00237980
    (initialized by 0x0019F9F0 into 0x00263DD0).
    """
    segs = parse_elf_load_segs(slps_bytes)
    fo_base = elf_vaddr_to_file(SLPS_ARCHIVE_DESC_VA, segs)
    if fo_base is None or fo_base + SLPS_ARCHIVE_DESC_COUNT * SLPS_ARCHIVE_DESC_STRIDE > len(slps_bytes):
        return []
    rows = []
    for slot in range(SLPS_ARCHIVE_DESC_COUNT):
        rec_fo = fo_base + slot * SLPS_ARCHIVE_DESC_STRIDE
        words = list(struct.unpack_from("<11I", slps_bytes, rec_fo))
        mode_b = struct.unpack_from("<b", slps_bytes, rec_fo + 0x14)[0]
        strs = []
        for wi, wv in enumerate(words):
            if 0x00100000 <= wv < 0x00350000:
                s_fo = elf_vaddr_to_file(wv, segs)
                if s_fo is not None and s_fo < len(slps_bytes):
                    raw_s = slps_bytes[s_fo : min(len(slps_bytes), s_fo + 48)].split(b"\x00", 1)[0]
                    if 1 <= len(raw_s) <= 40 and all(0x20 <= b <= 0x7E for b in raw_s):
                        strs.append((wi, raw_s.decode("ascii")))
        rows.append({
            "slot": slot,
            "va": SLPS_ARCHIVE_DESC_VA + slot * SLPS_ARCHIVE_DESC_STRIDE,
            "fo": rec_fo,
            "words": words,
            "mode_byte": mode_b,
            "strings": strs,
        })
    return rows


def sync_slps_archive_descriptor_size(
    slps_mut: bytearray,
    archive_basename: str,
    old_byte_size: int,
    new_byte_size: int,
) -> list:
    """
    Checks the 10-entry 0x00237980 archive table for `archive_basename` (e.g. 'PR.BIN', 'BU.AFS')
    and updates any u32 size/sector field matching old_byte_size (or old_sectors) to new_byte_size.
    Returns a list of human-readable patch notes (empty if the table stores 0/dynamic size).
    """
    if old_byte_size <= 0 or new_byte_size <= 0 or old_byte_size == new_byte_size:
        return []
    target_low = os.path.basename(archive_basename).lower()
    old_aligned = align_2048(old_byte_size)
    new_aligned = align_2048(new_byte_size)
    old_secs = (old_byte_size + 2047) // 2048
    new_secs = (new_byte_size + 2047) // 2048

    patched_notes = []
    for rec in read_slps_archive_descriptors(slps_mut):
        matched_name = any(target_low in s_val.lower() for _, s_val in rec["strings"])
        if not matched_name:
            continue
        ptr_indices = {wi for wi, _ in rec["strings"]}
        for wi, wv in enumerate(rec["words"]):
            if wi in ptr_indices or wi == 5 or wv == 0:
                continue
            f_off = rec["fo"] + wi * 4
            if wv == old_byte_size:
                struct.pack_into("<I", slps_mut, f_off, new_byte_size)
                patched_notes.append(f"0x{rec['va'] + wi*4:08X} (bytes 0x{wv:X}->0x{new_byte_size:X})")
            elif wv == old_aligned:
                struct.pack_into("<I", slps_mut, f_off, new_aligned)
                patched_notes.append(f"0x{rec['va'] + wi*4:08X} (aligned bytes 0x{wv:X}->0x{new_aligned:X})")
            elif old_secs > 4 and wv == old_secs:
                struct.pack_into("<I", slps_mut, f_off, new_secs)
                patched_notes.append(f"0x{rec['va'] + wi*4:08X} (sectors {wv}->{new_secs})")
    return patched_notes


def find_ui_ext_header(data: bytes, segs: list):
    """Returns (seg_vaddr, seg_foff, seg_filesz, version, master_cut_count, chapter_count) if SHUI PT_LOAD is present."""
    for p_vaddr, p_off, p_filesz, _ in segs:
        if p_filesz >= SHUI_V1_SEG_SIZE and data[p_off : p_off + 4] == SLPS_UI_EXT_MAGIC:
            ver, cut_cnt, ch_cnt, _ = struct.unpack_from("<4H", data, p_off + 4)
            return p_vaddr, p_off, p_filesz, ver, cut_cnt, ch_cnt
    return None


def get_slps_ui_ext_info(slps_bytes: bytes = None) -> dict:
    """Returns live Master, PR 000, PR 001 Cut Table & Chapter metadata from SLPS_255.99."""
    stock_uv_va, stock_sz_va, stock_cnt = PR_SLPS_CUT_TABLES["master"]
    st_pr0_uv, st_pr0_sz, st_pr0_cnt = PR_SLPS_CUT_TABLES["pr000"]
    st_pr1_uv, st_pr1_sz, st_pr1_cnt = PR_SLPS_CUT_TABLES["pr001"]
    if not slps_bytes:
        return {
            "relocated": False,
            "local_relocated": False,
            "segs": [],
            "uv_va": stock_uv_va,
            "sz_va": stock_sz_va,
            "master_cut_count": stock_cnt,
            "pr000_uv_va": st_pr0_uv, "pr000_sz_va": st_pr0_sz, "pr000_cut_count": st_pr0_cnt,
            "pr001_uv_va": st_pr1_uv, "pr001_sz_va": st_pr1_sz, "pr001_cut_count": st_pr1_cnt,
            "chapter_count": PR_STOCK_CHAPTERS,
            "ch_sub_ids": list(range(180, 188)),
            "ch_num_ids": list(range(191, 199)),
            "ch_suf_ids": [SLPS_MAX_MASTER_CUTS] * PR_STOCK_CHAPTERS,
            "ch_sub_xadv_px": [PR_STOCK_CUTS_MASTER[180 + i][2] + PR_DEFAULT_CH_SUFFIX_GAP for i in range(8)],
            "cut_owner_pr": {},
            "cut_chap_tag": {},
        }

    segs = parse_elf_load_segs(slps_bytes)
    ext = find_ui_ext_header(slps_bytes, segs)
    if ext is None:
        fo_adv = elf_vaddr_to_file(PR_SLPS_CH_SUB_WIDTHS_VA, segs)
        if fo_adv is not None and fo_adv + 16 <= len(slps_bytes):
            xadv_px = [v // 16 for v in struct.unpack_from("<8H", slps_bytes, fo_adv)]
        else:
            xadv_px = [PR_STOCK_CUTS_MASTER[180 + i][2] + PR_DEFAULT_CH_SUFFIX_GAP for i in range(8)]
        return {
            "relocated": False,
            "local_relocated": False,
            "segs": segs,
            "uv_va": stock_uv_va,
            "sz_va": stock_sz_va,
            "master_cut_count": stock_cnt,
            "pr000_uv_va": st_pr0_uv, "pr000_sz_va": st_pr0_sz, "pr000_cut_count": st_pr0_cnt,
            "pr001_uv_va": st_pr1_uv, "pr001_sz_va": st_pr1_sz, "pr001_cut_count": st_pr1_cnt,
            "chapter_count": PR_STOCK_CHAPTERS,
            "ch_sub_ids": list(range(180, 188)),
            "ch_num_ids": list(range(191, 199)),
            "ch_suf_ids": [SLPS_MAX_MASTER_CUTS] * PR_STOCK_CHAPTERS,
            "ch_sub_xadv_px": xadv_px,
            "cut_owner_pr": {},
            "cut_chap_tag": {},
        }

    seg_va, seg_fo, seg_fsz, ver, cut_cnt, ch_cnt = ext
    cut_cnt = max(PR_STOCK_MASTER_CUTS, min(SLPS_MAX_MASTER_CUTS, cut_cnt))
    ch_cnt = max(PR_STOCK_CHAPTERS, min(SLPS_MAX_CHAPTERS, ch_cnt))

    sub_ids = list(struct.unpack_from(f"<{ch_cnt}H", slps_bytes, seg_fo + SHUI_OFF_CH_SUB_IDS))
    num_ids = list(struct.unpack_from(f"<{ch_cnt}H", slps_bytes, seg_fo + SHUI_OFF_CH_NUM_IDS))
    xadv_px = [v // 16 for v in struct.unpack_from(f"<{ch_cnt}H", slps_bytes, seg_fo + SHUI_OFF_CH_SUB_XADV)]
    if ver >= 3:
        suf_ids = list(struct.unpack_from(f"<{ch_cnt}H", slps_bytes, seg_fo + SHUI_OFF_CH_SUF_IDS))
    else:
        suf_ids = [SLPS_MAX_MASTER_CUTS] * ch_cnt

    owners_raw = slps_bytes[seg_fo + SHUI_OFF_CUT_OWNER_PR : seg_fo + SHUI_OFF_CUT_OWNER_PR + cut_cnt]
    tags_raw = slps_bytes[seg_fo + SHUI_OFF_CUT_CHAP_TAG : seg_fo + SHUI_OFF_CUT_CHAP_TAG + cut_cnt]
    owner_map = {cid: pr for cid, pr in enumerate(owners_raw) if pr != 0xFF}
    tag_map = {cid: tg for cid, tg in enumerate(tags_raw) if tg != 0}

    has_local = (ver >= 2 and seg_fsz >= SHUI_SEG_SIZE)
    if has_local:
        pr0_cnt, pr1_cnt = struct.unpack_from("<2H", slps_bytes, seg_fo + 0x0A)
        pr0_cnt = max(st_pr0_cnt, min(SLPS_MAX_LOCAL_CUTS, pr0_cnt or st_pr0_cnt))
        pr1_cnt = max(st_pr1_cnt, min(SLPS_MAX_LOCAL_CUTS, pr1_cnt or st_pr1_cnt))
        pr0_uv_va = seg_va + SHUI_OFF_PR000_UVS
        pr0_sz_va = seg_va + SHUI_OFF_PR000_SIZES
        pr1_uv_va = seg_va + SHUI_OFF_PR001_UVS
        pr1_sz_va = seg_va + SHUI_OFF_PR001_SIZES
    else:
        pr0_cnt, pr1_cnt = st_pr0_cnt, st_pr1_cnt
        pr0_uv_va, pr0_sz_va = st_pr0_uv, st_pr0_sz
        pr1_uv_va, pr1_sz_va = st_pr1_uv, st_pr1_sz

    return {
        "relocated": True,
        "local_relocated": has_local,
        "segs": segs,
        "seg_va": seg_va,
        "seg_fo": seg_fo,
        "seg_fsz": seg_fsz,
        "version": ver,
        "uv_va": seg_va + SHUI_OFF_MASTER_UVS,
        "sz_va": seg_va + SHUI_OFF_MASTER_SIZES,
        "master_cut_count": cut_cnt,
        "pr000_uv_va": pr0_uv_va, "pr000_sz_va": pr0_sz_va, "pr000_cut_count": pr0_cnt,
        "pr001_uv_va": pr1_uv_va, "pr001_sz_va": pr1_sz_va, "pr001_cut_count": pr1_cnt,
        "chapter_count": ch_cnt,
        "ch_sub_ids": sub_ids,
        "ch_num_ids": num_ids,
        "ch_suf_ids": suf_ids,
        "ch_sub_xadv_px": xadv_px,
        "cut_owner_pr": owner_map,
        "cut_chap_tag": tag_map,
    }


def _build_shui_ch_num_trampoline(seg_vaddr: int, num_tbl_off: int, target_draw_va: int) -> bytes:
    """
    Encodes the 14-instruction SHCH-compatible Chapter Number trampoline @ SHUI + 0x0040:
      - Reads raw_byte = *(u8*)0($s6) (save_slot[+0x0D] @ 0x0032585D + slot*32).
      - If raw_byte < 32 (Stock SC[0..7]): keeps $s0 = raw_byte >> 2 (0..7).
      - If raw_byte >= 32 (ShanaISOHandler SHCH extended SC[8..63], where raw_byte = ch_id + 24):
        sets $s0 = raw_byte - 24 (clamped to 0..63), so $s0 holds the exact 0-based SC.AFS slot index
        for Number, Subtitle, X-Advance, and Part Suffix draws!
    """
    tbl_va = (seg_vaddr + num_tbl_off) & 0xFFFFFFFF
    lo = tbl_va & 0xFFFF
    hi = ((tbl_va >> 16) + (1 if lo >= 0x8000 else 0)) & 0xFFFF
    insns = [
        (0x24 << 26) | (22 << 21) | (3 << 16)  | 0x0000,                        # 00: lbu   $v1, 0x0($s6)
        (0x0B << 26) | (3 << 21)  | (2 << 16)  | 32,                            # 01: sltiu $v0, $v1, 32
        (0x05 << 26) | (2 << 21)  | (0 << 16)  | 5,                             # 02: bne   $v0, $zero, +5 (-> insn 08)
        0x00000000,                                                             # 03: nop
        (0x09 << 26) | (3 << 21)  | (16 << 16) | ((-24) & 0xFFFF),              # 04: addiu $s0, $v1, -24
        (0x0B << 26) | (16 << 21) | (2 << 16)  | SLPS_MAX_CHAPTERS,             # 05: sltiu $v0, $s0, 64
        (0x05 << 26) | (2 << 21)  | (0 << 16)  | 1,                             # 06: bne   $v0, $zero, +1 (-> insn 08)
        0x00000000,                                                             # 07: nop (delay slot; if >=64, falls into 07b? wait: +1 from 06 lands on 08!)
    ]
    # Wait: let's make branch offsets 100% explicit with zero off-by-one!
    # In MIPS, branch target index = (branch_insn_idx + 1) + offset:
    #   From idx 2 (`bne`), target idx 9 -> offset = 9 - 3 = 6!
    #   From idx 6 (`bne`), target idx 9 -> offset = 9 - 7 = 2!
    insns = [
        (0x24 << 26) | (22 << 21) | (3 << 16)  | 0x0000,                        # 00: lbu   $v1, 0x0($s6)
        (0x0B << 26) | (3 << 21)  | (2 << 16)  | 32,                            # 01: sltiu $v0, $v1, 32
        (0x05 << 26) | (2 << 21)  | (0 << 16)  | 6,                             # 02: bne   $v0, $zero, -> idx 09
        0x00000000,                                                             # 03: nop
        (0x09 << 26) | (3 << 21)  | (16 << 16) | ((-24) & 0xFFFF),              # 04: addiu $s0, $v1, -24
        (0x0B << 26) | (16 << 21) | (2 << 16)  | SLPS_MAX_CHAPTERS,             # 05: sltiu $v0, $s0, 64
        (0x05 << 26) | (2 << 21)  | (0 << 16)  | 2,                             # 06: bne   $v0, $zero, -> idx 09
        0x00000000,                                                             # 07: nop
        (0x09 << 26) | (0 << 21)  | (16 << 16) | (SLPS_MAX_CHAPTERS - 1),       # 08: addiu $s0, $zero, 63 (blank clamp)
        (0x0C << 26) | (16 << 21) | (2 << 16)  | 0x003F,                        # 09: andi  $v0, $s0, 0x003F
        (0x00 << 26) | (2 << 16)  | (2 << 11)  | (1 << 6) | 0x00,               # 10: sll   $v0, $v0, 1
        (0x0F << 26) | (3 << 16)  | hi,                                         # 11: lui   $v1, hi
        (0x00 << 26) | (3 << 21)  | (2 << 16)  | (3 << 11) | 0x21,              # 12: addu  $v1, $v1, $v0
        (0x02 << 26) | ((target_draw_va >> 2) & 0x03FFFFFF),                    # 13: j     target_draw_va
        (0x25 << 26) | (3 << 21)  | (4 << 16)  | lo,                            # 14: lhu   $a0, lo($v1)
    ]
    return struct.pack(f"<{len(insns)}I", *insns)


def _build_shui_chapter_trampoline(seg_vaddr: int, table_rel_off: int, target_draw_va: int) -> bytes:
    """Encodes the 6-instruction Chapter Subtitle lookup trampoline @ SHUI + 0x0080 (uses $s0 set by TRAMP_CH_NUM)."""
    tbl_va = (seg_vaddr + table_rel_off) & 0xFFFFFFFF
    lo = tbl_va & 0xFFFF
    hi = ((tbl_va >> 16) + (1 if lo >= 0x8000 else 0)) & 0xFFFF
    insns = [
        (0x0C << 26) | (16 << 21) | (2 << 16) | 0x003F,                         # andi $v0, $s0, 0x003F
        (0x00 << 26) | (2 << 16)  | (2 << 11) | (1 << 6) | 0x00,                # sll  $v0, $v0, 1
        (0x0F << 26) | (3 << 16)  | hi,                                         # lui  $v1, hi
        (0x00 << 26) | (3 << 21)  | (2 << 16) | (3 << 11) | 0x21,               # addu $v1, $v1, $v0
        (0x02 << 26) | ((target_draw_va >> 2) & 0x03FFFFFF),                    # j    target_draw_va
        (0x25 << 26) | (3 << 21)  | (4 << 16) | lo,                             # lhu  $a0, lo($v1)
    ]
    return struct.pack("<6I", *insns)


def _build_shui_ch_suf_trampoline(seg_vaddr: int, suf_tbl_off: int, target_draw_va: int) -> bytes:
    """
    Encodes the 11-instruction Part Suffix trampoline @ SHUI + 0x00A0 (hooked from 0x001D1984):
      - If raw_byte < 32 (Stock SC[0..7]): keeps stock $a0 (188/189/190/512 from raw_byte & 3).
      - If raw_byte >= 32 (Extended SC[8..63]): loads $a0 = g_ChSufIds[$s0] (188/189/190/512 or custom Cut ID).
    """
    tbl_va = (seg_vaddr + suf_tbl_off) & 0xFFFFFFFF
    lo = tbl_va & 0xFFFF
    hi = ((tbl_va >> 16) + (1 if lo >= 0x8000 else 0)) & 0xFFFF
    # From idx 2 (`bne`), target idx 9 -> offset = 9 - 3 = 6!
    insns = [
        (0x24 << 26) | (22 << 21) | (2 << 16) | 0x0000,                         # 00: lbu   $v0, 0x0($s6)
        (0x0B << 26) | (2 << 21)  | (3 << 16) | 32,                             # 01: sltiu $v1, $v0, 32
        (0x05 << 26) | (3 << 21)  | (0 << 16) | 6,                              # 02: bne   $v1, $zero, -> idx 09
        0x00000000,                                                             # 03: nop
        (0x0C << 26) | (16 << 21) | (2 << 16) | 0x003F,                         # 04: andi  $v0, $s0, 0x003F
        (0x00 << 26) | (2 << 16)  | (2 << 11) | (1 << 6) | 0x00,                # 05: sll   $v0, $v0, 1
        (0x0F << 26) | (3 << 16)  | hi,                                         # 06: lui   $v1, hi
        (0x00 << 26) | (3 << 21)  | (2 << 16) | (3 << 11) | 0x21,               # 07: addu  $v1, $v1, $v0
        (0x25 << 26) | (3 << 21)  | (4 << 16) | lo,                             # 08: lhu   $a0, lo($v1)
        (0x02 << 26) | ((target_draw_va >> 2) & 0x03FFFFFF),                    # 09: j     target_draw_va
        0x00000000,                                                             # 10: nop
    ]
    return struct.pack(f"<{len(insns)}I", *insns)


def _patch_master_cut_cap_sites(data: bytearray, segs: list, new_cap: int):
    """Updates all 23 `slti reg, id, <cap>` bounds checks in 0x001B56F0..0x001B6818."""
    cap_u16 = max(PR_STOCK_MASTER_CUTS - 1, min(SLPS_MAX_MASTER_CUTS, int(new_cap))) & 0xFFFF
    for cap_va in SLPS_MASTER_CUT_CAP_SITES:
        fo = elf_vaddr_to_file(cap_va, segs)
        if fo is None:
            raise ValueError(f"Master cut cap instruction @ 0x{cap_va:08X} not found in SLPS.")
        w = (struct.unpack_from("<I", data, fo)[0] & 0xFFFF0000) | cap_u16
        struct.pack_into("<I", data, fo, w)


def _repoint_local_cut_tables_to_shui(data: bytearray, segs: list, seg_fo: int):
    """Copies stock PR 000 (57) & PR 001 (21) cut tables into SHUI +0x2000..+0x2BFF and repoints 0x001CC8F0 & 0x001DCA50."""
    for tkey, meta in SLPS_LOCAL_CUT_META.items():
        st_uv_va, st_sz_va, st_cnt = PR_SLPS_CUT_TABLES[tkey]
        fo_uv = elf_vaddr_to_file(st_uv_va, segs)
        fo_sz = elf_vaddr_to_file(st_sz_va, segs)
        if fo_uv is None or fo_sz is None:
            raise ValueError(f"Could not locate stock {tkey.upper()} cut tables in SLPS_255.99.")
        data[seg_fo + meta["shui_sz_off"] : seg_fo + meta["shui_sz_off"] + st_cnt * 8] = data[fo_sz : fo_sz + st_cnt * 8]
        data[seg_fo + meta["shui_uv_off"] : seg_fo + meta["shui_uv_off"] + st_cnt * 4] = data[fo_uv : fo_uv + st_cnt * 4]
        struct.pack_into("<H", data, seg_fo + meta["hdr_cnt_off"], st_cnt)

        patch_mips_lui_addiu(data, segs, *meta["uv_xref"], SLPS_UI_EXT_VADDR + meta["shui_uv_off"])
        patch_mips_lui_addiu(data, segs, *meta["size_xref"], SLPS_UI_EXT_VADDR + meta["shui_sz_off"])
        fo_cap = elf_vaddr_to_file(meta["cap_va"], segs)
        if fo_cap is not None:
            w_cap = (struct.unpack_from("<I", data, fo_cap)[0] & 0xFFFF0000) | (st_cnt & 0xFFFF)
            struct.pack_into("<I", data, fo_cap, w_cap)


def _install_shui_v3_chapter_trampolines(data: bytearray, segs: list, seg_va: int, seg_fo: int, seed_suf_table: bool):
    """Writes SHCH-compatible Chapter Number, Subtitle & Part-Suffix trampolines into SHUI and hooks 0x001D18F4/91C/984."""
    tramp_num = _build_shui_ch_num_trampoline(seg_va, SHUI_OFF_CH_NUM_IDS, SLPS_MASTER_DRAW_6670_VA)
    tramp_sub = _build_shui_chapter_trampoline(seg_va, SHUI_OFF_CH_SUB_IDS, SLPS_MASTER_DRAW_6670_VA)
    tramp_suf = _build_shui_ch_suf_trampoline(seg_va, SHUI_OFF_CH_SUF_IDS, SLPS_MASTER_DRAW_6670_VA)
    data[seg_fo + 0x0040 : seg_fo + 0x0100] = b"\x00" * 0xC0
    data[seg_fo + SHUI_OFF_TRAMP_CH_NUM : seg_fo + SHUI_OFF_TRAMP_CH_NUM + len(tramp_num)] = tramp_num
    data[seg_fo + SHUI_OFF_TRAMP_CH_SUB : seg_fo + SHUI_OFF_TRAMP_CH_SUB + len(tramp_sub)] = tramp_sub
    data[seg_fo + SHUI_OFF_TRAMP_CH_SUF : seg_fo + SHUI_OFF_TRAMP_CH_SUF + len(tramp_suf)] = tramp_suf

    if seed_suf_table:
        for ch in range(SLPS_MAX_CHAPTERS):
            struct.pack_into("<H", data, seg_fo + SHUI_OFF_CH_SUF_IDS + ch * 2, SLPS_MAX_MASTER_CUTS)

    fo_jal_num = elf_vaddr_to_file(SLPS_CH_NUM_JAL_VA, segs)
    fo_jal_sub = elf_vaddr_to_file(SLPS_CH_SUB_JAL_VA, segs)
    fo_jal_suf = elf_vaddr_to_file(SLPS_CH_SUF_JAL_VA, segs)
    fo_no_suf = elf_vaddr_to_file(SLPS_CH_NO_SUFFIX_IMM_VA, segs)
    if fo_jal_num is None or fo_jal_sub is None or fo_jal_suf is None or fo_no_suf is None:
        raise ValueError("Could not resolve Save/Load Chapter draw instructions (0x001D18F4..0x001D1984) in SLPS.")

    struct.pack_into("<I", data, fo_jal_num, 0x0C000000 | (((seg_va + SHUI_OFF_TRAMP_CH_NUM) >> 2) & 0x03FFFFFF))
    struct.pack_into("<I", data, fo_jal_sub, 0x0C000000 | (((seg_va + SHUI_OFF_TRAMP_CH_SUB) >> 2) & 0x03FFFFFF))
    struct.pack_into("<I", data, fo_jal_suf, 0x0C000000 | (((seg_va + SHUI_OFF_TRAMP_CH_SUF) >> 2) & 0x03FFFFFF))
    no_suf_w = (struct.unpack_from("<I", data, fo_no_suf)[0] & 0xFFFF0000) | (SLPS_MAX_MASTER_CUTS & 0xFFFF)
    struct.pack_into("<I", data, fo_no_suf, no_suf_w)


def _upgrade_shui_to_v3(data: bytearray, ext_tuple: tuple):
    """Upgrades an existing v1/v2 SHUI PT_LOAD segment to v3 (adds SHCH raw_byte>=32 decoding & per-chapter Part Suffix table)."""
    seg_va, seg_fo, seg_fsz, ver, cut_cnt, ch_cnt = ext_tuple
    need_local_init = (ver < 2 or seg_fsz < SHUI_SEG_SIZE)
    new_fo = seg_fo

    if seg_fsz < SHUI_SEG_SIZE:
        extra = SHUI_SEG_SIZE - seg_fsz
        e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
        e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
        shui_ph_pos = None
        for i in range(e_phnum):
            ph_pos = e_phoff + i * e_phentsize
            p_type, p_off, p_vaddr, _, p_filesz, _, _, _ = struct.unpack_from("<8I", data, ph_pos)
            if p_type == 1 and p_vaddr == seg_va and p_off == seg_fo:
                shui_ph_pos = ph_pos
                break
        if shui_ph_pos is None:
            raise ValueError("Could not locate SHUI Program Header for v3 upgrade.")

        if seg_fo + seg_fsz == len(data):
            data.extend(b"\x00" * extra)
        else:
            old_blob = bytes(data[seg_fo : seg_fo + seg_fsz]) + (b"\x00" * extra)
            if len(data) % 0x80:
                data.extend(b"\x00" * (0x80 - (len(data) % 0x80)))
            new_fo = len(data)
            data.extend(old_blob)
            struct.pack_into("<I", data, shui_ph_pos + 4, new_fo)
        struct.pack_into("<II", data, shui_ph_pos + 16, SHUI_SEG_SIZE, SHUI_SEG_SIZE)

    struct.pack_into("<H", data, new_fo + 4, SLPS_UI_EXT_VERSION)
    segs = parse_elf_load_segs(data)
    if need_local_init:
        _repoint_local_cut_tables_to_shui(data, segs, new_fo)
    if ver < 3:
        _install_shui_v3_chapter_trampolines(data, segs, seg_va, new_fo, seed_suf_table=True)


def ensure_ui_cuts_relocated(data: bytearray):
    """
    One-time hardware-safe PT_LOAD relocation (SHUI v3 @ 0x01E90000, RWX) expanding:
      - Master Cut Table from 352 -> 512 entries (preserving #351 as Blank Sentinel, new IDs 352..511)
      - PR 000 Cut Table from 57 -> 128 entries & PR 001 Cut Table from 21 -> 128 entries
      - Save/Load Chapter Subtitle, Number, Part-Suffix & X-Advance tables from 8 -> 64 SC.AFS chapters
        (automatically decoding ShanaISOHandler's SHCH `state = ch_id + 24` encoding for SC[8..63])
    """
    segs = parse_elf_load_segs(data)
    ext = find_ui_ext_header(data, segs)
    if ext is not None:
        if ext[3] < SLPS_UI_EXT_VERSION or ext[2] < SHUI_SEG_SIZE:
            _upgrade_shui_to_v3(data, ext)
        return get_slps_ui_ext_info(data)

    stock_uv_va, stock_sz_va, stock_cnt = PR_SLPS_CUT_TABLES["master"]
    fo_stock_uv = elf_vaddr_to_file(stock_uv_va, segs)
    fo_stock_sz = elf_vaddr_to_file(stock_sz_va, segs)
    fo_stock_adv = elf_vaddr_to_file(PR_SLPS_CH_SUB_WIDTHS_VA, segs)
    if fo_stock_uv is None or fo_stock_sz is None or fo_stock_adv is None:
        raise ValueError("Could not locate stock Master Cut or Chapter X-Advance tables in SLPS_255.99.")

    blob = bytearray(SHUI_SEG_SIZE)
    struct.pack_into(
        "<4s5H",
        blob,
        0x00,
        SLPS_UI_EXT_MAGIC,
        SLPS_UI_EXT_VERSION,
        PR_STOCK_MASTER_CUTS,
        PR_STOCK_CHAPTERS,
        PR_SLPS_CUT_TABLES["pr000"][2],
        PR_SLPS_CUT_TABLES["pr001"][2],
    )

    # 1. Seed 64-entry Chapter Subtitle ID, Chapter Number ID, Suffix ID & X-Advance tables
    for ch in range(SLPS_MAX_CHAPTERS):
        sub_id = (180 + ch) if ch < PR_STOCK_CHAPTERS else SLPS_MAX_MASTER_CUTS
        num_id = (191 + ch) if ch < PR_STOCK_CHAPTERS else SLPS_MAX_MASTER_CUTS
        struct.pack_into("<H", blob, SHUI_OFF_CH_SUB_IDS + ch * 2, sub_id)
        struct.pack_into("<H", blob, SHUI_OFF_CH_NUM_IDS + ch * 2, num_id)
        struct.pack_into("<H", blob, SHUI_OFF_CH_SUF_IDS + ch * 2, SLPS_MAX_MASTER_CUTS)
    blob[SHUI_OFF_CH_SUB_XADV : SHUI_OFF_CH_SUB_XADV + PR_STOCK_CHAPTERS * 2] = data[
        fo_stock_adv : fo_stock_adv + PR_STOCK_CHAPTERS * 2
    ]

    # 2. Seed per-cut owner PR_ID (0xFF = stock/unassigned) & chapter role tags
    blob[SHUI_OFF_CUT_OWNER_PR : SHUI_OFF_CUT_OWNER_PR + SLPS_MAX_MASTER_CUTS] = b"\xFF" * SLPS_MAX_MASTER_CUTS
    for ch in range(PR_STOCK_CHAPTERS):
        blob[SHUI_OFF_CUT_CHAP_TAG + 180 + ch] = 0x40 | ch
        blob[SHUI_OFF_CUT_CHAP_TAG + 191 + ch] = 0x80 | ch

    # 3. Copy all 352 stock Master SizeQuads (352 * 8 B) & UVs (352 * 4 B)
    blob[SHUI_OFF_MASTER_SIZES : SHUI_OFF_MASTER_SIZES + stock_cnt * 8] = data[
        fo_stock_sz : fo_stock_sz + stock_cnt * 8
    ]
    blob[SHUI_OFF_MASTER_UVS : SHUI_OFF_MASTER_UVS + stock_cnt * 4] = data[
        fo_stock_uv : fo_stock_uv + stock_cnt * 4
    ]

    # 4. Allocate dedicated RWX PT_LOAD (leaving PH[1] reserved for ShanaISOHandler SHCH) & cap SetupHeap
    new_segs = _allocate_slps_ext_pt_load(data, SLPS_UI_EXT_VADDR, blob, p_flags=7)
    ext_now = find_ui_ext_header(data, new_segs)
    _repoint_local_cut_tables_to_shui(data, new_segs, ext_now[1])
    _install_shui_v3_chapter_trampolines(data, new_segs, SLPS_UI_EXT_VADDR, ext_now[1], seed_suf_table=False)

    # 5. Repoint all 34 Master Cut LUI/ADDIU references (including +4 scr_w16 and +6 scr_h8)
    new_sz_base = SLPS_UI_EXT_VADDR + SHUI_OFF_MASTER_SIZES
    new_uv_base = SLPS_UI_EXT_VADDR + SHUI_OFF_MASTER_UVS
    for kind, delta, lui_va, addiu_va in SLPS_MASTER_CUT_XREFS:
        base_va = new_uv_base if kind == "UV" else new_sz_base
        patch_mips_lui_addiu(data, new_segs, lui_va, addiu_va, base_va + delta)

    patch_mips_lui_addiu(
        data,
        new_segs,
        SLPS_CH_XADV_LUI_VA,
        SLPS_CH_XADV_ADDIU_VA,
        SLPS_UI_EXT_VADDR + SHUI_OFF_CH_SUB_XADV,
    )
    _patch_master_cut_cap_sites(data, new_segs, PR_STOCK_MASTER_CUTS)
    return get_slps_ui_ext_info(data)


def describe_dynamic_master_cut_role(cut_id: int, ui_info: dict = None) -> str:
    """Describes stock (0..351) and dynamically appended (352..511) Master Cut roles."""
    if ui_info:
        tag = ui_info.get("cut_chap_tag", {}).get(cut_id, 0)
        if (tag & 0xC0) == 0x40:
            return f"Ch.{tag & 0x3F} Subtitle"
        if (tag & 0xC0) == 0x80:
            return f"Ch.{tag & 0x3F} Number"
        if cut_id >= PR_STOCK_MASTER_CUTS:
            owner_pr = ui_info.get("cut_owner_pr", {}).get(cut_id, 0xFF)
            if owner_pr != 0xFF:
                return f"PR {owner_pr:03d} Custom Cut #{cut_id}"
    return describe_master_cut_role(cut_id)


def read_slps_cut_entries(
    slps_bytes: bytes,
    table_key: str,
    id_lo: int = 0,
    id_hi: int = None,
    id_list: list = None,
):
    """Reads cut rectangles [{id, table, role, u, v, w, h, scr_w, scr_h}] from SLPS_255.99 or built-in stock tables."""
    if table_key not in PR_SLPS_CUT_TABLES:
        return []

    ui_info = get_slps_ui_ext_info(slps_bytes)
    if table_key == "master":
        uv_va, sz_va, total_cnt = ui_info["uv_va"], ui_info["sz_va"], ui_info["master_cut_count"]
    elif table_key == "pr000":
        uv_va, sz_va, total_cnt = ui_info["pr000_uv_va"], ui_info["pr000_sz_va"], ui_info["pr000_cut_count"]
    else:
        uv_va, sz_va, total_cnt = ui_info["pr001_uv_va"], ui_info["pr001_sz_va"], ui_info["pr001_cut_count"]

    if id_list is not None:
        target_ids = [cid for cid in id_list if 0 <= cid < total_cnt]
    else:
        if id_hi is None:
            id_hi = total_cnt - 1
        id_lo = max(0, min(id_lo, total_cnt - 1))
        id_hi = max(id_lo, min(id_hi, total_cnt - 1))
        target_ids = list(range(id_lo, id_hi + 1))

    if not slps_bytes:
        if table_key == "pr000":
            fb = PR_STOCK_CUTS_000
        elif table_key == "pr001":
            fb = PR_STOCK_CUTS_001
        else:
            fb = PR_STOCK_CUTS_MASTER
        out = []
        for cid in target_ids:
            if cid >= len(fb):
                continue
            item = fb[cid]
            u, v, w, h = item[0], item[1], item[2], item[3]
            sw = item[4] if len(item) > 4 else w
            sh = item[5] if len(item) > 5 else h
            role = describe_dynamic_master_cut_role(cid, ui_info) if table_key == "master" else f"Piece #{cid:02d}"
            out.append({
                "id": cid, "table": table_key, "role": role,
                "u": u, "v": v, "w": w, "h": h, "scr_w": sw, "scr_h": sh,
            })
        return out

    segs = ui_info["segs"] if ui_info else parse_elf_load_segs(slps_bytes)
    fo_uv = elf_vaddr_to_file(uv_va, segs)
    fo_sz = elf_vaddr_to_file(sz_va, segs)
    if fo_uv is None or fo_sz is None:
        return []

    out = []
    for cid in target_ids:
        u16_raw, v16_raw = struct.unpack_from("<2h", slps_bytes, fo_uv + cid * 4)
        tw16, th16, sw16, sh8 = struct.unpack_from("<4h", slps_bytes, fo_sz + cid * 8)
        u_px = u16_raw // 16
        v_px = v16_raw // 16
        w_px = tw16 // 16
        h_px = th16 // 16
        role = describe_dynamic_master_cut_role(cid, ui_info) if table_key == "master" else f"Piece #{cid:02d}"
        out.append({
            "id": cid, "table": table_key, "role": role,
            "u": u_px, "v": v_px, "w": w_px, "h": h_px,
            "scr_w": sw16 // 16, "scr_h": sh8 // 8,
        })
    return out


def write_slps_cut_entry(
    slps_bytes: bytearray,
    table_key: str,
    cut_id: int,
    u_px: int,
    v_px: int,
    w_px: int,
    h_px: int,
    sync_ch_sub_advance: bool = True,
):
    """
    Patches a cut rectangle (UV & SizeQuad) directly in SLPS_255.99 bytes.
    Dual-mirrors edits to IDs 0..350 into stock .data when SHUI is relocated, and syncs
    Part Suffix X-Advance (preserving the +8px gap) for both stock Ch.0..7 and custom Ch.8..63.
    Returns (synced_chapter_idx_or_None, synced_xadv_px_or_None).
    """
    if table_key not in PR_SLPS_CUT_TABLES:
        raise ValueError(f"Cut source '{table_key}' is a procedural grid, not a direct per-cell SLPS UV table.")
    if table_key == "master" and cut_id == 351:
        raise ValueError("Master Cut #351 is reserved as the hardware Blank Sentinel (0x0). Use '+ Append Cut' for new IDs (#352+).")
    if w_px <= 0 or h_px <= 0:
        raise ValueError("Cut Width and Height must be positive integers.")

    ui_info = get_slps_ui_ext_info(slps_bytes)
    segs = ui_info["segs"]
    if table_key == "master":
        uv_va, sz_va, total_cnt = ui_info["uv_va"], ui_info["sz_va"], ui_info["master_cut_count"]
    elif table_key == "pr000":
        uv_va, sz_va, total_cnt = ui_info["pr000_uv_va"], ui_info["pr000_sz_va"], ui_info["pr000_cut_count"]
    else:
        uv_va, sz_va, total_cnt = ui_info["pr001_uv_va"], ui_info["pr001_sz_va"], ui_info["pr001_cut_count"]

    if not (0 <= cut_id < total_cnt):
        raise ValueError(f"Cut ID {cut_id} out of range (0..{total_cnt - 1}).")

    fo_uv = elf_vaddr_to_file(uv_va + cut_id * 4, segs)
    fo_sz = elf_vaddr_to_file(sz_va + cut_id * 8, segs)
    if fo_uv is None or fo_sz is None:
        raise ValueError("Cut table virtual address not found in SLPS loaded segments.")

    old_tw16, old_th16, old_sw16, old_sh8 = struct.unpack_from("<4h", slps_bytes, fo_sz)
    old_w_px = old_tw16 // 16
    new_tw16 = int(w_px * 16)
    new_th16 = int(h_px * 16)
    new_sw16 = new_tw16 if (old_sw16 == old_tw16 or old_sw16 <= 0) else old_sw16
    new_sh8 = int(h_px * 8) if (old_sh8 * 2 == old_th16 or old_sh8 <= 0) else old_sh8

    uv_packed = struct.pack("<2h", int(u_px * 16), int(v_px * 16))
    sz_packed = struct.pack("<4h", new_tw16, new_th16, new_sw16, new_sh8)
    slps_bytes[fo_uv : fo_uv + 4] = uv_packed
    slps_bytes[fo_sz : fo_sz + 8] = sz_packed

    # Dual-mirror stock IDs into original .data tables so direct-offset callers (e.g. Master #122/#208, PR 001 #1/#2) stay synced
    stock_uv_va, stock_sz_va, stock_cap = PR_SLPS_CUT_TABLES[table_key]
    if ui_info and ui_info["relocated"] and 0 <= cut_id < stock_cap:
        fo_st_uv = elf_vaddr_to_file(stock_uv_va + cut_id * 4, segs)
        fo_st_sz = elf_vaddr_to_file(stock_sz_va + cut_id * 8, segs)
        if fo_st_uv is not None and fo_st_sz is not None:
            slps_bytes[fo_st_uv : fo_st_uv + 4] = uv_packed
            slps_bytes[fo_st_sz : fo_st_sz + 8] = sz_packed

    synced_ch = None
    synced_adv_px = None
    if sync_ch_sub_advance and table_key == "master" and ui_info:
        ch_match = None
        for ch_i, sub_cid in enumerate(ui_info["ch_sub_ids"]):
            if sub_cid == cut_id:
                ch_match = ch_i
                break
        if ch_match is None and 180 <= cut_id <= 187:
            ch_match = cut_id - 180

        if ch_match is not None:
            cur_adv_list = ui_info["ch_sub_xadv_px"]
            old_adv_px = cur_adv_list[ch_match] if ch_match < len(cur_adv_list) else (old_w_px + PR_DEFAULT_CH_SUFFIX_GAP)
            gap_px = (old_adv_px - old_w_px) if (old_w_px > 0 and 0 <= (old_adv_px - old_w_px) <= 64) else PR_DEFAULT_CH_SUFFIX_GAP
            new_adv_px = max(0, int(w_px + gap_px))
            new_adv_16 = min(0xFFFF, new_adv_px * 16)

            if ui_info["relocated"]:
                struct.pack_into("<H", slps_bytes, ui_info["seg_fo"] + SHUI_OFF_CH_SUB_XADV + ch_match * 2, new_adv_16)
            if ch_match < PR_STOCK_CHAPTERS:
                fo_adv = elf_vaddr_to_file(PR_SLPS_CH_SUB_WIDTHS_VA + ch_match * 2, segs)
                if fo_adv is not None:
                    struct.pack_into("<H", slps_bytes, fo_adv, new_adv_16)
            synced_ch = ch_match
            synced_adv_px = new_adv_px

    return synced_ch, synced_adv_px


def append_slps_master_cut_entry(
    slps_bytes: bytearray,
    u_px: int,
    v_px: int,
    w_px: int,
    h_px: int,
    owner_pr_id: int = 0xFF,
    chap_tag: int = 0,
) -> int:
    """
    Appends one new Master Cut rectangle (#352..#511) into the SHUI PT_LOAD segment,
    bumps master_cut_count and all 23 `slti` cap sites, and returns new_cut_id.
    """
    if w_px <= 0 or h_px <= 0:
        raise ValueError("New cutout Width and Height must be positive integers.")
    ui_info = ensure_ui_cuts_relocated(slps_bytes)
    cur_cnt = ui_info["master_cut_count"]
    if cur_cnt >= SLPS_MAX_MASTER_CUTS:
        raise ValueError(f"Reached maximum Master Cutout capacity ({SLPS_MAX_MASTER_CUTS} entries).")

    new_cid = cur_cnt
    seg_fo = ui_info["seg_fo"]
    segs = ui_info["segs"]

    struct.pack_into("<2h", slps_bytes, seg_fo + SHUI_OFF_MASTER_UVS + new_cid * 4, int(u_px * 16), int(v_px * 16))
    struct.pack_into(
        "<4h",
        slps_bytes,
        seg_fo + SHUI_OFF_MASTER_SIZES + new_cid * 8,
        int(w_px * 16),
        int(h_px * 16),
        int(w_px * 16),
        int(h_px * 8),
    )
    slps_bytes[seg_fo + SHUI_OFF_CUT_OWNER_PR + new_cid] = int(owner_pr_id) & 0xFF
    slps_bytes[seg_fo + SHUI_OFF_CUT_CHAP_TAG + new_cid] = int(chap_tag) & 0xFF

    new_cnt = new_cid + 1
    struct.pack_into("<H", slps_bytes, seg_fo + 6, new_cnt)
    _patch_master_cut_cap_sites(slps_bytes, segs, new_cnt)
    return new_cid


def append_slps_local_cut_entry(
    slps_bytes: bytearray,
    table_key: str,
    u_px: int,
    v_px: int,
    w_px: int,
    h_px: int,
) -> int:
    """
    Appends one new local cutout into PR 000 (up to 128) or PR 001 (up to 128) inside SHUI v2,
    updates the renderer's `slti`/`sltiu` cap instruction (0x001CC964 or 0x001DCB5C), and returns new_cut_id.
    """
    if table_key not in SLPS_LOCAL_CUT_META:
        raise ValueError(f"Unsupported local cut table: {table_key}")
    if w_px <= 0 or h_px <= 0:
        raise ValueError("New cutout Width and Height must be positive integers.")

    ui_info = ensure_ui_cuts_relocated(slps_bytes)
    meta = SLPS_LOCAL_CUT_META[table_key]
    cur_cnt = ui_info["pr000_cut_count"] if table_key == "pr000" else ui_info["pr001_cut_count"]
    if cur_cnt >= SLPS_MAX_LOCAL_CUTS:
        raise ValueError(f"Reached maximum {table_key.upper()} cutout capacity ({SLPS_MAX_LOCAL_CUTS} entries).")

    new_cid = cur_cnt
    seg_fo = ui_info["seg_fo"]
    segs = ui_info["segs"]

    struct.pack_into("<2h", slps_bytes, seg_fo + meta["shui_uv_off"] + new_cid * 4, int(u_px * 16), int(v_px * 16))
    struct.pack_into(
        "<4h",
        slps_bytes,
        seg_fo + meta["shui_sz_off"] + new_cid * 8,
        int(w_px * 16),
        int(h_px * 16),
        int(w_px * 16),
        int(h_px * 8),
    )

    new_cnt = new_cid + 1
    struct.pack_into("<H", slps_bytes, seg_fo + meta["hdr_cnt_off"], new_cnt)
    fo_cap = elf_vaddr_to_file(meta["cap_va"], segs)
    if fo_cap is None:
        raise ValueError(f"Could not locate {table_key.upper()} cap site @ 0x{meta['cap_va']:08X}.")
    w_cap = (struct.unpack_from("<I", slps_bytes, fo_cap)[0] & 0xFFFF0000) | (new_cnt & 0xFFFF)
    struct.pack_into("<I", slps_bytes, fo_cap, w_cap)
    return new_cid


def append_slps_chapter_cutouts(
    slps_bytes: bytearray,
    sub_box: tuple = None,
    num_box: tuple = None,
    suffix_gap_px: int = PR_DEFAULT_CH_SUFFIX_GAP,
    chapter_idx: int = None,
    suffix_cut_id: int = SLPS_MAX_MASTER_CUTS,
    reuse_sub_cut_id: int = None,
    reuse_num_cut_id: int = None,
) -> dict:
    """
    Registers an extended SC.AFS Chapter slot (SC[8..63], matching ShanaISOHandler SHCH state 32..87):
      - Allocates new Master Cutouts (or reuses an existing Master Cut ID, e.g. sharing one "Chapter 10" Number cut
        across Chapter 10's 3 .SC files!)
      - Stores Subtitle Cut ID, Number Cut ID, Part Suffix Cut ID (512=None, 188=Part 1, 189=Part 2, 190=Part 3),
        and Part-Suffix X-Advance in SHUI v3.
    """
    ui_info = ensure_ui_cuts_relocated(slps_bytes)
    cur_ch_cnt = ui_info["chapter_count"]
    target_ch = cur_ch_cnt if chapter_idx is None else int(chapter_idx)
    if not (PR_STOCK_CHAPTERS <= target_ch < SLPS_MAX_CHAPTERS):
        raise ValueError(f"Extended SC.AFS slot must be between {PR_STOCK_CHAPTERS} and {SLPS_MAX_CHAPTERS - 1} (got {target_ch}).")

    needed_new = (0 if reuse_sub_cut_id is not None else 1) + (0 if reuse_num_cut_id is not None else 1)
    if ui_info["master_cut_count"] + needed_new > SLPS_MAX_MASTER_CUTS:
        raise ValueError(f"Need {needed_new} free Master Cut slot(s) (at {ui_info['master_cut_count']}/{SLPS_MAX_MASTER_CUTS}).")

    if reuse_sub_cut_id is not None:
        sub_cid = int(reuse_sub_cut_id)
        if not (0 <= sub_cid < ui_info["master_cut_count"]):
            raise ValueError(f"Reused Subtitle Cut ID #{sub_cid} is out of range (0..{ui_info['master_cut_count'] - 1}).")
        ex_sub = read_slps_cut_entries(slps_bytes, "master", id_list=[sub_cid])
        sw = ex_sub[0]["w"] if ex_sub else 124
    else:
        su, sv, sw, sh = [int(v) for v in sub_box]
        sub_cid = append_slps_master_cut_entry(slps_bytes, su, sv, sw, sh, owner_pr_id=16, chap_tag=(0x40 | target_ch))

    ui_mid = get_slps_ui_ext_info(slps_bytes)
    if reuse_num_cut_id is not None:
        num_cid = int(reuse_num_cut_id)
        if not (0 <= num_cid < ui_mid["master_cut_count"]):
            raise ValueError(f"Reused Number Cut ID #{num_cid} is out of range (0..{ui_mid['master_cut_count'] - 1}).")
    else:
        nu, nv, nw, nh = [int(v) for v in num_box]
        num_cid = append_slps_master_cut_entry(slps_bytes, nu, nv, nw, nh, owner_pr_id=16, chap_tag=(0x80 | target_ch))

    suf_cid = int(suffix_cut_id)
    ui_after = get_slps_ui_ext_info(slps_bytes)
    seg_fo = ui_after["seg_fo"]
    xadv_px = max(0, int(sw) + int(suffix_gap_px))
    struct.pack_into("<H", slps_bytes, seg_fo + SHUI_OFF_CH_SUB_IDS + target_ch * 2, sub_cid)
    struct.pack_into("<H", slps_bytes, seg_fo + SHUI_OFF_CH_NUM_IDS + target_ch * 2, num_cid)
    struct.pack_into("<H", slps_bytes, seg_fo + SHUI_OFF_CH_SUF_IDS + target_ch * 2, suf_cid)
    struct.pack_into("<H", slps_bytes, seg_fo + SHUI_OFF_CH_SUB_XADV + target_ch * 2, min(0xFFFF, xadv_px * 16))

    new_ch_cnt = max(cur_ch_cnt, target_ch + 1)
    struct.pack_into("<H", slps_bytes, seg_fo + 8, new_ch_cnt)
    return {
        "chapter_idx": target_ch,
        "sc_one_based": target_ch + 1,
        "shch_state_byte": target_ch + 24,
        "chapter_count": new_ch_cnt,
        "sub_cut_id": sub_cid,
        "num_cut_id": num_cid,
        "suf_cut_id": suf_cid,
        "xadv_px": xadv_px,
        "master_cut_count": ui_after["master_cut_count"],
    }

def decode_pr_palette_rgba(pal_bytes: bytes, bpp: int):
    """Decodes a 4bpp (16-color linear) or 8bpp (256-color PS2-swizzled) CLUT into RGBA tuples."""
    colors = []
    if bpp == 8:
        padded = pal_bytes.ljust(1024, b"\x00")
        for i in range(256):
            swiz_i = swizzle_index(i)
            r, g, b, a = struct.unpack_from("<BBBB", padded, swiz_i * 4)
            colors.append((r, g, b, min(255, round((a / 128.0) * 255.0))))
    else:
        padded = pal_bytes.ljust(64, b"\x00")
        for i in range(16):
            r, g, b, a = struct.unpack_from("<BBBB", padded, i * 4)
            colors.append((r, g, b, min(255, round((a / 128.0) * 255.0))))
    return colors


def encode_pr_palette_bytes(rgba_colors: list, bpp: int) -> bytes:
    """Encodes RGBA tuples back into a 0x100-byte (4bpp) or 0x400-byte (8bpp swizzled) PR.BIN CLUT slot."""
    if bpp == 8:
        buf = bytearray(0x400)
        for i in range(min(256, len(rgba_colors))):
            r, g, b, a = rgba_colors[i]
            ps2_a = min(128, round((a / 255.0) * 128.0))
            swiz_i = swizzle_index(i)
            struct.pack_into("<BBBB", buf, swiz_i * 4, r, g, b, ps2_a)
        return bytes(buf)
    else:
        buf = bytearray(0x100)
        for i in range(min(16, len(rgba_colors))):
            r, g, b, a = rgba_colors[i]
            ps2_a = min(128, round((a / 255.0) * 128.0))
            struct.pack_into("<BBBB", buf, i * 4, r, g, b, ps2_a)
        return bytes(buf)


def render_pr_rgba_image(raw_pixels: bytes, pal_bytes: bytes, width: int, bpp: int) -> Image.Image:
    """Fast LUT-based RGBA decoder for 4bpp and 8bpp PR.BIN pixel buffers."""
    palette = decode_pr_palette_rgba(pal_bytes, bpp)
    pal_lut = [bytes(c) for c in palette]
    if bpp == 8:
        height = len(raw_pixels) // width
        if height <= 0:
            raise ValueError(f"Pixel buffer ({len(raw_pixels)} B) is smaller than 1 row at width {width}.")
        trimmed = raw_pixels[: width * height]
        rgba_buf = b"".join(pal_lut[b] for b in trimmed)
        return Image.frombytes("RGBA", (width, height), rgba_buf)
    else:
        total_px = len(raw_pixels) * 2
        height = total_px // width
        if height <= 0:
            raise ValueError(f"4bpp buffer ({total_px} px) is smaller than 1 row at width {width}.")
        pair_lut = [pal_lut[b & 0x0F] + pal_lut[b >> 4] for b in range(256)]
        full_rgba = b"".join(pair_lut[b] for b in raw_pixels)
        return Image.frombytes("RGBA", (width, height), full_rgba[: width * height * 4])


def quantize_rgba_to_pr_raw(
    img: Image.Image,
    pal_bytes: bytes,
    bpp: int,
    rebuild_palette: bool = False,
):
    """
    Fast dict-cached RGBA -> 4bpp/8bpp indexed pixel encoder.
    If rebuild_palette=True, builds a fresh 16/256-color palette directly from the PNG.
    Returns (raw_pixel_bytes, new_pal_slot_bytes_or_None, used_color_count).
    """
    rgba_img = img.convert("RGBA")
    width, height = rgba_img.size
    if bpp == 4 and (width % 2) != 0:
        raise ValueError(f"4bpp PR.BIN graphics require an even pixel width (got {width}).")

    flat_pixels = list(rgba_img.getdata())
    max_colors = 256 if bpp == 8 else 16
    new_pal_slot = None

    if rebuild_palette:
        # Reserve index 0 for transparent if any transparent pixels exist
        has_trans = any(px[3] < 10 for px in flat_pixels)
        unique = []
        seen = set()
        if has_trans:
            unique.append((0, 0, 0, 0))
            seen.add((0, 0, 0, 0))
        for r, g, b, a in flat_pixels:
            px = (0, 0, 0, 0) if a < 10 else (r, g, b, a)
            if px not in seen:
                seen.add(px)
                unique.append(px)
        if len(unique) > max_colors:
            # Quantize cleanly via Pillow adaptive/MEDIANCUT when exceeding 16/256 colors
            q_rgb = rgba_img.quantize(colors=max_colors, method=Image.Quantize.FASTOCTREE)
            q_rgba = q_rgb.convert("RGBA")
            flat_pixels = list(q_rgba.getdata())
            unique = []
            seen = set()
            if has_trans:
                unique.append((0, 0, 0, 0))
                seen.add((0, 0, 0, 0))
            for r, g, b, a in flat_pixels:
                px = (0, 0, 0, 0) if a < 10 else (r, g, b, a)
                if px not in seen and len(unique) < max_colors:
                    seen.add(px)
                    unique.append(px)
        allowed_colors = list(unique)
        while len(allowed_colors) < max_colors:
            allowed_colors.append((0, 0, 0, 0))
        new_pal_slot = encode_pr_palette_bytes(allowed_colors, bpp)
    else:
        allowed_colors = decode_pr_palette_rgba(pal_bytes, bpp)

    # Prefer index 0 if transparent, else lowest-alpha entry
    transparent_idx = 0
    if allowed_colors[0][3] > 0:
        min_alpha = 256
        for idx, ac in enumerate(allowed_colors):
            if ac[3] < min_alpha:
                min_alpha = ac[3]
                transparent_idx = idx

    # Pre-seed exact matches (preferring lowest index for deterministic round-trip)
    color_cache = {}
    for idx in range(len(allowed_colors) - 1, -1, -1):
        color_cache[allowed_colors[idx]] = idx

    indexed = bytearray(len(flat_pixels))
    for i, px in enumerate(flat_pixels):
        hit = color_cache.get(px)
        if hit is not None:
            indexed[i] = hit
            continue
        pr, pg, pb, pa = px
        if pa < 10:
            color_cache[px] = transparent_idx
            indexed[i] = transparent_idx
            continue
        best_dist = 1 << 60
        best_idx = 0
        for idx, (acr, acg, acb, aca) in enumerate(allowed_colors):
            da = (pa - aca) * 5
            dist = (pr - acr) ** 2 + (pg - acg) ** 2 + (pb - acb) ** 2 + da * da
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        color_cache[px] = best_idx
        indexed[i] = best_idx

    used_count = len(set(indexed))
    if bpp == 8:
        raw_bytes = bytes(indexed)
    else:
        raw_out = bytearray((len(indexed) + 1) // 2)
        pos = 0
        for i in range(0, len(indexed), 2):
            idx1 = indexed[i]
            idx2 = indexed[i + 1] if (i + 1 < len(indexed)) else 0
            raw_out[pos] = ((idx2 & 0x0F) << 4) | (idx1 & 0x0F)
            pos += 1
        raw_bytes = bytes(raw_out)
    return raw_bytes, new_pal_slot, used_count


def build_pr_lzss_block_bytes(
    raw_chunks: list,
    orig_raw_chunks: list = None,
    orig_comp_slots: list = None,
) -> tuple:
    """
    Packs 1..N uncompressed sub-chunk byte buffers into a Vridge PR.BIN multi-file LZSS block.
    Preserves untouched sub-chunks byte-for-byte and compresses modified chunks in parallel.
    """
    num_files = len(raw_chunks)
    if num_files <= 0:
        raise ValueError("Block must contain at least 1 chunk.")

    table_raw_len = 4 + (num_files + 1) * 4
    first_off = (table_raw_len + 15) & ~15
    cur_off = first_off
    rel_offsets = []
    payloads = bytearray(b"\x00" * (first_off - table_raw_len))

    slot_payloads = [None] * num_files
    dirty_indices = []
    dirty_inputs = []

    for i, chunk_raw in enumerate(raw_chunks):
        if (
            orig_raw_chunks is not None
            and orig_comp_slots is not None
            and i < len(orig_raw_chunks)
            and i < len(orig_comp_slots)
            and chunk_raw == orig_raw_chunks[i]
            and len(orig_comp_slots[i]) >= 6
            and (len(orig_comp_slots[i]) % 16) == 0
        ):
            slot_payloads[i] = orig_comp_slots[i]
        else:
            dirty_indices.append(i)
            dirty_inputs.append(chunk_raw)

    if dirty_inputs:
        dirty_compressed = parallel_compress_vridge_chunks(dirty_inputs)
        for idx_i, comp in zip(dirty_indices, dirty_compressed):
            chunk_raw = raw_chunks[idx_i]
            slot_pay = struct.pack("<I", len(chunk_raw)) + comp
            pad16 = (16 - (len(slot_pay) % 16)) % 16
            if pad16:
                slot_pay += b"\x00" * pad16
            slot_payloads[idx_i] = slot_pay

    for slot_pay in slot_payloads:
        rel_offsets.append(cur_off)
        payloads.extend(slot_pay)
        cur_off += len(slot_pay)
    rel_offsets.append(cur_off)

    hdr = bytearray(struct.pack("<I", num_files))
    for off in rel_offsets:
        hdr.extend(struct.pack("<I", off))
    full_unpadded = bytes(hdr + payloads)
    aligned_sz = (len(full_unpadded) + 0x7FF) & ~0x7FF
    return full_unpadded, aligned_sz


def build_export_only_procedural_cuts(
    base_cuts: list,
    sheet_w: int,
    sheet_h: int,
) -> tuple:
    """
    Generates export-only procedural guide boxes for runtime UV-stepped 0-9 digit strips
    (digits 3-9 on PR 000, and digits 1-9 on PR 022 & PR 040) that have no dedicated static SLPS rows.

    These are NEVER shown on the in-app image viewer; they are strictly appended when exporting
    GIMP guide files (_GUIDES.png / _PATHS.svg / _cuts.json), returning (extra_cuts, descriptions).
    """
    by_key = {(c.get("table"), c.get("id")): c for c in base_cuts}
    extra_cuts = []
    notes = []

    # 1. PR 000 (Save/Load Text): Piece #43 ('0' at 356,60 12x20), #44 ('1'), #45 ('2') -> runtime steps digits 3..9 (+12px)
    c_pr0_d0 = by_key.get(("pr000", 43))
    if c_pr0_d0 and c_pr0_d0["w"] > 0 and c_pr0_d0["h"] > 0:
        u0, v0, bw, bh = c_pr0_d0["u"], c_pr0_d0["v"], c_pr0_d0["w"], c_pr0_d0["h"]
        step_x = 12
        added = 0
        for d in range(3, 10):
            du = u0 + d * step_x
            if du + bw <= sheet_w and v0 + bh <= sheet_h:
                extra_cuts.append({
                    "id": f"43_d{d}",
                    "guide_tag": str(d),
                    "table": "pr000_stepped",
                    "role": f"Runtime Digit '{d}' (stepped from Piece #43)",
                    "u": du, "v": v0, "w": bw, "h": bh,
                    "scr_w": bw, "scr_h": bh,
                    "procedural": True,
                })
                added += 1
        if added:
            notes.append(f"Digits 3–9 ({added} cells × {bw}x{bh} px stepped from Piece #43 at Y={v0})")

    # 2. PR 022 (Menu UI 2): Master #171 ('0' at 0,344 12x20) -> runtime steps digits 1..9 (+12px via 0x001B6540)
    c_m171 = by_key.get(("master", 171))
    if c_m171 and c_m171["w"] > 0 and c_m171["h"] > 0:
        u0, v0, bw, bh = c_m171["u"], c_m171["v"], c_m171["w"], c_m171["h"]
        step_x = 12
        added = 0
        for d in range(1, 10):
            du = u0 + d * step_x
            if du + bw <= sheet_w and v0 + bh <= sheet_h:
                extra_cuts.append({
                    "id": f"171_d{d}",
                    "guide_tag": str(d),
                    "table": "master_stepped",
                    "role": f"Runtime Save/Load Digit '{d}' (stepped from Master #171)",
                    "u": du, "v": v0, "w": bw, "h": bh,
                    "scr_w": bw, "scr_h": bh,
                    "procedural": True,
                })
                added += 1
        if added:
            notes.append(f"Digits 1–9 ({added} cells × {bw}x{bh} px stepped from Master #171 at Y={v0})")

    # 3. PR 040 (Battle UI): Master #270 ('0' large 32x40 at 0,120) & Master #324 ('0' small 12x12 at 168,360)
    c_m270 = by_key.get(("master", 270))
    if c_m270 and c_m270["w"] > 0 and c_m270["h"] > 0:
        u0, v0, bw, bh = c_m270["u"], c_m270["v"], c_m270["w"], c_m270["h"]
        step_x = 32
        added = 0
        for d in range(1, 10):
            du = u0 + d * step_x
            if du + bw <= sheet_w and v0 + bh <= sheet_h:
                extra_cuts.append({
                    "id": f"270_d{d}",
                    "guide_tag": f"d{d}",
                    "table": "master_stepped",
                    "role": f"Runtime Battle Large Digit '{d}' (stepped from Master #270)",
                    "u": du, "v": v0, "w": bw, "h": bh,
                    "scr_w": bw, "scr_h": bh,
                    "procedural": True,
                })
                added += 1
        if added:
            notes.append(f"Large Battle Digits 1–9 ({added} cells × {bw}x{bh} px stepped from Master #270)")

    c_m324 = by_key.get(("master", 324))
    if c_m324 and c_m324["w"] > 0 and c_m324["h"] > 0:
        u0, v0, bw, bh = c_m324["u"], c_m324["v"], c_m324["w"], c_m324["h"]
        step_x = 12
        added = 0
        for d in range(1, 10):
            du = u0 + d * step_x
            if du + bw <= sheet_w and v0 + bh <= sheet_h:
                extra_cuts.append({
                    "id": f"324_d{d}",
                    "guide_tag": str(d),
                    "table": "master_stepped",
                    "role": f"Runtime Battle Small Digit '{d}' (stepped from Master #324)",
                    "u": du, "v": v0, "w": bw, "h": bh,
                    "scr_w": bw, "scr_h": bh,
                    "procedural": True,
                })
                added += 1
        if added:
            notes.append(f"Small Battle Digits 1–9 ({added} cells × {bw}x{bh} px stepped from Master #324)")

    return extra_cuts, notes


def _draw_dashed_rect_rgba(draw, x0: int, y0: int, x1: int, y1: int, color: tuple, dash: int = 3, gap: int = 2):
    """Draws a crisp 1px dashed rectangle on a PIL RGBA overlay for runtime-stepped guide cells."""
    step = max(2, dash + gap)
    for x in range(x0, x1 + 1, step):
        xe = min(x1, x + dash - 1)
        draw.line([(x, y0), (xe, y0)], fill=color, width=1)
        draw.line([(x, y1), (xe, y1)], fill=color, width=1)
    for y in range(y0, y1 + 1, step):
        ye = min(y1, y + dash - 1)
        draw.line([(x0, y), (x0, ye)], fill=color, width=1)
        draw.line([(x1, y), (x1, ye)], fill=color, width=1)


def build_gimp_cutout_guides(width: int, height: int, cuts: list, chunk_h: int = 0):
    """
    Generates:
      1) Transparent RGBA overlay Image (_GUIDES.png) with 1px color-coded cut boxes
         (solid for static SLPS table cuts, dashed gold-amber for runtime-stepped cells),
         chunk seams, and compact ID tags.
      2) Vector SVG string (_PATHS.svg) importable as GIMP Paths/Guides.
    """
    from PIL import ImageDraw, ImageFont

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    try:
        font = ImageFont.load_default()
    except Exception:
        font = None

    # Draw horizontal chunk seams if multi-chunk
    if chunk_h and 0 < chunk_h < height:
        for sy in range(chunk_h, height, chunk_h):
            for sx in range(0, width, 8):
                draw.line([(sx, sy), (min(width - 1, sx + 4), sy)], fill=(255, 90, 90, 210), width=1)

    palette_cycle = [
        (0, 240, 255, 235),
        (255, 210, 0, 235),
        (80, 255, 120, 235),
        (255, 105, 220, 235),
        (255, 145, 50, 235),
        (150, 175, 255, 235),
    ]
    proc_col = (255, 196, 75, 230)

    svg_lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
    ]
    if chunk_h and 0 < chunk_h < height:
        for sy in range(chunk_h, height, chunk_h):
            svg_lines.append(
                f'  <line id="ChunkSeam_Y{sy}" x1="0" y1="{sy}" x2="{width}" y2="{sy}" '
                f'stroke="#ff5a5a" stroke-width="1" stroke-dasharray="4,4"/>'
            )

    for idx, c in enumerate(cuts):
        u, v, w, h = c["u"], c["v"], c["w"], c["h"]
        if w <= 0 or h <= 0:
            continue
        is_proc = bool(c.get("procedural"))
        col = proc_col if is_proc else palette_cycle[idx % len(palette_cycle)]
        x0 = max(0, min(width - 1, u))
        y0 = max(0, min(height - 1, v))
        x1 = max(0, min(width - 1, u + w - 1))
        y1 = max(0, min(height - 1, v + h - 1))

        if is_proc:
            _draw_dashed_rect_rgba(draw, x0, y0, x1, y1, col, dash=3, gap=2)
        else:
            draw.rectangle([x0, y0, x1, y1], outline=col, width=1)

        tag = str(c.get("guide_tag") or f"#{c['id']}")
        tw_est = len(tag) * 6 + 2
        if x0 + tw_est <= min(width, x1 + 1) and y0 + 10 <= min(height, y1 + 1):
            draw.rectangle([x0, y0, x0 + tw_est, y0 + 10], fill=(15, 15, 20, 185))
            draw.text((x0 + 1, y0), tag, fill=col, font=font)
        elif not is_proc and x0 + tw_est <= width and y0 + 10 <= height:
            draw.rectangle([x0, y0, x0 + tw_est, y0 + 10], fill=(15, 15, 20, 195))
            draw.text((x0 + 1, y0), tag, fill=col, font=font)

        raw_id = c["id"]
        id_slug = f"{raw_id:03d}" if isinstance(raw_id, int) else re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw_id))
        safe_role = re.sub(r"[^A-Za-z0-9_.-]+", "_", c.get("role", f"Cut_{id_slug}"))
        hex_col = f"#{col[0]:02x}{col[1]:02x}{col[2]:02x}"
        dash_attr = ' stroke-dasharray="3,2"' if is_proc else ""
        prefix = "Stepped" if is_proc else "Cut"
        svg_lines.append(
            f'  <rect id="{prefix}_{id_slug}_{safe_role}" x="{u}" y="{v}" width="{w}" height="{h}" '
            f'fill="none" stroke="{hex_col}" stroke-width="1"{dash_attr}/>'
        )

    svg_lines.append("</svg>\n")
    return overlay, "\n".join(svg_lines)


# ==========================================
# MAIN ULTIMATE STUDIO GUI
# ==========================================

class VridgeUltimateStudio(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana Texture Studio")
        self.geometry("1080x845")
        self.minsize(1000, 760)

        try:
            import ctypes
            myappid = 'shana.graphics'
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        except Exception:
            pass

        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mea.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        self._bg_busy = False
        self._pending_pr_load = False
        self.protocol("WM_DELETE_WINDOW", self._on_app_close)

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        # Bottom Background Thread Status & Progress Bar
        status_frame = tk.Frame(self, bd=1, relief="sunken", padx=8, pady=3, bg="#f2f4f8")
        status_frame.pack(fill=tk.X, side=tk.BOTTOM)
        self.lbl_bg_status = tk.Label(
            status_frame, text="Ready (Threaded Worker + Multi-Core Chunk Pool Active)",
            anchor="w", bg="#f2f4f8", fg="#253550", font=("Segoe UI", 8),
        )
        self.lbl_bg_status.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.prg_bg = ttk.Progressbar(status_frame, mode="indeterminate", length=180)
        self.prg_bg.pack(side=tk.RIGHT, padx=(8, 0))

        self.tab_pr = ttk.Frame(self.notebook)
        self.tab_bg = ttk.Frame(self.notebook)
        self.tab_chr = ttk.Frame(self.notebook)
        self.tab_font = ttk.Frame(self.notebook)
        self.tab_pt = ttk.Frame(self.notebook)

        self.notebook.add(self.tab_pr, text="PR.bin UI Graphics")
        self.notebook.add(self.tab_bg, text="Backgrounds (BK.AFS)")
        self.notebook.add(self.tab_chr, text="Characters (SP/BU)")
        self.notebook.add(self.tab_font, text="LT.bin Font (2bpp)")
        self.notebook.add(self.tab_pt, text="PT.AFS Graphics")

        self.init_pr_tab()
        self.init_bg_tab()
        self.init_chr_tab()
        self.init_font_tab()
        self.init_pt_tab()

    def _on_app_close(self):
        shutdown_lzss_pool()
        self.destroy()

    def run_bg_task(
        self,
        status_msg: str,
        worker_fn,
        on_success,
        error_title: str = "Operation Error",
        is_pr_preview: bool = False,
    ):
        """Runs CPU/IO-heavy work on a background thread and marshals completion back onto the Tkinter main thread."""
        if self._bg_busy:
            if is_pr_preview:
                self._pending_pr_load = True
                return
            messagebox.showinfo("Busy", "A background compression/extraction task is currently running.\nPlease wait for it to finish.")
            return

        self._bg_busy = True
        t_start = time.perf_counter()
        res_q = queue.Queue()

        try:
            self.config(cursor="watch")
        except Exception:
            pass
        self.lbl_bg_status.config(text=f"Working: {status_msg}...", fg="#8a3b00")
        self.prg_bg.start(12)

        def _worker():
            try:
                out = worker_fn()
                res_q.put(("ok", out, time.perf_counter() - t_start))
            except Exception as exc:
                res_q.put(("err", exc, time.perf_counter() - t_start))

        threading.Thread(target=_worker, daemon=True).start()

        def _poll():
            try:
                kind, payload, elapsed = res_q.get_nowait()
            except queue.Empty:
                dt = time.perf_counter() - t_start
                self.lbl_bg_status.config(text=f"Working: {status_msg}... ({dt:.1f}s)", fg="#8a3b00")
                self.after(30, _poll)
                return

            self.prg_bg.stop()
            try:
                self.config(cursor="")
            except Exception:
                pass
            self._bg_busy = False

            if kind == "ok":
                self.lbl_bg_status.config(text=f"Ready — {status_msg} completed in {elapsed:.2f}s", fg="#1f5c2e")
                try:
                    on_success(payload)
                except Exception as cb_exc:
                    messagebox.showerror(error_title, str(cb_exc))
            else:
                self.lbl_bg_status.config(text=f"Failed after {elapsed:.2f}s: {payload}", fg="firebrick")
                if isinstance(payload, _TitledError):
                    messagebox.showerror(payload.title, payload.message)
                else:
                    messagebox.showerror(error_title, str(payload))

            if self._pending_pr_load and not self._bg_busy:
                self._pending_pr_load = False
                self.load_pr_data()

        self.after(25, _poll)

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

    def _prompt_afs_inject_dialog(
        self,
        afs: AFSArchive,
        selected_idx,
        new_bytes: bytes,
        default_ext=".obj",
        extra_notes=None,
        slps_append_checkbox=None,
        block_replace_reason=None,
    ):
        """
        Reusable confirmation modal for injecting built .obj bytes into a loaded AFS archive:
          - Replace selected AFS slot
          - Append as a new file at the end of the AFS
          - Export as a standalone .obj file
          - Cancel
        Returns (action, append_filename, slps_register_bool).
        """
        afs_name = os.path.basename(afs.path)
        new_sz = len(new_bytes)
        new_secs = (new_sz + 2047) // 2048
        next_idx = len(afs.entries)
        suggested_name = afs.suggest_next_filename(default_ext)
        can_replace = (
            block_replace_reason is None
            and selected_idx is not None
            and 0 <= selected_idx < len(afs.entries)
        )

        default_choice = "replace" if can_replace else "append"
        result = {"action": "cancel", "name": suggested_name, "slps_reg": False}

        dlg = tk.Toplevel(self)
        dlg.title(f"Save to {afs_name}")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(False, False)

        container = tk.Frame(dlg, padx=14, pady=12)
        container.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            container,
            text=f"Archive: {afs_name}  ({len(afs.entries)} files)  |  Built size: {new_sz:,} B ({new_secs} sectors)",
            font=("Segoe UI", 9, "bold"),
            fg="navy",
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))

        choice_var = tk.StringVar(value=default_choice)

        if can_replace:
            ent = afs.entries[selected_idx]
            old_sz = ent["size"]
            old_secs = (old_sz + 2047) // 2048
            sec_delta = new_secs - old_secs
            sec_note = f", sectors {old_secs}->{new_secs}" if sec_delta != 0 else ""
            tk.Radiobutton(
                container,
                text=(
                    f"Replace slot [{selected_idx:03d}] {ent['name']}  "
                    f"({old_sz:,} B -> {new_sz:,} B, {new_sz - old_sz:+,} B{sec_note})"
                ),
                variable=choice_var,
                value="replace",
                anchor="w",
            ).pack(fill=tk.X, pady=2)
        elif block_replace_reason:
            tk.Label(
                container,
                text=f"Replace disabled for selected slot: {block_replace_reason}",
                fg="firebrick",
                anchor="w",
            ).pack(fill=tk.X, pady=2)

        tk.Radiobutton(
            container,
            text=f"Append as new file at end of AFS (New Slot [{next_idx:03d}])",
            variable=choice_var,
            value="append",
            anchor="w",
        ).pack(fill=tk.X, pady=(6, 2))

        name_row = tk.Frame(container, padx=22)
        name_row.pack(fill=tk.X, pady=(0, 4))
        tk.Label(name_row, text="New Filename:").pack(side=tk.LEFT, padx=(0, 6))
        ent_name = tk.Entry(name_row, width=28)
        ent_name.insert(0, suggested_name)
        ent_name.pack(side=tk.LEFT)
        if not afs.has_dir:
            tk.Label(name_row, text="(headerless AFS: index only)", fg="gray45").pack(side=tk.LEFT, padx=(6, 0))

        slps_reg_var = tk.BooleanVar(value=bool(slps_append_checkbox and slps_append_checkbox.get("default", False)))
        chk_slps_reg = None
        if slps_append_checkbox:
            chk_slps_reg = tk.Checkbutton(
                container,
                text=slps_append_checkbox["label"],
                variable=slps_reg_var,
                padx=22,
                anchor="w",
            )
            chk_slps_reg.pack(fill=tk.X, pady=(0, 4))

        tk.Radiobutton(
            container,
            text="Export as a standalone .obj file instead...",
            variable=choice_var,
            value="export",
            anchor="w",
        ).pack(fill=tk.X, pady=(2, 6))

        notes = []
        if not os.path.exists(afs.path + ".bak"):
            notes.append("• A one-time .bak backup will be created before modifying the AFS.")
        if extra_notes:
            notes.extend(extra_notes)
        if notes:
            tk.Label(
                container,
                text="\n".join(notes),
                fg="gray35",
                justify=tk.LEFT,
                anchor="w",
                wraplength=540,
            ).pack(fill=tk.X, pady=(4, 8))

        def update_field_states(*_):
            is_app = choice_var.get() == "append"
            ent_name.config(state=tk.NORMAL if (is_app and afs.has_dir) else tk.DISABLED)
            if chk_slps_reg is not None:
                en = is_app and slps_append_checkbox.get("enabled", True)
                chk_slps_reg.config(state=tk.NORMAL if en else tk.DISABLED)

        choice_var.trace_add("write", update_field_states)
        update_field_states()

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
            result["slps_reg"] = bool(slps_reg_var.get()) if act == "append" else False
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
        self.wait_window(dlg)
        return result["action"], result["name"], result["slps_reg"]

    # ------------------------------------------
    # TAB 1: PR.BIN UI GRAPHICS (STITCHED BLOCKS, MULTI-PALETTE SELECTOR, CUTOUT GUIDES & EXPANSION)
    # ------------------------------------------
    def init_pr_tab(self):
        self.current_pixels = None
        self.current_raw_chunks = []
        self.current_palette = None
        self.current_image = None
        self.bin_path = ""
        self.pr_slps_path = ""
        self.pr_slps_bytes = None
        self.scanned_blocks = []
        self.scanned_files = []     # active list bound to self.cbo_offsets
        self.pr_palettes = []       # list of dicts: {"pal_id", "offset", "bpp", "shared_count"}
        self.active_used_pals = []  # palettes used by currently selected graphic
        self.current_cuts = []
        self.selected_cut_idx = -1
        self.map_file = "pr_palette_map.json"

        self.PALETTE_BASE = PR_STOCK_PALETTE_BASE
        self.PALETTE_STRIDE = 0x100
        self.hardcoded_palettes = [
            (f"0x{PR_STOCK_PALETTE_BASE + rel:06x}", f"{bpp}bpp")
            for _, rel, bpp in PR_PALETTE_SPECS
        ]

        # --- STEP 1: FILE SELECTION, SLPS LINK & GRAPHIC SELECTOR ---
        top_frame = tk.LabelFrame(
            self.tab_pr,
            text="1. PR.BIN Archive & Optional SLPS_255.99 Link (Auto-Specs, Multi-Palette Selector & Block Expansion)",
            padx=8, pady=6,
        )
        top_frame.pack(fill=tk.X, padx=10, pady=(5, 3))

        r0 = tk.Frame(top_frame)
        r0.pack(fill=tk.X, pady=2)
        tk.Button(r0, text="Select PR.BIN...", command=self.select_pr_bin, bg="lightblue", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(0, 5))
        self.lbl_bin = tk.Label(r0, text="No PR.BIN selected", width=28, anchor="w", fg="gray30")
        self.lbl_bin.pack(side=tk.LEFT, padx=(0, 8))

        tk.Button(r0, text="Link SLPS_255.99 (Opt)...", command=self.select_pr_slps, bg="lightsteelblue").pack(side=tk.LEFT, padx=2)
        tk.Button(r0, text="Unlink", command=self.clear_pr_slps).pack(side=tk.LEFT, padx=2)
        tk.Button(r0, text="SLPS Info", command=self.show_slps_inspector_dialog, bg="lightyellow").pack(side=tk.LEFT, padx=(2, 6))
        self.lbl_pr_slps = tk.Label(r0, text="SLPS not linked (using built-in specs)", anchor="w", fg="gray40")
        self.lbl_pr_slps.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Button(r0, text="Rescan PR.BIN", command=self.scan_pr_archive, bg="thistle").pack(side=tk.RIGHT, padx=4)

        r1 = tk.Frame(top_frame)
        r1.pack(fill=tk.X, pady=3)
        tk.Label(r1, text="Mode:").pack(side=tk.LEFT)
        self.cbo_pr_mode = ttk.Combobox(
            r1, state="readonly", width=23,
            values=["Stitched Blocks (60 PR_IDs)", "Raw Sub-Chunks (120)"],
        )
        self.cbo_pr_mode.current(0)
        self.cbo_pr_mode.pack(side=tk.LEFT, padx=(4, 8))
        self.cbo_pr_mode.bind("<<ComboboxSelected>>", lambda e: self._populate_pr_dropdown(auto_load=True))

        tk.Label(r1, text="Graphic:").pack(side=tk.LEFT)
        self.cbo_offsets = ttk.Combobox(r1, state="readonly", width=68)
        self.cbo_offsets.pack(side=tk.LEFT, padx=5, fill=tk.X, expand=True)
        self.cbo_offsets.bind("<<ComboboxSelected>>", self.on_graphic_select)
        tk.Button(r1, text="Load Graphic", command=self.load_pr_data, bg="lightblue").pack(side=tk.RIGHT, padx=4)

        # Dynamic Multi-Palette Bar (automatically shown when the selected graphic uses 2+ palettes!)
        self.frm_used_pals = tk.Frame(top_frame, bg="#eef3fb", bd=1, relief="groove", padx=6, pady=3)
        self.lbl_used_pals = tk.Label(
            self.frm_used_pals, text="Sheet Palettes (2):",
            bg="#eef3fb", fg="#1a3c7c", font=("Segoe UI", 9, "bold"),
        )
        self.lbl_used_pals.pack(side=tk.LEFT, padx=(0, 5))

        self.cbo_used_palettes = ttk.Combobox(self.frm_used_pals, state="readonly", width=34)
        self.cbo_used_palettes.pack(side=tk.LEFT, padx=2)
        self.cbo_used_palettes.bind("<<ComboboxSelected>>", self.on_used_palette_select)

        tk.Button(
            self.frm_used_pals, text="< Prev", width=6,
            command=lambda: self._step_used_palette(-1),
        ).pack(side=tk.LEFT, padx=(6, 2))
        tk.Button(
            self.frm_used_pals, text="Next >", width=6,
            command=lambda: self._step_used_palette(1),
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_used_pal_note = tk.Label(
            self.frm_used_pals,
            text="Select which of this graphic's palettes to preview, export, or quantize against.",
            bg="#eef3fb", fg="#384860", anchor="w",
        )
        self.lbl_used_pal_note.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.r2_frame = tk.Frame(top_frame)
        self.r2_frame.pack(fill=tk.X, pady=2)
        r2 = self.r2_frame
        tk.Label(r2, text="Offset:").pack(side=tk.LEFT)
        self.lbl_gfx_off = tk.Label(r2, text="0x0", fg="blue", width=9, anchor="w")
        self.lbl_gfx_off.pack(side=tk.LEFT)

        tk.Label(r2, text="| Slot:").pack(side=tk.LEFT, padx=(2, 2))
        self.lbl_max_size = tk.Label(r2, text="0 B", fg="firebrick", width=24, anchor="w")
        self.lbl_max_size.pack(side=tk.LEFT)

        tk.Label(r2, text="| All Palettes:").pack(side=tk.LEFT, padx=(4, 2))
        self.cbo_palettes = ttk.Combobox(r2, state="readonly", width=24)
        self.cbo_palettes.pack(side=tk.LEFT, padx=2)
        self._refresh_pr_palette_combobox()
        self.cbo_palettes.bind("<<ComboboxSelected>>", self.on_palette_select)

        tk.Label(r2, text="| BPP:").pack(side=tk.LEFT, padx=(6, 2))
        self.cbo_bpp = ttk.Combobox(r2, values=["8bpp (256 Colors)", "4bpp (16 Colors)"], state="readonly", width=16)
        self.cbo_bpp.set("4bpp (16 Colors)")
        self.cbo_bpp.pack(side=tk.LEFT, padx=2)
        self.cbo_bpp.bind("<<ComboboxSelected>>", lambda e: self.render_pr_image())

        tk.Label(r2, text="| Width:").pack(side=tk.LEFT, padx=(6, 2))
        self.ent_width = tk.Entry(r2, width=6)
        self.ent_width.insert(0, "256")
        self.ent_width.pack(side=tk.LEFT, padx=2)
        self.ent_width.bind("<Return>", lambda e: self.render_pr_image())

        tk.Button(r2, text="Render", command=self.render_pr_image, bg="lightgreen").pack(side=tk.LEFT, padx=5)
        tk.Button(r2, text="Save Override", command=self.save_pr_mapping, bg="gold").pack(side=tk.RIGHT, padx=4)

        # --- STEP 2: CUTOUT OVERLAYS, ZOOM & LIVE SLPS CUT EDITOR ---
        mid_frame = tk.LabelFrame(
            self.tab_pr,
            text="2. UI Cutout Guides, Zoom & SLPS_255.99 Cut-Box Editor",
            padx=8, pady=5,
        )
        mid_frame.pack(fill=tk.X, padx=10, pady=3)

        mr0 = tk.Frame(mid_frame)
        mr0.pack(fill=tk.X, pady=2)
        self.var_show_pr_cuts = tk.BooleanVar(value=True)
        tk.Checkbutton(mr0, text="Show Cut Boxes", variable=self.var_show_pr_cuts, command=self._redraw_pr_canvas).pack(side=tk.LEFT)
        self.var_show_pr_seams = tk.BooleanVar(value=True)
        tk.Checkbutton(mr0, text="Chunk Seams", variable=self.var_show_pr_seams, command=self._redraw_pr_canvas).pack(side=tk.LEFT, padx=(6, 8))

        tk.Label(mr0, text="Cut Table:").pack(side=tk.LEFT)
        self.cbo_cut_source = ttk.Combobox(
            mr0, state="readonly", width=44,
            values=[p[0] for p in PR_CUT_SOURCE_PRESETS],
        )
        self.cbo_cut_source.current(0)
        self.cbo_cut_source.pack(side=tk.LEFT, padx=4)
        self.cbo_cut_source.bind("<<ComboboxSelected>>", lambda e: self._reload_active_cuts())

        tk.Label(mr0, text="IDs:").pack(side=tk.LEFT, padx=(4, 2))
        self.spin_cut_lo = tk.Spinbox(mr0, from_=0, to=351, width=4, command=self._on_custom_cut_range_change)
        self.spin_cut_lo.delete(0, tk.END); self.spin_cut_lo.insert(0, "180")
        self.spin_cut_lo.pack(side=tk.LEFT)
        self.spin_cut_lo.bind("<Return>", lambda e: self._on_custom_cut_range_change())
        tk.Label(mr0, text="..").pack(side=tk.LEFT)
        self.spin_cut_hi = tk.Spinbox(mr0, from_=0, to=351, width=4, command=self._on_custom_cut_range_change)
        self.spin_cut_hi.delete(0, tk.END); self.spin_cut_hi.insert(0, "198")
        self.spin_cut_hi.pack(side=tk.LEFT)
        self.spin_cut_hi.bind("<Return>", lambda e: self._on_custom_cut_range_change())

        tk.Label(mr0, text="| Zoom:").pack(side=tk.LEFT, padx=(10, 2))
        self.cbo_pr_zoom = ttk.Combobox(mr0, state="readonly", width=7, values=["1x", "2x", "3x", "4x"])
        self.cbo_pr_zoom.current(0)
        self.cbo_pr_zoom.pack(side=tk.LEFT, padx=2)
        self.cbo_pr_zoom.bind("<<ComboboxSelected>>", lambda e: self._redraw_pr_canvas())

        self.lbl_pr_cursor = tk.Label(mr0, text="X: ---, Y: ---", width=16, anchor="e", fg="navy", font=("Consolas", 9))
        self.lbl_pr_cursor.pack(side=tk.RIGHT, padx=4)

        mr1 = tk.Frame(mid_frame)
        mr1.pack(fill=tk.X, pady=2)
        tk.Label(mr1, text="Cut Piece:").pack(side=tk.LEFT)
        self.cbo_cut_piece = ttk.Combobox(mr1, state="readonly", width=36)
        self.cbo_cut_piece.pack(side=tk.LEFT, padx=4)
        self.cbo_cut_piece.bind("<<ComboboxSelected>>", self._on_cut_piece_selected)

        self.ent_cut_coords = {}
        for key, lbl in [("u", "U:"), ("v", "V:"), ("w", "W:"), ("h", "H:")]:
            tk.Label(mr1, text=lbl).pack(side=tk.LEFT, padx=(5, 1))
            ent = tk.Entry(mr1, width=5)
            ent.insert(0, "0")
            ent.pack(side=tk.LEFT)
            ent.bind("<Return>", lambda e: self._preview_edited_cut_box())
            self.ent_cut_coords[key] = ent

        tk.Button(mr1, text="Preview", command=self._preview_edited_cut_box).pack(side=tk.LEFT, padx=(4, 2))
        tk.Button(mr1, text="Write Cut", command=self.write_current_cut_to_slps, bg="khaki").pack(side=tk.LEFT, padx=2)
        tk.Button(mr1, text="+ Append Cut", command=self.append_custom_cut_to_slps, bg="lightgreen").pack(side=tk.LEFT, padx=2)
        tk.Button(mr1, text="+ Add Chapter", command=self.add_new_chapter_cutouts_dialog, bg="plum1").pack(side=tk.LEFT, padx=2)

        self.var_sync_ch_adv = tk.BooleanVar(value=True)
        tk.Checkbutton(
            mr1, text="Sync Ch.Sub X-Adv",
            variable=self.var_sync_ch_adv,
        ).pack(side=tk.RIGHT, padx=3)

        # --- SCROLLABLE PREVIEW CANVAS ---
        canvas_frame = tk.Frame(self.tab_pr, bd=1, relief="sunken")
        canvas_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=3)
        canvas_frame.rowconfigure(0, weight=1)
        canvas_frame.columnconfigure(0, weight=1)

        self.pr_canvas = tk.Canvas(canvas_frame, bg="#26262b", cursor="cross", highlightthickness=0)
        v_bar = tk.Scrollbar(canvas_frame, orient=tk.VERTICAL, command=self.pr_canvas.yview)
        h_bar = tk.Scrollbar(canvas_frame, orient=tk.HORIZONTAL, command=self.pr_canvas.xview)
        self.pr_canvas.configure(yscrollcommand=v_bar.set, xscrollcommand=h_bar.set)

        self.pr_canvas.grid(row=0, column=0, sticky="nsew")
        v_bar.grid(row=0, column=1, sticky="ns")
        h_bar.grid(row=1, column=0, sticky="ew")

        self.pr_canvas.bind("<Motion>", self._on_pr_canvas_motion)
        self.pr_canvas.bind("<Button-1>", self._on_pr_canvas_click)
        self.pr_canvas.bind("<MouseWheel>", self._on_pr_canvas_wheel)

        # --- STEP 3: EXPORT (+ GIMP CUTOUT GUIDES) & SMART INJECT / EXPAND ---
        bot_frame = tk.LabelFrame(
            self.tab_pr,
            text="3. Export Sheet / GIMP Cutout Guides & Smart Inject / Dynamic PR.BIN Expansion",
            padx=8, pady=6,
        )
        bot_frame.pack(fill=tk.X, padx=10, pady=(2, 6))

        br0 = tk.Frame(bot_frame)
        br0.pack(fill=tk.X)

        tk.Button(
            br0, text="1. Export RGBA PNG", command=self.export_pr_png,
            bg="lightblue", font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=4)

        self.var_export_gimp_guides = tk.BooleanVar(value=True)
        tk.Checkbutton(
            br0,
            text="Also export GIMP Guide Overlay (_GUIDES.png + _PATHS.svg)",
            variable=self.var_export_gimp_guides,
        ).pack(side=tk.LEFT, padx=(2, 14))

        tk.Button(
            br0, text="2. Import PNG & Auto-Quantize / Inject",
            command=self.import_and_inject_pr, bg="lightcoral", fg="white", font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.LEFT, padx=6)

        self.var_update_pr_pal = tk.BooleanVar(value=False)
        tk.Checkbutton(
            br0,
            text="Rebuild Palette from PNG (Unshared CLUTs only)",
            variable=self.var_update_pr_pal,
        ).pack(side=tk.LEFT, padx=6)

        self.lbl_export_guide_note = tk.Label(
            bot_frame,
            text="",
            anchor="w",
            fg="#6b4400",
            bg="#fff8e1",
            padx=6,
            pady=2,
            font=("Segoe UI", 8),
        )

    def _refresh_pr_palette_combobox(self):
        if self.pr_palettes:
            vals = [
                f"Pal {p['pal_id']:03d}: 0x{p['offset']:06X} ({p['bpp']}bpp)"
                for p in self.pr_palettes
            ]
        else:
            vals = [
                f"Pal {pid:03d}: 0x{PR_STOCK_PALETTE_BASE + rel:06X} ({bpp}bpp)"
                for pid, rel, bpp in PR_PALETTE_SPECS
            ]
        self.palette_display_list = vals
        self.cbo_palettes["values"] = vals
        if vals and self.cbo_palettes.current() == -1:
            self.cbo_palettes.current(0)

    def _select_palette_in_all_cbo(self, target_pal_offset: int) -> bool:
        """Selects target_pal_offset in self.cbo_palettes; returns True if matched a standard palette."""
        matched = False
        if self.pr_palettes:
            for i, p in enumerate(self.pr_palettes):
                if p["offset"] == target_pal_offset:
                    self.cbo_palettes.current(i)
                    matched = True
                    break
        else:
            for i, (_, rel, _) in enumerate(PR_PALETTE_SPECS):
                if self.PALETTE_BASE + rel == target_pal_offset:
                    self.cbo_palettes.current(i)
                    matched = True
                    break
        if not matched:
            self.cbo_palettes.set(f"0x{target_pal_offset:06X} - Custom")
        return matched

    def _sync_used_palettes_bar(self, rec: dict, active_pal_offset: int):
        """Shows and populates the Sheet Palettes dropdown when a graphic uses 2+ palettes; hides it otherwise."""
        used_pals = rec.get("used_pals") or []
        self.active_used_pals = list(used_pals)

        if len(used_pals) <= 1:
            if self.frm_used_pals.winfo_ismapped():
                self.frm_used_pals.pack_forget()
            return

        n_pals = len(used_pals)
        self.lbl_used_pals.config(text=f"Sheet Palettes ({n_pals}):")
        items = []
        sel_idx = -1
        for i, p in enumerate(used_pals):
            if p.get("pal_id") is not None:
                items.append(f"[{i + 1}/{n_pals}] Pal {p['pal_id']:03d}: 0x{p['offset']:06X} ({p['bpp']}bpp)")
            else:
                items.append(f"[{i + 1}/{n_pals}] Custom: 0x{p['offset']:06X} ({p['bpp']}bpp)")
            if p["offset"] == active_pal_offset and sel_idx == -1:
                sel_idx = i

        self.cbo_used_palettes["values"] = items
        if sel_idx != -1:
            self.cbo_used_palettes.current(sel_idx)
        else:
            self.cbo_used_palettes.set(f"(Override: 0x{active_pal_offset:06X})")

        hex_summary = ", ".join(f"0x{p['offset']:X}" for p in used_pals)
        self.lbl_used_pal_note.config(
            text=f"Uses {n_pals} palettes ({hex_summary}) — pick any to preview, export, or quantize."
        )
        if not self.frm_used_pals.winfo_ismapped():
            self.frm_used_pals.pack(fill=tk.X, pady=(1, 3), before=self.r2_frame)

    def on_used_palette_select(self, event=None):
        """Triggered when user picks one of a multi-palette graphic's palettes."""
        u_idx = self.cbo_used_palettes.current()
        if u_idx == -1 or u_idx >= len(self.active_used_pals):
            return
        chosen = self.active_used_pals[u_idx]
        self._select_palette_in_all_cbo(chosen["offset"])
        self.cbo_bpp.set("8bpp (256 Colors)" if chosen["bpp"] == 8 else "4bpp (16 Colors)")

        cbo_idx = self.cbo_offsets.current()
        if self.scanned_files and 0 <= cbo_idx < len(self.scanned_files):
            self.scanned_files[cbo_idx]["pal_offset"] = chosen["offset"]
            if chosen.get("pal_id") is not None:
                self.scanned_files[cbo_idx]["pal_id"] = chosen["pal_id"]

        if self.current_pixels:
            self.render_pr_image()

    def _step_used_palette(self, delta: int):
        """Cycles backward/forward through the graphic's multi-palette dropdown."""
        n = len(self.active_used_pals)
        if n <= 1:
            return
        cur = self.cbo_used_palettes.current()
        nxt = (0 if cur == -1 else (cur + delta) % n)
        self.cbo_used_palettes.current(nxt)
        self.on_used_palette_select()

    def _parse_selected_palette_offset(self) -> tuple:
        """Returns (pal_offset_int, pal_id_or_None)."""
        idx = self.cbo_palettes.current()
        if idx != -1:
            if self.pr_palettes and idx < len(self.pr_palettes):
                p = self.pr_palettes[idx]
                return p["offset"], p["pal_id"]
            if idx < len(PR_PALETTE_SPECS):
                pid, rel, _ = PR_PALETTE_SPECS[idx]
                return self.PALETTE_BASE + rel, pid
        raw_txt = self.cbo_palettes.get()
        m = re.search(r"0x[0-9a-fA-F]+", raw_txt)
        if m:
            return int(m.group(0), 16), None
        raise ValueError(f"Invalid palette selection: {raw_txt}")

    def _current_pr_selection_state(self):
        """Returns (cur_pr_id, cur_pal_offset) for preserving Tab 1 selection across rescans."""
        if self.scanned_files and hasattr(self, "cbo_offsets"):
            c_idx = self.cbo_offsets.current()
            if 0 <= c_idx < len(self.scanned_files):
                rec = self.scanned_files[c_idx]
                return rec.get("pr_id"), rec.get("pal_offset")
        return None, None

    def _apply_shared_slps_bytes(
        self,
        path: str,
        raw: bytes,
        refresh_pr_view: bool = False,
        auto_load_pr: bool = False,
    ):
        """Synchronizes SLPS_255.99 path, in-memory bytes, and status labels across all SLPS-aware tabs."""
        raw_bytes = bytes(raw)
        offsets, heap_cap, _ = read_slps_pr_offsets(raw_bytes)
        self.pr_slps_path = path
        self.pr_slps_bytes = raw_bytes
        cap_str = f"0x{heap_cap:X}" if heap_cap is not None else "?"
        ui_ext = get_slps_ui_ext_info(raw_bytes)
        ui_tag = (
            f" | SHUI: {ui_ext['master_cut_count']} cuts, {ui_ext['chapter_count']} ch"
            if ui_ext["relocated"]
            else f" | Stock: {ui_ext['master_cut_count']} cuts, {ui_ext['chapter_count']} ch"
        )
        if hasattr(self, "lbl_pr_slps"):
            self.lbl_pr_slps.config(
                text=f"Linked {os.path.basename(path)} (Heap={cap_str}, Pal0=0x{offsets[61]:X}{ui_tag})",
                fg="darkgreen",
            )
        if hasattr(self, "spin_cut_lo") and hasattr(self, "spin_cut_hi"):
            max_cid = max(351, ui_ext["master_cut_count"] - 1)
            self.spin_cut_lo.config(to=max_cid)
            self.spin_cut_hi.config(to=max_cid)
            if hasattr(self, "cbo_cut_source"):
                cvals = list(self.cbo_cut_source["values"])
                c_idx = self._custom_master_preset_index()
                if 0 <= c_idx < len(cvals):
                    cur_sel = self.cbo_cut_source.current()
                    cvals[c_idx] = f"Master Cut Table (Custom Range 0..{max_cid})"
                    self.cbo_cut_source["values"] = cvals
                    if cur_sel != -1:
                        self.cbo_cut_source.current(cur_sel)

        # Carry over to Tab 3 (Characters SP/BU)
        if hasattr(self, "ent_slps_path"):
            if self.ent_slps_path.get().strip() != path:
                self.ent_slps_path.delete(0, tk.END)
                self.ent_slps_path.insert(0, path)
            try:
                self._refresh_slps_status(raw_bytes)
            except Exception:
                pass

        if refresh_pr_view:
            cur_pid, cur_poff = self._current_pr_selection_state()
            if self.bin_path and os.path.exists(self.bin_path):
                self.scan_pr_archive(quiet=True, populate=False)
                self._populate_pr_dropdown(
                    auto_load=auto_load_pr,
                    preserve_pr_id=cur_pid,
                    preserve_pal_offset=cur_poff,
                )
                if not auto_load_pr:
                    self._reload_active_cuts(redraw=True)
            else:
                self._reload_active_cuts(redraw=True)

    def _load_pr_slps_from_path(
        self,
        path: str,
        quiet: bool = False,
        refresh_pr_view: bool = False,
        auto_load_pr: bool = False,
    ) -> bool:
        try:
            with open(path, "rb") as f:
                raw = f.read()
            self._apply_shared_slps_bytes(
                path,
                raw,
                refresh_pr_view=refresh_pr_view,
                auto_load_pr=auto_load_pr,
            )
            return True
        except Exception as e:
            if not quiet:
                messagebox.showerror("SLPS Link Error", f"Could not parse SLPS_255.99:\n{e}")
            return False

    def select_pr_bin(self):
        path = filedialog.askopenfilename(title="Select PR.BIN", filetypes=[("BIN Files", "*.BIN *.bin"), ("All Files", "*.*")])
        if not path:
            return
        self.bin_path = path
        self.lbl_bin.config(text=f"{os.path.basename(path)} ({format_file_size(os.path.getsize(path))})", fg="darkgreen")
        if not self.pr_slps_bytes and hasattr(self, "ent_slps_path"):
            cand_slps = self.ent_slps_path.get().strip()
            if cand_slps and os.path.exists(cand_slps):
                self._load_pr_slps_from_path(cand_slps, quiet=True)
        self.scan_pr_archive(quiet=True)

    def select_pr_slps(self):
        path = filedialog.askopenfilename(title="Select SLPS_255.99", filetypes=[("PS2 Executable", "SLPS_*.* *.*")])
        if not path:
            return
        self._load_pr_slps_from_path(path, quiet=False, refresh_pr_view=True, auto_load_pr=True)

    def clear_pr_slps(self):
        self.pr_slps_path = ""
        self.pr_slps_bytes = None
        if hasattr(self, "lbl_pr_slps"):
            self.lbl_pr_slps.config(text="SLPS not linked (using built-in specs)", fg="gray40")
        if hasattr(self, "ent_slps_path"):
            self.ent_slps_path.delete(0, tk.END)
        if hasattr(self, "lbl_slps_status"):
            self.lbl_slps_status.config(text="No SLPS selected (will only export _slps_meta.json)", fg="gray40")
        cur_pid, cur_poff = self._current_pr_selection_state()
        if self.bin_path and os.path.exists(self.bin_path):
            self.scan_pr_archive(quiet=True, populate=False)
            self._populate_pr_dropdown(
                auto_load=False,
                preserve_pr_id=cur_pid,
                preserve_pal_offset=cur_poff,
            )
        self._reload_active_cuts(redraw=True)

    def _build_used_pals_for_ids(self, pal_ids: list, pal_id_to_off: dict, off_to_pal: dict, fallback_bpp: int, extra_offsets=None) -> list:
        """Builds deduplicated [{'pal_id', 'offset', 'bpp'}, ...] for a graphic's hardware + override palettes."""
        used = []
        seen_offs = set()
        for pid in pal_ids:
            poff, pbpp = pal_id_to_off.get(pid, (self.PALETTE_BASE, fallback_bpp))
            if poff not in seen_offs:
                used.append({"pal_id": pid, "offset": poff, "bpp": pbpp})
                seen_offs.add(poff)
        if extra_offsets:
            for e_off, e_bpp in extra_offsets:
                if e_off not in seen_offs:
                    known = off_to_pal.get(e_off)
                    if known:
                        used.append({"pal_id": known["pal_id"], "offset": e_off, "bpp": known["bpp"]})
                    else:
                        used.append({"pal_id": None, "offset": e_off, "bpp": e_bpp})
                    seen_offs.add(e_off)
        return used

    def scan_pr_archive(self, quiet: bool = False, populate: bool = True):
        if not self.bin_path or not os.path.exists(self.bin_path):
            if not quiet:
                messagebox.showerror("Error", "Select PR.BIN first.")
            return

        try:
            with open(self.bin_path, "rb") as f:
                data = f.read()

            user_mappings = {}
            if os.path.exists(self.map_file):
                try:
                    with open(self.map_file, "r") as mf:
                        user_mappings = json.load(mf)
                except Exception:
                    pass

            slps_offsets = None
            slps_segs = None
            if self.pr_slps_bytes:
                try:
                    slps_offsets, _, slps_segs = read_slps_pr_offsets(self.pr_slps_bytes)
                except Exception:
                    slps_offsets = None

            # 1. Build live palette list (57 palettes: PR_ID 61..117), counting all multi-palette references
            pal_usage_counts = {}
            for sp in PR_BLOCK_SPECS.values():
                for pid_ref in sp.get("pal_ids", [sp["pal_id"]]):
                    pal_usage_counts[pid_ref] = pal_usage_counts.get(pid_ref, 0) + 1

            raw_blocks = []
            if slps_offsets is not None and slps_offsets[PR_SLPS_FIRST_PAL_ID] <= len(data):
                self.PALETTE_BASE = slps_offsets[PR_SLPS_FIRST_PAL_ID]
                self.pr_palettes = []
                for idx_p, (pid, _, stock_bpp) in enumerate(PR_PALETTE_SPECS):
                    poff = slps_offsets[pid]
                    if pid < 117:
                        diff = slps_offsets[pid + 1] - poff
                        bpp = 4 if diff == 0x100 else (8 if diff >= 0x400 else stock_bpp)
                    else:
                        bpp = stock_bpp
                    self.pr_palettes.append({
                        "pal_id": pid, "offset": poff, "bpp": bpp,
                        "shared_count": pal_usage_counts.get(pid, 0),
                    })

                for pr_id in range(PR_SLPS_FIRST_PAL_ID):
                    if pr_id == 2:
                        continue  # 0x016000 non-LZSS data block
                    b_start = slps_offsets[pr_id]
                    b_next = slps_offsets[pr_id + 1]
                    if b_start + 16 > len(data) or b_next <= b_start:
                        continue
                    num_files = struct.unpack_from("<I", data, b_start)[0]
                    if not (0 < num_files < 64):
                        continue
                    rels = list(struct.unpack_from(f"<{num_files + 1}I", data, b_start + 4))
                    raw_blocks.append((pr_id, b_start, b_next, num_files, rels))
            else:
                # Standalone PR.BIN scan (works on both stock 0x225800 and expanded PR.BIN!)
                pr_ids_order = [0, 1] + list(range(3, 61))
                pos = 0
                found_raw = []
                while pos + 16 <= len(data) and len(found_raw) < 60:
                    num_files = struct.unpack_from("<I", data, pos)[0]
                    if 0 < num_files < 64 and pos + 4 + (num_files + 1) * 4 <= len(data):
                        exp_off0 = (num_files * 4 + 8 + 15) & ~15
                        rels = list(struct.unpack_from(f"<{num_files + 1}I", data, pos + 4))
                        if rels[0] == exp_off0 and all(rels[k] <= rels[k + 1] for k in range(num_files)):
                            end_rel = rels[-1]
                            if 0 < end_rel <= len(data) - pos:
                                aligned_next = (pos + end_rel + 0x7FF) & ~0x7FF
                                found_raw.append((pos, aligned_next, num_files, rels))
                                pos = aligned_next
                                continue
                    pos += 0x800

                if len(found_raw) == 60:
                    self.PALETTE_BASE = found_raw[-1][1]
                elif len(data) >= PR_STOCK_PALETTE_BASE + 0x400:
                    self.PALETTE_BASE = PR_STOCK_PALETTE_BASE

                self.pr_palettes = [
                    {
                        "pal_id": pid,
                        "offset": self.PALETTE_BASE + rel,
                        "bpp": bpp,
                        "shared_count": pal_usage_counts.get(pid, 0),
                    }
                    for pid, rel, bpp in PR_PALETTE_SPECS
                ]
                for idx_b, (b_start, b_next, num_files, rels) in enumerate(found_raw):
                    pr_id = pr_ids_order[idx_b] if idx_b < len(pr_ids_order) else idx_b
                    raw_blocks.append((pr_id, b_start, b_next, num_files, rels))

            self._refresh_pr_palette_combobox()
            pal_id_to_off = {p["pal_id"]: (p["offset"], p["bpp"]) for p in self.pr_palettes}
            off_to_pal = {p["offset"]: p for p in self.pr_palettes}

            # 2. Construct enriched block & sub-chunk records
            self.scanned_blocks = []
            for seq_idx, (pr_id, b_start, b_next, num_files, rels) in enumerate(raw_blocks):
                spec = dict(PR_BLOCK_SPECS.get(pr_id, {
                    "label": f"Graphic Block {pr_id:03d}", "width": 256, "total_h": 256,
                    "chunk_h": 256, "n_subs": num_files, "bpp": 8, "pal_id": 63, "pal_ids": [63],
                    "desc_va": 0, "dedicated_desc": False, "max_vram_h": 512,
                }))

                # If SLPS is linked and this block has a PrVramUploadDesc, read live width/height/bpp!
                if self.pr_slps_bytes and slps_segs and spec.get("desc_va"):
                    live_d = read_slps_pr_desc(self.pr_slps_bytes, slps_segs, spec["desc_va"])
                    if live_d:
                        spec["width"] = live_d["width"]
                        spec["total_h"] = live_d["total_h"]
                        spec["chunk_h"] = live_d["chunk_h"]
                        spec["bpp"] = live_d["bpp"]

                pal_ids = list(spec.get("pal_ids", [spec["pal_id"]]))
                pal_id = pal_ids[0]
                pal_off, _ = pal_id_to_off.get(pal_id, (self.PALETTE_BASE, spec["bpp"]))
                bpp_str = "8bpp (256 Colors)" if spec["bpp"] == 8 else "4bpp (16 Colors)"

                subs = []
                total_uncomp = 0
                for s_i in range(num_files):
                    s_abs = b_start + rels[s_i]
                    s_max = rels[s_i + 1] - rels[s_i]
                    uncomp_sz = struct.unpack_from("<I", data, s_abs)[0] if s_abs + 4 <= len(data) else 0
                    total_uncomp += uncomp_sz
                    subs.append({
                        "sub_idx": s_i,
                        "abs_offset": s_abs,
                        "max_size": s_max,
                        "uncomp_size": uncomp_sz,
                    })

                # Adjust height dynamically if PR.BIN block was already expanded offline
                px_total = total_uncomp if spec["bpp"] == 8 else (total_uncomp * 2)
                if spec["width"] > 0 and px_total % spec["width"] == 0:
                    inferred_h = px_total // spec["width"]
                    if inferred_h > 0:
                        spec["total_h"] = inferred_h
                        spec["chunk_h"] = inferred_h // max(1, num_files)

                # Apply user JSON override if saved on block start or sub 0 offset
                override_hit = False
                extra_ov_offs = []
                for key_cand in (hex(b_start), hex(subs[0]["abs_offset"]) if subs else ""):
                    if key_cand and key_cand in user_mappings:
                        um = user_mappings[key_cand]
                        pal_off = int(um["pal_offset"], 16)
                        bpp_str = um["bpp"]
                        ov_bpp_num = 8 if "8bpp" in bpp_str else 4
                        if "pal_offsets" in um and isinstance(um["pal_offsets"], list):
                            for h_str in um["pal_offsets"]:
                                extra_ov_offs.append((int(h_str, 16), ov_bpp_num))
                        extra_ov_offs.append((pal_off, ov_bpp_num))
                        if "width" in um:
                            spec["width"] = int(um["width"])
                        if pal_off in off_to_pal:
                            pal_id = off_to_pal[pal_off]["pal_id"]
                        override_hit = True
                        break

                used_pals = self._build_used_pals_for_ids(
                    pal_ids, pal_id_to_off, off_to_pal, spec["bpp"], extra_offsets=extra_ov_offs
                )

                self.scanned_blocks.append({
                    "pr_id": pr_id,
                    "seq_idx": seq_idx,
                    "label": spec["label"],
                    "block_start": b_start,
                    "block_next": b_next,
                    "alloc_bytes": b_next - b_start,
                    "used_bytes": rels[-1],
                    "num_files": num_files,
                    "subs": subs,
                    "total_uncomp": total_uncomp,
                    "width": spec["width"],
                    "total_h": spec["total_h"],
                    "chunk_h": spec["chunk_h"],
                    "pal_id": pal_id,
                    "pal_ids": pal_ids,
                    "used_pals": used_pals,
                    "pal_offset": pal_off,
                    "bpp": bpp_str,
                    "desc_va": spec.get("desc_va", 0),
                    "dedicated_desc": spec.get("dedicated_desc", False),
                    "max_vram_h": max(spec.get("max_vram_h", spec["total_h"]), spec["total_h"]),
                    "user_override": override_hit,
                })

            if not self.scanned_blocks:
                if not quiet:
                    messagebox.showinfo("Scan Complete", "No valid Vridge LZSS blocks found in PR.BIN.")
                return

            self.lbl_bin.config(
                text=f"{os.path.basename(self.bin_path)} ({format_file_size(len(data))}, {len(data)//0x800} secs)",
                fg="darkgreen",
            )
            if populate:
                self._populate_pr_dropdown(auto_load=True)
            if not quiet:
                multi_cnt = sum(1 for b in self.scanned_blocks if len(b["used_pals"]) > 1)
                messagebox.showinfo(
                    "Scan Complete",
                    f"Mapped {len(self.scanned_blocks)} PR_ID graphic blocks "
                    f"({sum(b['num_files'] for b in self.scanned_blocks)} sub-chunks, {multi_cnt} multi-palette sheets) "
                    f"and {len(self.pr_palettes)} palettes.",
                )
        except Exception as e:
            messagebox.showerror("PR.BIN Scan Error", str(e))

    def _format_pal_tag_for_dropdown(self, used_pals: list, default_off: int) -> str:
        if len(used_pals) <= 1:
            return f"Pal: 0x{default_off:X}"
        if len(used_pals) == 2:
            return f"Pals (2): 0x{used_pals[0]['offset']:X}, 0x{used_pals[1]['offset']:X}"
        return f"Pals ({len(used_pals)}): 0x{used_pals[0]['offset']:X}..0x{used_pals[-1]['offset']:X}"

    def _populate_pr_dropdown(self, auto_load: bool = False, preserve_pr_id: int = None, preserve_pal_offset: int = None):
        if not self.scanned_blocks:
            return
        stitched = self.cbo_pr_mode.current() == 0
        self.scanned_files = []
        display_list = []

        user_mappings = {}
        if os.path.exists(self.map_file):
            try:
                with open(self.map_file, "r") as mf:
                    user_mappings = json.load(mf)
            except Exception:
                pass

        pal_id_to_off = {p["pal_id"]: (p["offset"], p["bpp"]) for p in self.pr_palettes}
        off_to_pal = {p["offset"]: p for p in self.pr_palettes}

        if stitched:
            for blk in self.scanned_blocks:
                mark = "*" if blk["user_override"] else " "
                bpp_short = "8b" if "8bpp" in blk["bpp"] else "4b"
                chk_note = f", {blk['num_files']}ch" if blk["num_files"] > 1 else ""
                pal_tag = self._format_pal_tag_for_dropdown(blk["used_pals"], blk["pal_offset"])
                rec = {
                    "is_stitched": True,
                    "pr_id": blk["pr_id"],
                    "block_ref": blk,
                    "sub_idx": None,
                    "abs_offset": blk["block_start"],
                    "max_size": blk["alloc_bytes"],
                    "used_size": blk["used_bytes"],
                    "pal_offset": blk["pal_offset"],
                    "pal_id": blk["pal_id"],
                    "used_pals": list(blk["used_pals"]),
                    "bpp": blk["bpp"],
                    "width": blk["width"],
                    "height": blk["total_h"],
                    "chunk_h": blk["chunk_h"],
                }
                self.scanned_files.append(rec)
                display_list.append(
                    f"[{mark}] PR {blk['pr_id']:03d} | {blk['label']} "
                    f"({blk['width']}x{blk['total_h']} {bpp_short}{chk_note}) | "
                    f"Off: 0x{blk['block_start']:X} | {pal_tag}"
                )
        else:
            gid = 0
            for blk in self.scanned_blocks:
                bpp_short = "8b" if "8bpp" in blk["bpp"] else "4b"
                for sub in blk["subs"]:
                    pal_off = blk["pal_offset"]
                    pal_id = blk["pal_id"]
                    bpp_str = blk["bpp"]
                    w_val = blk["width"]
                    sub_used_pals = list(blk["used_pals"])
                    hex_sub = hex(sub["abs_offset"])
                    is_ov = hex_sub in user_mappings
                    if is_ov:
                        um = user_mappings[hex_sub]
                        pal_off = int(um["pal_offset"], 16)
                        bpp_str = um["bpp"]
                        ov_bpp_num = 8 if "8bpp" in bpp_str else 4
                        if "width" in um:
                            w_val = int(um["width"])
                        if pal_off in off_to_pal:
                            pal_id = off_to_pal[pal_off]["pal_id"]
                        extra_sub = []
                        if "pal_offsets" in um and isinstance(um["pal_offsets"], list):
                            for hs in um["pal_offsets"]:
                                extra_sub.append((int(hs, 16), ov_bpp_num))
                        extra_sub.append((pal_off, ov_bpp_num))
                        sub_used_pals = self._build_used_pals_for_ids(
                            blk["pal_ids"], pal_id_to_off, off_to_pal, ov_bpp_num, extra_offsets=extra_sub
                        )
                    pal_tag = self._format_pal_tag_for_dropdown(sub_used_pals, pal_off)
                    rec = {
                        "is_stitched": False,
                        "pr_id": blk["pr_id"],
                        "block_ref": blk,
                        "sub_idx": sub["sub_idx"],
                        "id": gid,
                        "abs_offset": sub["abs_offset"],
                        "max_size": sub["max_size"],
                        "used_size": sub["max_size"],
                        "pal_offset": pal_off,
                        "pal_id": pal_id,
                        "used_pals": sub_used_pals,
                        "bpp": bpp_str,
                        "width": w_val,
                        "height": blk["chunk_h"],
                        "chunk_h": blk["chunk_h"],
                    }
                    self.scanned_files.append(rec)
                    mark = "*" if is_ov else " "
                    display_list.append(
                        f"[{mark}] Sub {gid:03d} (PR {blk['pr_id']:03d}.{sub['sub_idx']}) | {blk['label']} "
                        f"({w_val}x{blk['chunk_h']} {bpp_short}) | Gfx: 0x{sub['abs_offset']:X} | {pal_tag}"
                    )
                    gid += 1

        self.cbo_offsets["values"] = display_list
        sel_i = 0
        if preserve_pr_id is not None:
            for i, r in enumerate(self.scanned_files):
                if r["pr_id"] == preserve_pr_id:
                    sel_i = i
                    if preserve_pal_offset is not None:
                        r["pal_offset"] = preserve_pal_offset
                        if preserve_pal_offset in off_to_pal:
                            r["pal_id"] = off_to_pal[preserve_pal_offset]["pal_id"]
                    break
        self.cbo_offsets.current(sel_i)
        self.on_graphic_select(None, auto_load=auto_load)

    def on_graphic_select(self, event, auto_load: bool = True):
        idx = self.cbo_offsets.current()
        if idx == -1 or not self.scanned_files:
            return
        rec = self.scanned_files[idx]
        blk = rec["block_ref"]

        self.lbl_gfx_off.config(text=f"0x{rec['abs_offset']:X}")
        if rec["is_stitched"]:
            vram_note = f", MaxH {blk['max_vram_h']}" if blk["max_vram_h"] > blk["total_h"] else ""
            self.lbl_max_size.config(text=f"0x{blk['used_bytes']:X} / 0x{blk['alloc_bytes']:X} B{vram_note}")
        else:
            self.lbl_max_size.config(text=f"Sub-slot 0x{rec['max_size']:X} B (Blk 0x{blk['alloc_bytes']:X})")

        self.cbo_bpp.set(rec["bpp"])
        self.ent_width.delete(0, tk.END)
        self.ent_width.insert(0, str(rec["width"]))

        target_pal = rec["pal_offset"]
        self._select_palette_in_all_cbo(target_pal)
        self._sync_used_palettes_bar(rec, target_pal)

        if auto_load:
            self.load_pr_data()

    def on_palette_select(self, event=None):
        idx = self.cbo_palettes.current()
        if idx != -1:
            bpp_num = self.pr_palettes[idx]["bpp"] if (self.pr_palettes and idx < len(self.pr_palettes)) else PR_PALETTE_SPECS[idx][2]
            self.cbo_bpp.set("8bpp (256 Colors)" if bpp_num == 8 else "4bpp (16 Colors)")

            # Sync multi-palette dropdown if visible
            try:
                sel_off, sel_pid = self._parse_selected_palette_offset()
                cbo_idx = self.cbo_offsets.current()
                if self.scanned_files and 0 <= cbo_idx < len(self.scanned_files):
                    rec = self.scanned_files[cbo_idx]
                    rec["pal_offset"] = sel_off
                    if sel_pid is not None:
                        rec["pal_id"] = sel_pid
                    if len(self.active_used_pals) > 1:
                        matched_u = next((i for i, p in enumerate(self.active_used_pals) if p["offset"] == sel_off), -1)
                        if matched_u != -1:
                            self.cbo_used_palettes.current(matched_u)
                        else:
                            self.cbo_used_palettes.set(f"(Override: 0x{sel_off:06X})")
            except Exception:
                pass

            if self.current_pixels:
                self.render_pr_image()

    def save_pr_mapping(self):
        if not self.scanned_files:
            return
        idx = self.cbo_offsets.current()
        if idx == -1:
            return
        rec = self.scanned_files[idx]
        gfx_hex = hex(rec["abs_offset"])
        try:
            pal_off, sel_pid = self._parse_selected_palette_offset()
            w_val = int(self.ent_width.get())
        except ValueError as e:
            messagebox.showerror("Error", str(e))
            return

        bpp_val = self.cbo_bpp.get()
        bpp_num = 8 if "8bpp" in bpp_val else 4
        mapping = {}
        if os.path.exists(self.map_file):
            try:
                with open(self.map_file, "r") as f:
                    mapping = json.load(f)
            except Exception:
                pass

        prev_entry = mapping.get(gfx_hex, {})
        pal_offsets_saved = list(prev_entry.get("pal_offsets", []))
        if hex(pal_off) not in pal_offsets_saved:
            pal_offsets_saved.append(hex(pal_off))

        mapping[gfx_hex] = {
            "pal_offset": hex(pal_off),
            "pal_offsets": pal_offsets_saved,
            "bpp": bpp_val,
            "width": w_val,
        }
        try:
            with open(self.map_file, "w") as f:
                json.dump(mapping, f, indent=4)
            rec["pal_offset"] = pal_off
            if sel_pid is not None:
                rec["pal_id"] = sel_pid
            rec["bpp"] = bpp_val
            rec["width"] = w_val
            if all(p["offset"] != pal_off for p in rec["used_pals"]):
                rec["used_pals"].append({"pal_id": sel_pid, "offset": pal_off, "bpp": bpp_num})
                if rec["is_stitched"]:
                    rec["block_ref"]["used_pals"] = list(rec["used_pals"])
            rec["block_ref"]["user_override"] = True
            self._sync_used_palettes_bar(rec, pal_off)
            messagebox.showinfo("Saved", f"Saved custom mapping for {gfx_hex} (Pal=0x{pal_off:X}, {bpp_val}, W={w_val}).")
        except Exception as e:
            messagebox.showerror("Error", str(e))

    def load_pr_data(self):
        if not self.bin_path or not self.scanned_files:
            return
        idx = self.cbo_offsets.current()
        if idx == -1:
            return
        rec = self.scanned_files[idx]
        blk = rec["block_ref"]

        try:
            pal_offset, _ = self._parse_selected_palette_offset()
            width = int(self.ent_width.get())
        except ValueError as e:
            messagebox.showerror("Error", str(e))
            return

        bpp_num = 8 if "8bpp" in self.cbo_bpp.get() else 4
        pal_size = 1024 if bpp_num == 8 else 64
        bin_path = self.bin_path
        is_stitched = rec["is_stitched"]
        subs_snap = [dict(s) for s in blk["subs"]]
        rec_abs = rec["abs_offset"]
        rec_max = rec["max_size"]

        def _worker():
            with open(bin_path, "rb") as f:
                chunk_pairs = []
                if is_stitched:
                    for sub in subs_snap:
                        f.seek(sub["abs_offset"])
                        blob = f.read(sub["max_size"])
                        uncomp_sz = struct.unpack_from("<I", blob, 0)[0]
                        chunk_pairs.append((blob, uncomp_sz))
                else:
                    f.seek(rec_abs)
                    blob = f.read(rec_max)
                    uncomp_sz = struct.unpack_from("<I", blob, 0)[0]
                    chunk_pairs.append((blob, uncomp_sz))

                f.seek(pal_offset)
                pal_bytes = f.read(pal_size)

            raw_chunks = parallel_decompress_vridge_chunks(chunk_pairs)
            full_pixels = b"".join(raw_chunks)
            img = render_pr_rgba_image(full_pixels, pal_bytes, width, bpp_num)
            return raw_chunks, full_pixels, pal_bytes, img

        def _on_done(result):
            raw_chunks, full_pixels, pal_bytes, img = result
            self.current_raw_chunks = raw_chunks
            self.current_pixels = full_pixels
            self.current_palette = pal_bytes
            self.current_image = img
            self._reload_active_cuts(redraw=False)
            self._redraw_pr_canvas()

        self.run_bg_task(
            f"Loading PR {blk['pr_id']:03d}",
            _worker,
            _on_done,
            error_title="Extraction Error",
            is_pr_preview=True,
        )

    def _resolve_active_cut_spec(self):
        """Returns (table_key_or_None, id_list_or_None, y_sub_shift, full_sheet_w, full_sheet_h)."""
        if not self.scanned_files or self.cbo_offsets.current() == -1:
            return None, None, 0, 256, 256
        rec = self.scanned_files[self.cbo_offsets.current()]
        blk = rec["block_ref"]
        pr_id = rec["pr_id"]
        y_shift = 0 if rec["is_stitched"] else (rec["sub_idx"] or 0) * rec["chunk_h"]
        sheet_w, sheet_h = blk["width"], blk["total_h"]

        ui_info = get_slps_ui_ext_info(self.pr_slps_bytes) if self.pr_slps_bytes else None
        max_master_id = (ui_info["master_cut_count"] - 1) if ui_info else 351

        sel = self.cbo_cut_source.current()
        if sel < 0 or sel >= len(PR_CUT_SOURCE_PRESETS):
            sel = 0
        _, mode_key, preset_ids = PR_CUT_SOURCE_PRESETS[sel]
        effective_preset_idx = sel

        if mode_key == "auto":
            mapped_idx = PR_AUTO_CUT_PRESET_MAP.get(pr_id)
            if mapped_idx is None:
                # Even if a sheet had no stock cutouts, show any custom Master cuts assigned to this PR_ID!
                if ui_info and ui_info["relocated"]:
                    dyn_only = [
                        cid for cid, opid in sorted(ui_info["cut_owner_pr"].items())
                        if cid >= PR_STOCK_MASTER_CUTS and opid == pr_id
                    ]
                    if dyn_only:
                        return "master", dyn_only, y_shift, sheet_w, sheet_h
                return None, None, y_shift, sheet_w, sheet_h
            effective_preset_idx = mapped_idx
            _, mode_key, preset_ids = PR_CUT_SOURCE_PRESETS[mapped_idx]

        if mode_key == "none":
            return None, None, y_shift, sheet_w, sheet_h

        if mode_key == "master_custom":
            try:
                lo = int(self.spin_cut_lo.get())
                hi = int(self.spin_cut_hi.get())
            except ValueError:
                lo, hi = 0, 35
            lo_c = max(0, min(lo, hi, max_master_id))
            hi_c = min(max_master_id, max(lo, hi, 0))
            return "master", list(range(lo_c, hi_c + 1)), y_shift, sheet_w, sheet_h

        out_ids = list(preset_ids) if preset_ids is not None else None
        if mode_key in ("pr000", "pr001") and ui_info:
            live_cnt = ui_info["pr000_cut_count"] if mode_key == "pr000" else ui_info["pr001_cut_count"]
            out_ids = list(range(0, live_cnt))
        elif mode_key == "master" and out_ids is not None and ui_info and ui_info["relocated"]:
            preset_owner_prs = [pid for pid, p_idx in PR_AUTO_CUT_PRESET_MAP.items() if p_idx == effective_preset_idx]
            seen_ids = set(out_ids)
            if 16 in preset_owner_prs:
                for ch_i in range(PR_STOCK_CHAPTERS, ui_info["chapter_count"]):
                    for cid in (ui_info["ch_sub_ids"][ch_i], ui_info["ch_num_ids"][ch_i]):
                        if 0 <= cid < ui_info["master_cut_count"] and cid not in seen_ids:
                            out_ids.append(cid)
                            seen_ids.add(cid)
            for cid, opid in sorted(ui_info["cut_owner_pr"].items()):
                if cid >= PR_STOCK_MASTER_CUTS and opid in preset_owner_prs and cid not in seen_ids:
                    out_ids.append(cid)
                    seen_ids.add(cid)

        return mode_key, out_ids, y_shift, sheet_w, sheet_h

    def _custom_master_preset_index(self) -> int:
        return next(i for i, p in enumerate(PR_CUT_SOURCE_PRESETS) if p[1] == "master_custom")

    def _on_custom_cut_range_change(self):
        cust_idx = self._custom_master_preset_index()
        if self.cbo_cut_source.current() != cust_idx:
            self.cbo_cut_source.current(cust_idx)
        self._reload_active_cuts()

    def _reload_active_cuts(self, redraw: bool = True):
        tkey, id_list, _, sheet_w, sheet_h = self._resolve_active_cut_spec()
        cust_idx = self._custom_master_preset_index()

        if tkey is None:
            self.current_cuts = []
        elif tkey in ("grid_pr056", "grid_album"):
            self.current_cuts = build_procedural_grid_cuts(tkey, sheet_w, sheet_h, self.pr_slps_bytes)
        else:
            self.current_cuts = read_slps_cut_entries(self.pr_slps_bytes, tkey, id_list=id_list)
            if id_list and self.cbo_cut_source.current() != cust_idx:
                self.spin_cut_lo.delete(0, tk.END); self.spin_cut_lo.insert(0, str(min(id_list)))
                self.spin_cut_hi.delete(0, tk.END); self.spin_cut_hi.insert(0, str(max(id_list)))

        if self.current_cuts:
            items = [
                f"#{c['id']:03d} [{c['role']}]: ({c['u']}, {c['v']}) {c['w']}x{c['h']}"
                for c in self.current_cuts
            ]
            self.cbo_cut_piece["values"] = items
            self.selected_cut_idx = min(max(0, self.selected_cut_idx), len(self.current_cuts) - 1)
            self.cbo_cut_piece.current(self.selected_cut_idx)
            self._populate_cut_coord_entries(self.current_cuts[self.selected_cut_idx])
        else:
            self.cbo_cut_piece["values"] = []
            self.cbo_cut_piece.set("(Whole graphic / no cutout slices)")
            self.selected_cut_idx = -1
            for ent in self.ent_cut_coords.values():
                ent.delete(0, tk.END); ent.insert(0, "0")

        # Update export-only procedural guide notice (kept off the live image viewer)
        _, proc_notes = build_export_only_procedural_cuts(self.current_cuts, sheet_w, sheet_h)
        if proc_notes:
            self.lbl_export_guide_note.config(
                text="Guide Export Note: Runtime-stepped cells (" + "; ".join(proc_notes) + ") "
                     "are not shown in the viewer and will be drawn automatically into exported GIMP guides."
            )
            if not self.lbl_export_guide_note.winfo_ismapped():
                self.lbl_export_guide_note.pack(fill=tk.X, pady=(4, 0))
        else:
            if self.lbl_export_guide_note.winfo_ismapped():
                self.lbl_export_guide_note.pack_forget()

        if redraw:
            self._redraw_pr_canvas()

    def _populate_cut_coord_entries(self, cut_dict: dict):
        for k in ("u", "v", "w", "h"):
            ent = self.ent_cut_coords[k]
            ent.delete(0, tk.END)
            ent.insert(0, str(cut_dict[k]))

    def _on_cut_piece_selected(self, event=None):
        idx = self.cbo_cut_piece.current()
        if 0 <= idx < len(self.current_cuts):
            self.selected_cut_idx = idx
            self._populate_cut_coord_entries(self.current_cuts[idx])
            self._redraw_pr_canvas()

    def _preview_edited_cut_box(self):
        if not (0 <= self.selected_cut_idx < len(self.current_cuts)):
            return
        try:
            u = int(self.ent_cut_coords["u"].get(), 0)
            v = int(self.ent_cut_coords["v"].get(), 0)
            w = int(self.ent_cut_coords["w"].get(), 0)
            h = int(self.ent_cut_coords["h"].get(), 0)
        except ValueError:
            messagebox.showerror("Error", "Cut U, V, W, H must be integers.")
            return
        c = self.current_cuts[self.selected_cut_idx]
        c["u"], c["v"], c["w"], c["h"] = u, v, w, h
        vals = list(self.cbo_cut_piece["values"])
        vals[self.selected_cut_idx] = f"#{c['id']:03d} [{c['role']}]: ({u}, {v}) {w}x{h}"
        self.cbo_cut_piece["values"] = vals
        self.cbo_cut_piece.current(self.selected_cut_idx)
        self._redraw_pr_canvas()

    def _save_mutated_slps(self, slps_mut: bytearray):
        """Creates a one-time .bak backup, atomically writes SLPS_255.99, and syncs all tabs."""
        bak = self.pr_slps_path + ".bak"
        if not os.path.exists(bak):
            shutil.copy2(self.pr_slps_path, bak)
        tmp_slps = self.pr_slps_path + ".tmp"
        with open(tmp_slps, "wb") as f:
            f.write(slps_mut)
        os.replace(tmp_slps, self.pr_slps_path)
        self._apply_shared_slps_bytes(self.pr_slps_path, bytes(slps_mut), refresh_pr_view=False)

    def _ensure_pr_slps_linked(self) -> bool:
        if self.pr_slps_bytes and self.pr_slps_path and os.path.exists(self.pr_slps_path):
            return True
        if messagebox.askyesno("SLPS_255.99 Required", "Link SLPS_255.99 now to edit or expand UI cutouts?"):
            self.select_pr_slps()
        return bool(self.pr_slps_bytes and self.pr_slps_path and os.path.exists(self.pr_slps_path))

    def write_current_cut_to_slps(self):
        if not self._ensure_pr_slps_linked():
            return
        if not (0 <= self.selected_cut_idx < len(self.current_cuts)):
            messagebox.showerror("No Cut Selected", "Select a cut piece first.")
            return
        self._preview_edited_cut_box()
        c = self.current_cuts[self.selected_cut_idx]
        if str(c.get("table", "")).startswith("grid_"):
            base_id = 233 if c["table"] == "grid_pr056" else 232
            messagebox.showinfo(
                "Procedural Grid Sheet",
                f"This sheet uses a uniform procedural grid stepped in code from Master Cut #{base_id} "
                f"({c['w']}x{c['h']} px per cell), rather than individual per-cell UV entries in SLPS_255.99.\n\n"
                f"If you want to change the base tile dimensions, switch Cut Table to "
                f"'Master Cut Table (Custom Range)' and edit ID {base_id}.",
            )
            return
        try:
            slps_mut = bytearray(self.pr_slps_bytes)
            synced_ch, synced_adv_px = write_slps_cut_entry(
                slps_mut, c["table"], c["id"],
                c["u"], c["v"], c["w"], c["h"],
                sync_ch_sub_advance=self.var_sync_ch_adv.get(),
            )
            self._save_mutated_slps(slps_mut)
            adv_note = (
                f"\nAlso synced Ch.{synced_ch} Part-Suffix X-advance to {synced_adv_px}px."
                if synced_ch is not None
                else ""
            )
            messagebox.showinfo(
                "SLPS Cut Patched",
                f"Updated {c['table'].upper()} Cut #{c['id']} ({c['role']}) in {os.path.basename(self.pr_slps_path)}:\n"
                f"UV=({c['u']}, {c['v']}), Size={c['w']}x{c['h']} px{adv_note}",
            )
        except Exception as e:
            messagebox.showerror("SLPS Cut Write Error", str(e))

    def show_slps_inspector_dialog(self):
        """Displays all ModEngine PT_LOAD segments (SHCH, SHSP, SHUI, SHANALBM), chapter mappings, and 0x00237980 descriptors."""
        if not self._ensure_pr_slps_linked():
            return
        raw = self.pr_slps_bytes
        ui_info = get_slps_ui_ext_info(raw)
        bu_info = get_slps_sprite_table_info(raw, "BU")
        sp_info = get_slps_sprite_table_info(raw, "SP")
        offsets, heap_cap, segs = read_slps_pr_offsets(raw)
        arc_rows = read_slps_archive_descriptors(raw)

        heap_base = read_mips_lui_addiu(raw, segs, 0x001001D0, 0x001001D8)
        heap_size = read_mips_lui_addiu(raw, segs, 0x001001D4, 0x001001DC)

        dlg = tk.Toplevel(self)
        dlg.title(f"SLPS_255.99 ModEngine Inspector — {os.path.basename(self.pr_slps_path)}")
        dlg.transient(self)
        dlg.geometry("820x540")

        txt = tk.Text(dlg, wrap=tk.NONE, font=("Consolas", 9), bg="#1e1e24", fg="#e6e6eb", padx=10, pady=8)
        ysb = tk.Scrollbar(dlg, orient=tk.VERTICAL, command=txt.yview)
        xsb = tk.Scrollbar(dlg, orient=tk.HORIZONTAL, command=txt.xview)
        txt.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        ysb.pack(side=tk.RIGHT, fill=tk.Y)
        xsb.pack(side=tk.BOTTOM, fill=tk.X)
        txt.pack(fill=tk.BOTH, expand=True)

        e_phoff = struct.unpack_from("<I", raw, 0x1C)[0]
        e_phentsize, e_phnum = struct.unpack_from("<HH", raw, 0x2A)
        ph_lines = []
        for i in range(e_phnum):
            pt, po, pva, _, pfsz, pmsz, pflg, _ = struct.unpack_from("<8I", raw, e_phoff + i * e_phentsize)
            tag = " [Reserved for ISOHandler SHCH]" if (i == 1 and pfsz == 0) else ""
            if pt == 1 and pfsz >= 8 and po + 8 <= len(raw):
                sig = raw[po : po + 8]
                if sig[:4] == b"SHCH":
                    shch_n = struct.unpack_from("<I", raw, po + 12)[0] if pfsz >= 16 else 0
                    tag = f" [ISOHandler SHCH: {shch_n} SC.AFS chapters + Opcode -32]"
                elif sig[:4] == b"SHSP":
                    tag = " [TextureHandler SHSP: BU/SP Sprites]"
                elif sig[:4] == b"SHUI":
                    tag = f" [TextureHandler SHUI v{ui_info.get('version', 0)}: UI Cutouts & Chapters]"
                elif sig == b"SHANALBM":
                    tag = " [ScriptCreator SHANALBM: Album Strings]"
            ph_lines.append(
                f"  PH[{i}] type={pt} flags={pflg} | File 0x{po:06X}..0x{po+pfsz:06X} (0x{pfsz:X} B) | "
                f"RAM 0x{pva:08X}..0x{pva+pmsz:08X}{tag}"
            )

        lines = [
            f"=== SLPS_255.99 MODENGINE ELF LAYOUT ({len(raw):,} B, {e_phnum} Program Headers) ===",
            f"  crt0 SetupHeap : base=0x{heap_base:08X}, size=0x{heap_size:08X}",
            f"  PR.BIN Heap Cap: 0x{heap_cap or 0:X} B  |  Pal0 (ID 61): 0x{offsets[61]:X}",
            *ph_lines,
            "",
            "=== UI CUTOUT & SPRITE TABLE CAPACITIES ===",
            f"  SHUI (0x01E90000): {'Active (v' + str(ui_info.get('version', 0)) + ')' if ui_info['relocated'] else 'Stock (Not yet relocated)'}",
            f"    • Master Cuts : {ui_info['master_cut_count']} / {SLPS_MAX_MASTER_CUTS}  (UV @ 0x{ui_info['uv_va']:08X}, Size @ 0x{ui_info['sz_va']:08X})",
            f"    • PR 000 Cuts : {ui_info['pr000_cut_count']} / {SLPS_MAX_LOCAL_CUTS}  (UV @ 0x{ui_info['pr000_uv_va']:08X}, Size @ 0x{ui_info['pr000_sz_va']:08X})",
            f"    • PR 001 Cuts : {ui_info['pr001_cut_count']} / {SLPS_MAX_LOCAL_CUTS}  (UV @ 0x{ui_info['pr001_uv_va']:08X}, Size @ 0x{ui_info['pr001_sz_va']:08X})",
            f"    • SC Chapters : {ui_info['chapter_count']} / {SLPS_MAX_CHAPTERS}",
            f"  SHSP (0x01E80000): {'Active' if bu_info['relocated'] else 'Stock'}  |  BU: {bu_info['sprite_count']} IDs/{bu_info['pose_count']} poses  |  SP: {sp_info['sprite_count']} IDs/{sp_info['pose_count']} poses",
        ]
        if ui_info["chapter_count"] > PR_STOCK_CHAPTERS:
            lines.append("")
            lines.append("=== EXTENDED SC.AFS SAVE/LOAD CHAPTER GRAPHIC MAPPINGS (SC[08]..SC[N]) ===")
            suf_names = {SLPS_MAX_MASTER_CUTS: "None", 351: "None", 188: "Part 1 (#188)", 189: "Part 2 (#189)", 190: "Part 3 (#190)"}
            for ch_i in range(PR_STOCK_CHAPTERS, ui_info["chapter_count"]):
                sid = ui_info["ch_sub_ids"][ch_i]
                nid = ui_info["ch_num_ids"][ch_i]
                ufid = ui_info["ch_suf_ids"][ch_i]
                xadv = ui_info["ch_sub_xadv_px"][ch_i]
                slbl = suf_names.get(ufid, f"Cut #{ufid}")
                lines.append(
                    f"  SC[{ch_i:02d}] (Opcode -32 Arg={ch_i+1:2d}, state=0x{ch_i+24:02X}): "
                    f"Num=#{nid}, Sub=#{sid}, Suffix={slbl}, XAdv={xadv}px"
                )
        lines.append("")
        lines.append("=== 10-SLOT ARCHIVE DESCRIPTOR TABLE @ 0x00237980 (10 x 0x2C B) ===")
        for r in arc_rows:
            s_lbl = ", ".join(f"w[{wi}]={sv!r}" for wi, sv in r["strings"]) or "(no ASCII ptr)"
            w_hex = " ".join(f"{w:08X}" for w in r["words"])
            lines.append(f"  Slot {r['slot']:2d} @ 0x{r['va']:08X}: {s_lbl}")
            lines.append(f"    words[0..10]: {w_hex}")
        txt.insert("1.0", "\n".join(lines))
        txt.config(state="disabled")

    def append_custom_cut_to_slps(self):
        """Appends a new cutout to Master (#352..#511), PR 000 (#57..#127), or PR 001 (#21..#127) via SHUI v2."""
        if not self._ensure_pr_slps_linked():
            return
        tkey, _, _, sheet_w, sheet_h = self._resolve_active_cut_spec()
        if tkey in ("grid_pr056", "grid_album"):
            messagebox.showinfo(
                "Procedural Grid Sheet",
                "This sheet steps cells procedurally from a single Master tile dimension (#233 or #232).\n"
                "Switch Cut Table to Master Cut Table if you want to append a standalone Master Cutout.",
            )
            return

        target_table = tkey if tkey in ("pr000", "pr001") else "master"
        cur_pid, _ = self._current_pr_selection_state()
        owner_pr = cur_pid if (cur_pid is not None and 0 <= cur_pid <= 60) else 0xFF

        try:
            u = int(self.ent_cut_coords["u"].get(), 0)
            v = int(self.ent_cut_coords["v"].get(), 0)
            w = int(self.ent_cut_coords["w"].get(), 0)
            h = int(self.ent_cut_coords["h"].get(), 0)
        except ValueError:
            u, v, w, h = 0, 0, 64, 24
        if w <= 0 or h <= 0:
            u, v, w, h = 0, 0, min(64, sheet_w), min(24, sheet_h)

        ui_before = get_slps_ui_ext_info(self.pr_slps_bytes)
        if target_table == "pr000":
            next_cid, cap_lim, tbl_lbl = ui_before["pr000_cut_count"], SLPS_MAX_LOCAL_CUTS, "PR 000 (Save/Load Text)"
        elif target_table == "pr001":
            next_cid, cap_lim, tbl_lbl = ui_before["pr001_cut_count"], SLPS_MAX_LOCAL_CUTS, "PR 001 (Menu Option Text)"
        else:
            next_cid, cap_lim = ui_before["master_cut_count"], SLPS_MAX_MASTER_CUTS
            tbl_lbl = f"Master Table ({f'PR {owner_pr:03d}' if owner_pr != 0xFF else 'Shared'})"

        reloc_note = (
            ""
            if (ui_before["relocated"] and ui_before.get("local_relocated"))
            else "\n\nNote: First-time expansion initializes/upgrades the SHUI v2 PT_LOAD segment @ 0x01E90000 "
                 "(reusing empty stock PHDR[1] when available and backing up SLPS_255.99.bak)."
        )
        if not messagebox.askyesno(
            "Append New Cutout",
            f"Append {target_table.upper()} Cut #{next_cid} on {tbl_lbl} with:\n"
            f"  UV = ({u}, {v}), Size = {w}x{h} px?{reloc_note}",
        ):
            return

        try:
            slps_mut = bytearray(self.pr_slps_bytes)
            if target_table in ("pr000", "pr001"):
                new_cid = append_slps_local_cut_entry(slps_mut, target_table, u, v, w, h)
            else:
                new_cid = append_slps_master_cut_entry(slps_mut, u, v, w, h, owner_pr_id=owner_pr, chap_tag=0)
            self._save_mutated_slps(slps_mut)
            if target_table == "master" and self.cbo_cut_source.current() == self._custom_master_preset_index():
                self.spin_cut_hi.delete(0, tk.END)
                self.spin_cut_hi.insert(0, str(new_cid))
            self._reload_active_cuts(redraw=False)
            for idx_c, c_item in enumerate(self.current_cuts):
                if c_item.get("table") == target_table and c_item.get("id") == new_cid:
                    self.selected_cut_idx = idx_c
                    self.cbo_cut_piece.current(idx_c)
                    self._populate_cut_coord_entries(c_item)
                    break
            self._redraw_pr_canvas()
            messagebox.showinfo(
                "Cutout Appended",
                f"Appended {target_table.upper()} Cut #{new_cid} ({tbl_lbl}) to {os.path.basename(self.pr_slps_path)}!\n"
                f"UV=({u}, {v}), Size={w}x{h} px | Total {target_table.upper()} Cuts: {new_cid + 1}/{cap_lim}",
            )
        except Exception as e:
            messagebox.showerror("Append Cutout Error", str(e))

    def add_new_chapter_cutouts_dialog(self):
        """Interactive dialog to register/update an extended SC.AFS Chapter slot (SC[08]..SC[63], SHCH-synced)."""
        if not self._ensure_pr_slps_linked():
            return

        ui_info = get_slps_ui_ext_info(self.pr_slps_bytes)
        next_ch = ui_info["chapter_count"]
        if next_ch >= SLPS_MAX_CHAPTERS:
            messagebox.showerror("Chapter Limit Reached", f"Reached max {SLPS_MAX_CHAPTERS} SC.AFS slots (SC[00]..SC[{SLPS_MAX_CHAPTERS - 1}]).")
            return

        valid_sub_ids = [cid for cid in ui_info["ch_sub_ids"] if 0 <= cid < ui_info["master_cut_count"]]
        valid_num_ids = [cid for cid in ui_info["ch_num_ids"] if 0 <= cid < ui_info["master_cut_count"]]
        sub_cuts = read_slps_cut_entries(self.pr_slps_bytes, "master", id_list=valid_sub_ids)
        num_cuts = read_slps_cut_entries(self.pr_slps_bytes, "master", id_list=valid_num_ids)
        def_su = 0
        def_sv = max((c["v"] + c["h"] for c in sub_cuts), default=192)
        def_sw = 124
        def_sh = 24
        def_nu = 188
        def_nv = max((c["v"] + c["h"] for c in num_cuts), default=160)
        def_nw = 60
        def_nh = 20

        pr16_h = 192
        for blk in self.scanned_blocks:
            if blk["pr_id"] == 16:
                pr16_h = blk["total_h"]
                break

        dlg = tk.Toplevel(self)
        dlg.title(f"Add / Configure Extended SC.AFS Chapter Graphics (PR 016 & SLPS_255.99)")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(False, False)

        frm = tk.Frame(dlg, padx=14, pady=12)
        frm.pack(fill=tk.BOTH, expand=True)

        slot_row = tk.Frame(frm)
        slot_row.pack(fill=tk.X, pady=(0, 8))
        tk.Label(slot_row, text="Target SC.AFS Slot:", font=("Segoe UI", 9, "bold"), fg="navy").pack(side=tk.LEFT)
        slot_choices = []
        for s_i in range(PR_STOCK_CHAPTERS, next_ch):
            slot_choices.append(
                f"Edit Existing SC[{s_i:02d}] (Opcode -32 Arg = {s_i + 1} | Sub #{ui_info['ch_sub_ids'][s_i]}, Num #{ui_info['ch_num_ids'][s_i]})"
            )
        slot_choices.append(
            f"Append New SC[{next_ch:02d}] (Opcode -32 Arg = {next_ch + 1}, SHCH state = 0x{next_ch + 24:02X})"
        )
        cbo_slot = ttk.Combobox(slot_row, state="readonly", width=62, values=slot_choices)
        cbo_slot.current(len(slot_choices) - 1)
        cbo_slot.pack(side=tk.LEFT, padx=8)

        grid = tk.Frame(frm)
        grid.pack(fill=tk.X, pady=4)
        for col_i, h_txt in enumerate(["PR 016 Cutout Piece", "U (px)", "V (px)", "W (px)", "H (px)", "Or Reuse Cut #"]):
            tk.Label(grid, text=h_txt, font=("Segoe UI", 8, "bold")).grid(row=0, column=col_i, padx=4, pady=2)

        tk.Label(grid, text="Chapter Subtitle:", anchor="e").grid(row=1, column=0, sticky="e", padx=4, pady=3)
        sub_ents = []
        for col_i, val in enumerate([def_su, def_sv, def_sw, def_sh], start=1):
            e = tk.Entry(grid, width=7)
            e.insert(0, str(val))
            e.grid(row=1, column=col_i, padx=4, pady=3)
            sub_ents.append(e)
        ent_reuse_sub = tk.Entry(grid, width=9)
        ent_reuse_sub.grid(row=1, column=5, padx=4, pady=3)

        tk.Label(grid, text="Chapter Number:", anchor="e").grid(row=2, column=0, sticky="e", padx=4, pady=3)
        num_ents = []
        for col_i, val in enumerate([def_nu, def_nv, def_nw, def_nh], start=1):
            e = tk.Entry(grid, width=7)
            e.insert(0, str(val))
            e.grid(row=2, column=col_i, padx=4, pady=3)
            num_ents.append(e)
        ent_reuse_num = tk.Entry(grid, width=9)
        if valid_num_ids and next_ch > PR_STOCK_CHAPTERS:
            # Hint: leave empty for a new cut, or type e.g. the previous Chapter 10 Number Cut ID to share it!
            pass
        ent_reuse_num.grid(row=2, column=5, padx=4, pady=3)

        suf_row = tk.Frame(frm)
        suf_row.pack(fill=tk.X, pady=(6, 3))
        tk.Label(suf_row, text="Part Indicator Suffix:").pack(side=tk.LEFT)
        cbo_suf = ttk.Combobox(suf_row, state="readonly", width=34, values=[lbl for lbl, _ in PR_CHAPTER_SUFFIX_CHOICES])
        cbo_suf.current(0)
        cbo_suf.pack(side=tk.LEFT, padx=6)

        tk.Label(suf_row, text="X-Gap (+px):").pack(side=tk.LEFT, padx=(10, 2))
        ent_gap = tk.Entry(suf_row, width=5)
        ent_gap.insert(0, str(PR_DEFAULT_CH_SUFFIX_GAP))
        ent_gap.pack(side=tk.LEFT, padx=2)

        def _on_slot_pick(*_):
            sel_i = cbo_slot.current()
            target_s = PR_STOCK_CHAPTERS + sel_i
            if target_s < next_ch:
                ent_reuse_sub.delete(0, tk.END)
                ent_reuse_sub.insert(0, str(ui_info["ch_sub_ids"][target_s]))
                ent_reuse_num.delete(0, tk.END)
                ent_reuse_num.insert(0, str(ui_info["ch_num_ids"][target_s]))
                cur_suf = ui_info["ch_suf_ids"][target_s]
                matched_suf = next((idx_p for idx_p, (_, cid_p) in enumerate(PR_CHAPTER_SUFFIX_CHOICES) if cid_p == cur_suf), 0)
                cbo_suf.current(matched_suf)
            else:
                ent_reuse_sub.delete(0, tk.END)
                ent_reuse_num.delete(0, tk.END)
                cbo_suf.current(0)

        cbo_slot.bind("<<ComboboxSelected>>", _on_slot_pick)

        needed_h = max(def_sv + def_sh, def_nv + def_nh)
        notes = [
            "• Synced with ShanaISOHandler SHCH & ShanaScriptCreator Opcode -32: each extended SC.AFS file "
            "(SC[08] = File 9 / Arg 9, SC[09] = File 10 / Arg 10, SC[10] = File 11 / Arg 11, SC[11] = File 12 / Arg 12) "
            "maps 1-to-1 to its own Save/Load title & suffix!",
            "• Tip for 3-part Chapter 10: Once you create your 'Chapter 10' Number cut on SC[09], you can type its Cut # "
            "into 'Or Reuse Cut #' on SC[10] and SC[11] (Secret Ending) so all 3 share one Number graphic while using "
            "different Subtitles or Part Indicators!",
        ]
        if needed_h > pr16_h:
            notes.append(
                f"• Current PR 016 height is {pr16_h}px (default V+H reaches {needed_h}px). "
                "Expand your PR 016 PNG height up to 256x512 in GIMP and import it in Step 3."
            )
        tk.Label(
            frm,
            text="\n".join(notes),
            fg="#4a3800",
            bg="#fff8e1",
            justify=tk.LEFT,
            anchor="w",
            padx=8,
            pady=6,
            wraplength=580,
        ).pack(fill=tk.X, pady=(6, 8))

        def _on_confirm():
            target_ch = PR_STOCK_CHAPTERS + cbo_slot.current()
            r_sub_txt = ent_reuse_sub.get().strip().lstrip("#")
            r_num_txt = ent_reuse_num.get().strip().lstrip("#")
            try:
                reuse_sub = int(r_sub_txt, 0) if r_sub_txt else None
                reuse_num = int(r_num_txt, 0) if r_num_txt else None
                s_box = None if reuse_sub is not None else tuple(int(e.get(), 0) for e in sub_ents)
                n_box = None if reuse_num is not None else tuple(int(e.get(), 0) for e in num_ents)
                gap_val = int(ent_gap.get(), 0)
            except ValueError:
                messagebox.showerror("Invalid Input", "All U, V, W, H, Reuse Cut #, and Gap fields must be integers.", parent=dlg)
                return

            max_y_used = 0
            if s_box is not None:
                if s_box[2] <= 0 or s_box[3] <= 0:
                    messagebox.showerror("Invalid Size", "Subtitle Width/Height must be positive.", parent=dlg)
                    return
                max_y_used = max(max_y_used, s_box[1] + s_box[3])
            if n_box is not None:
                if n_box[2] <= 0 or n_box[3] <= 0:
                    messagebox.showerror("Invalid Size", "Number Width/Height must be positive.", parent=dlg)
                    return
                max_y_used = max(max_y_used, n_box[1] + n_box[3])
            if max_y_used > 512:
                messagebox.showerror("VRAM Ceiling", "PR 016 maximum GS VRAM height is 512px (V + H cannot exceed 512).", parent=dlg)
                return

            suf_idx = max(0, cbo_suf.current())
            suf_lbl, suf_cid = PR_CHAPTER_SUFFIX_CHOICES[suf_idx]

            try:
                slps_mut = bytearray(self.pr_slps_bytes)
                res = append_slps_chapter_cutouts(
                    slps_mut,
                    sub_box=s_box,
                    num_box=n_box,
                    suffix_gap_px=gap_val,
                    chapter_idx=target_ch,
                    suffix_cut_id=suf_cid,
                    reuse_sub_cut_id=reuse_sub,
                    reuse_num_cut_id=reuse_num,
                )
                self._save_mutated_slps(slps_mut)
            except Exception as exc:
                messagebox.showerror("Chapter Save Error", str(exc), parent=dlg)
                return

            dlg.destroy()
            cur_pid, _ = self._current_pr_selection_state()
            if self.scanned_files and cur_pid != 16:
                for idx_f, rec_f in enumerate(self.scanned_files):
                    if rec_f["pr_id"] == 16 and rec_f["is_stitched"]:
                        self.cbo_offsets.current(idx_f)
                        self.on_graphic_select(None, auto_load=True)
                        break
            self._reload_active_cuts(redraw=False)
            for idx_c, c_item in enumerate(self.current_cuts):
                if c_item.get("table") == "master" and c_item.get("id") == res["sub_cut_id"]:
                    self.selected_cut_idx = idx_c
                    self.cbo_cut_piece.current(idx_c)
                    self._populate_cut_coord_entries(c_item)
                    break
            self._redraw_pr_canvas()

            resize_tip = (
                f"\n\nTip: Import a 256x{max(pr16_h, ((max_y_used + 31) // 32) * 32)} PNG into PR 016 in Step 3 "
                "to expand the texture canvas for your new chapter row(s)!"
                if max_y_used > pr16_h
                else ""
            )
            messagebox.showinfo(
                f"SC[{res['chapter_idx']:02d}] (Opcode -32 Arg {res['sc_one_based']}) Configured",
                f"Saved SC[{res['chapter_idx']:02d}] (Opcode -32 Arg = {res['sc_one_based']}, SHCH state = 0x{res['shch_state_byte']:02X}) "
                f"in {os.path.basename(self.pr_slps_path)}!\n\n"
                f"• Subtitle Cut : Master #{res['sub_cut_id']}\n"
                f"• Number Cut   : Master #{res['num_cut_id']}\n"
                f"• Part Suffix  : {suf_lbl} (X-Advance = {res['xadv_px']} px)\n"
                f"• Active SC Slots: {res['chapter_count']}/{SLPS_MAX_CHAPTERS} | Master Cuts: {res['master_cut_count']}/{SLPS_MAX_MASTER_CUTS}"
                f"{resize_tip}",
            )

        btns = tk.Frame(frm)
        btns.pack(fill=tk.X, pady=(4, 0))
        tk.Button(btns, text="Cancel", width=11, command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        tk.Button(
            btns, text="Save Chapter Slot", width=17,
            bg="lightgreen", font=("Segoe UI", 9, "bold"), command=_on_confirm,
        ).pack(side=tk.RIGHT)

        dlg.bind("<Return>", lambda e: _on_confirm())
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        dlg.focus_force()
        self.wait_window(dlg)

    def render_pr_image(self):
        if not self.current_pixels or not self.bin_path:
            return
        bpp_num = 8 if "8bpp" in self.cbo_bpp.get() else 4
        try:
            width = int(self.ent_width.get())
            pal_offset, _ = self._parse_selected_palette_offset()
        except Exception as e:
            messagebox.showerror("Error", f"Invalid render parameters:\n{e}")
            return

        pal_size = 1024 if bpp_num == 8 else 64
        try:
            with open(self.bin_path, "rb") as f:
                f.seek(pal_offset)
                self.current_palette = f.read(pal_size)
            self.current_image = render_pr_rgba_image(self.current_pixels, self.current_palette, width, bpp_num)
            self._redraw_pr_canvas()
        except Exception as e:
            messagebox.showerror("Render Error", str(e))

    def _current_pr_zoom_factor(self) -> int:
        txt = self.cbo_pr_zoom.get().strip()
        if txt.startswith("2"): return 2
        if txt.startswith("3"): return 3
        if txt.startswith("4"): return 4
        return 1

    def _redraw_pr_canvas(self):
        self.pr_canvas.delete("all")
        if self.current_image is None:
            return

        z = self._current_pr_zoom_factor()
        w, h = self.current_image.size
        zw, zh = w * z, h * z
        pad = 16

        disp_img = (
            self.current_image.resize((zw, zh), Image.Resampling.NEAREST)
            if z > 1
            else self.current_image
        )
        self.tk_img = ImageTk.PhotoImage(disp_img)

        # Subtle dark backdrop frame around the sheet boundaries
        self.pr_canvas.create_rectangle(
            pad - 1, pad - 1, pad + zw, pad + zh,
            fill="#18181c", outline="#555560", width=1,
        )
        self.pr_canvas.create_image(pad, pad, image=self.tk_img, anchor="nw")

        # Chunk seam dashed lines (for stitched multi-chunk blocks)
        idx_sel = self.cbo_offsets.current()
        rec = self.scanned_files[idx_sel] if (self.scanned_files and idx_sel != -1) else None
        if self.var_show_pr_seams.get() and rec and rec["is_stitched"]:
            ch_h = rec["chunk_h"]
            if 0 < ch_h < h:
                for sy in range(ch_h, h, ch_h):
                    y_can = pad + sy * z
                    self.pr_canvas.create_line(
                        pad, y_can, pad + zw, y_can,
                        fill="#ff5c5c", dash=(5, 4), width=1,
                    )

        # Cutout bounding boxes
        if self.var_show_pr_cuts.get() and self.current_cuts:
            _, _, y_shift, _, _ = self._resolve_active_cut_spec()
            colors = ["#00e8ff", "#5aff78", "#ff70dc", "#ff9838", "#9cb4ff"]
            for i, c in enumerate(self.current_cuts):
                cu, cv, cw, ch = c["u"], c["v"] - y_shift, c["w"], c["h"]
                if cw <= 0 or ch <= 0:
                    continue
                if cv + ch <= 0 or cv >= h:
                    continue
                is_sel = (i == self.selected_cut_idx)
                col = "#ffe600" if is_sel else colors[i % len(colors)]
                lw = 2 if is_sel else 1
                x0 = pad + cu * z
                y0 = pad + cv * z
                x1 = pad + (cu + cw) * z
                y1 = pad + (cv + ch) * z
                self.pr_canvas.create_rectangle(x0, y0, x1, y1, outline=col, width=lw)
                if z >= 2 or is_sel:
                    self.pr_canvas.create_text(
                        x0 + 2, y0 + 1,
                        text=f"#{c['id']}",
                        anchor="nw",
                        fill=col,
                        font=("Consolas", 8, "bold"),
                    )

        self.pr_canvas.configure(scrollregion=(0, 0, zw + pad * 2, zh + pad * 2))

    def _canvas_to_image_xy(self, event):
        if self.current_image is None:
            return None, None
        z = self._current_pr_zoom_factor()
        pad = 16
        cx = self.pr_canvas.canvasx(event.x)
        cy = self.pr_canvas.canvasy(event.y)
        ix = int((cx - pad) // z)
        iy = int((cy - pad) // z)
        return ix, iy

    def _on_pr_canvas_motion(self, event):
        ix, iy = self._canvas_to_image_xy(event)
        if ix is None or self.current_image is None:
            return
        w, h = self.current_image.size
        if 0 <= ix < w and 0 <= iy < h:
            self.lbl_pr_cursor.config(text=f"X: {ix:3d}, Y: {iy:3d}")
        else:
            self.lbl_pr_cursor.config(text="X: ---, Y: ---")

    def _on_pr_canvas_click(self, event):
        if not self.current_cuts or not self.var_show_pr_cuts.get() or self.current_image is None:
            return
        ix, iy = self._canvas_to_image_xy(event)
        if ix is None:
            return
        _, _, y_shift, _, _ = self._resolve_active_cut_spec()
        vy = iy + y_shift
        # Pick smallest-area cut box containing (ix, vy) so nested slices are easy to click
        hits = []
        for i, c in enumerate(self.current_cuts):
            if c["w"] > 0 and c["h"] > 0 and c["u"] <= ix < c["u"] + c["w"] and c["v"] <= vy < c["v"] + c["h"]:
                hits.append((c["w"] * c["h"], i))
        if hits:
            hits.sort(key=lambda x: x[0])
            best_i = hits[0][1]
            self.selected_cut_idx = best_i
            self.cbo_cut_piece.current(best_i)
            self._populate_cut_coord_entries(self.current_cuts[best_i])
            self._redraw_pr_canvas()

    def _on_pr_canvas_wheel(self, event):
        self.pr_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def export_pr_png(self):
        if not self.current_image:
            messagebox.showerror("Error", "No rendered image available to export.")
            return
        idx = self.cbo_offsets.current()
        rec = self.scanned_files[idx] if (self.scanned_files and idx != -1) else None
        default_name = "pr_graphic.png"
        if rec:
            safe_lbl = re.sub(r"[^A-Za-z0-9]+", "_", rec["block_ref"]["label"]).strip("_")
            pal_suffix = ""
            if len(rec.get("used_pals", [])) > 1:
                try:
                    cur_poff, cur_pid = self._parse_selected_palette_offset()
                    pal_suffix = f"_pal{cur_pid:03d}" if cur_pid is not None else f"_pal0x{cur_poff:X}"
                except Exception:
                    pass
            if rec["is_stitched"]:
                default_name = f"PR_{rec['pr_id']:03d}_{safe_lbl}{pal_suffix}.png"
            else:
                default_name = f"PR_{rec['pr_id']:03d}_sub{rec['sub_idx']:02d}_{safe_lbl}{pal_suffix}.png"

        path = filedialog.asksaveasfilename(
            initialfile=default_name,
            defaultextension=".png",
            filetypes=[("PNG Image", "*.png")],
        )
        if not path:
            return

        try:
            self.current_image.save(path)
            saved_notes = [f"• Sheet PNG: {path}"]

            if self.var_export_gimp_guides.get():
                w, h = self.current_image.size
                ch_h = rec["chunk_h"] if (rec and rec["is_stitched"] and rec["block_ref"]["num_files"] > 1) else 0
                _, _, y_shift, sheet_w, sheet_h = self._resolve_active_cut_spec()

                proc_extra, proc_notes = build_export_only_procedural_cuts(
                    self.current_cuts, sheet_w, sheet_h
                )
                combined_for_export = list(self.current_cuts) + proc_extra

                shifted_cuts = []
                proc_in_slice = 0
                for c in combined_for_export:
                    cv = c["v"] - y_shift
                    if c["w"] > 0 and c["h"] > 0 and (cv + c["h"] > 0) and (cv < h):
                        sc = dict(c)
                        sc["v"] = cv
                        shifted_cuts.append(sc)
                        if sc.get("procedural"):
                            proc_in_slice += 1

                if shifted_cuts or ch_h > 0:
                    stem = os.path.splitext(path)[0]
                    guide_png = f"{stem}_GUIDES.png"
                    guide_svg = f"{stem}_PATHS.svg"
                    guide_json = f"{stem}_cuts.json"
                    ov_img, svg_txt = build_gimp_cutout_guides(w, h, shifted_cuts, chunk_h=ch_h)
                    ov_img.save(guide_png)
                    with open(guide_svg, "w", encoding="utf-8") as sf:
                        sf.write(svg_txt)
                    saved_notes.append(f"• GIMP Guide Layer: {guide_png} (File -> Open as Layers...)")
                    saved_notes.append(f"• GIMP Vector Paths: {guide_svg} (Paths -> Import Path...)")
                    if shifted_cuts:
                        with open(guide_json, "w", encoding="utf-8") as jf:
                            json.dump(shifted_cuts, jf, indent=2)
                        saved_notes.append(f"• Cut Coordinates JSON: {guide_json}")
                    if proc_in_slice > 0 and proc_notes:
                        saved_notes.append(
                            f"\nNote: Automatically added {proc_in_slice} runtime-stepped guide cell(s) "
                            f"(dashed amber boxes) to the exported guide:\n  - " + "\n  - ".join(proc_notes)
                        )

            messagebox.showinfo("Export Complete", "Saved:\n" + "\n".join(saved_notes))
        except Exception as e:
            messagebox.showerror("Export Error", str(e))

    def import_and_inject_pr(self):
        if not self.bin_path or not self.scanned_files:
            messagebox.showerror("Error", "Load and scan PR.BIN first.")
            return
        cbo_idx = self.cbo_offsets.current()
        if cbo_idx == -1:
            return

        rec = self.scanned_files[cbo_idx]
        blk = rec["block_ref"]
        pr_id = blk["pr_id"]
        bpp_num = 8 if "8bpp" in self.cbo_bpp.get() else 4

        try:
            pal_offset, sel_pal_id = self._parse_selected_palette_offset()
            target_w = int(self.ent_width.get())
        except ValueError as e:
            messagebox.showerror("Error", str(e))
            return

        png_path = filedialog.askopenfilename(title="Select Edited PNG to Inject", filetypes=[("PNG Image", "*.png")])
        if not png_path:
            return

        try:
            img = Image.open(png_path).convert("RGBA")
        except Exception as e:
            messagebox.showerror("Image Error", str(e))
            return

        img_w, img_h = img.size
        if img_w != target_w:
            messagebox.showerror(
                "Width Mismatch",
                f"PNG width is {img_w}px, but this PR.BIN graphic expects width {target_w}px.\n"
                "Resize/crop the PNG width before injecting.",
            )
            return

        rebuild_pal = bool(self.var_update_pr_pal.get())
        if rebuild_pal:
            shared = (
                next((p["shared_count"] for p in self.pr_palettes if p["pal_id"] == sel_pal_id), 0)
                if sel_pal_id is not None
                else 0
            )
            multi_pal_cnt = len(rec.get("used_pals", []))
            warn_lines = []
            if shared > 1:
                warn_lines.append(f"• Palette {sel_pal_id} (0x{pal_offset:X}) is shared across {shared} PR.BIN sheets.")
            if multi_pal_cnt > 1:
                warn_lines.append(
                    f"• This graphic uses {multi_pal_cnt} different palettes on the same pixel indices; "
                    "re-indexing pixels to a newly built palette can shift colors when the game swaps to its other palette(s)."
                )
            if warn_lines:
                proceed_pal = messagebox.askyesno(
                    "Shared / Multi-Palette Warning",
                    "\n".join(warn_lines)
                    + "\n\nRebuild and overwrite this palette anyway? "
                    "(Click No to auto-quantize safely against existing palette colors.)",
                )
                if not proceed_pal:
                    rebuild_pal = False

        dims_changed = False
        new_total_h = blk["total_h"]
        new_chunk_h = blk["chunk_h"]
        new_num_chunks = blk["num_files"]
        is_stitched = rec["is_stitched"]
        sub_idx_target = rec["sub_idx"]

        if is_stitched:
            if img_h != blk["total_h"]:
                if not blk["dedicated_desc"] or not blk["desc_va"]:
                    messagebox.showerror(
                        "Height Mismatch",
                        f"PNG height is {img_h}px, but PR {pr_id:03d} requires {blk['total_h']}px "
                        "(this block shares a multi-entry SLPS descriptor and cannot change height).",
                    )
                    return
                if img_h > blk["max_vram_h"]:
                    messagebox.showerror(
                        "VRAM Limit Exceeded",
                        f"PNG height ({img_h}px) exceeds the safe GS VRAM ceiling ({blk['max_vram_h']}px) "
                        f"for PR {pr_id:03d}.",
                    )
                    return
                if (img_h % new_num_chunks) != 0:
                    messagebox.showerror(
                        "Chunk Division Error",
                        f"New height ({img_h}px) must be divisible by chunk count ({new_num_chunks}).",
                    )
                    return
                if not self.pr_slps_bytes:
                    messagebox.showwarning(
                        "SLPS_255.99 Required for Resize",
                        f"Resizing PR {pr_id:03d} from {blk['total_h']}px to {img_h}px requires updating "
                        f"PrVramUploadDesc (0x{blk['desc_va']:08X}) in SLPS_255.99.\n\n"
                        "Please select SLPS_255.99 now.",
                    )
                    self.select_pr_slps()
                    if not self.pr_slps_bytes:
                        return
                confirm_h = messagebox.askyesno(
                    "Confirm Sheet Height Change",
                    f"Resize PR {pr_id:03d} ({blk['label']}) from {target_w}x{blk['total_h']} to {target_w}x{img_h}?\n\n"
                    f"This will also update PrVramUploadDesc @ 0x{blk['desc_va']:08X} in SLPS_255.99.",
                )
                if not confirm_h:
                    return
                dims_changed = True
                new_total_h = img_h
                new_chunk_h = img_h // new_num_chunks
        else:
            if img_h != rec["chunk_h"]:
                messagebox.showerror(
                    "Sub-Chunk Height Mismatch",
                    f"PNG height is {img_h}px, but this sub-chunk expects {rec['chunk_h']}px.\n"
                    "(Switch to 'Stitched Blocks' mode to resize expandable full sheets.)",
                )
                return

        bin_path = self.bin_path
        subs_snap = [dict(s) for s in blk["subs"]]
        pal_slot_len = 0x400 if bpp_num == 8 else 0x100

        def _worker():
            with open(bin_path, "rb") as f:
                pr_data = bytearray(f.read())

            orig_pal_bytes = bytes(pr_data[pal_offset : pal_offset + pal_slot_len])
            orig_comp_slots = []
            chunk_pairs = []
            for sub in subs_snap:
                slot_b = bytes(pr_data[sub["abs_offset"] : sub["abs_offset"] + sub["max_size"]])
                orig_comp_slots.append(slot_b)
                usz = struct.unpack_from("<I", slot_b, 0)[0]
                chunk_pairs.append((slot_b, usz))
            orig_raw_chunks = parallel_decompress_vridge_chunks(chunk_pairs)

            if is_stitched:
                full_raw, new_pal_slot, used_cols = quantize_rgba_to_pr_raw(
                    img, orig_pal_bytes, bpp_num, rebuild_palette=rebuild_pal
                )
                bytes_per_chunk = (target_w * new_chunk_h) if bpp_num == 8 else ((target_w * new_chunk_h) // 2)
                new_raw_chunks = [
                    full_raw[k * bytes_per_chunk : (k + 1) * bytes_per_chunk]
                    for k in range(new_num_chunks)
                ]
            else:
                sub_raw, new_pal_slot, used_cols = quantize_rgba_to_pr_raw(
                    img, orig_pal_bytes, bpp_num, rebuild_palette=rebuild_pal
                )
                new_raw_chunks = list(orig_raw_chunks)
                new_raw_chunks[sub_idx_target] = sub_raw

            if new_pal_slot is not None:
                pr_data[pal_offset : pal_offset + len(new_pal_slot)] = new_pal_slot

            unpadded_blk, needed_alloc = build_pr_lzss_block_bytes(
                new_raw_chunks,
                orig_raw_chunks=None if dims_changed else orig_raw_chunks,
                orig_comp_slots=None if dims_changed else orig_comp_slots,
            )
            return pr_data, new_raw_chunks, used_cols, unpadded_blk, needed_alloc

        def _on_done(result):
            pr_data, new_raw_chunks, used_cols, unpadded_blk, needed_alloc = result
            b_start = blk["block_start"]
            b_next = blk["block_next"]
            cur_alloc = b_next - b_start

            pr_bak = bin_path + ".bak"
            if not os.path.exists(pr_bak):
                shutil.copy2(bin_path, pr_bak)

            if needed_alloc <= cur_alloc and not dims_changed:
                padded_blk = unpadded_blk.ljust(cur_alloc, b"\x00")
                pr_data[b_start : b_next] = padded_blk
                tmp_pr = bin_path + ".tmp"
                with open(tmp_pr, "wb") as f:
                    f.write(pr_data)
                os.replace(tmp_pr, bin_path)

                self.scan_pr_archive(quiet=True, populate=False)
                self._populate_pr_dropdown(auto_load=True, preserve_pr_id=pr_id, preserve_pal_offset=pal_offset)
                messagebox.showinfo(
                    "Injected In-Place",
                    f"Injected {os.path.basename(png_path)} into PR {pr_id:03d} ({blk['label']})!\n\n"
                    f"Quantized to Palette: 0x{pal_offset:X} | Block used: 0x{len(unpadded_blk):X} / 0x{cur_alloc:X} B | Colors used: {used_cols}",
                )
                return

            if not self.pr_slps_bytes or not self.pr_slps_path:
                messagebox.showwarning(
                    "SLPS_255.99 Required for Block Expansion",
                    f"Compressed block requires 0x{needed_alloc:X} B (currently allocated 0x{cur_alloc:X} B).\n"
                    "Expanding PR.BIN shifts subsequent offsets in SLPS_255.99 (0x00238900) and bumps the heap cap.\n\n"
                    "Please select SLPS_255.99 to continue.",
                )
                self.select_pr_slps()
                if not self.pr_slps_bytes or not self.pr_slps_path:
                    return

            slps_mut = bytearray(self.pr_slps_bytes)
            slps_offs, _, slps_segs = read_slps_pr_offsets(slps_mut)
            if slps_offs[pr_id] != b_start or slps_offs[pr_id + 1] != b_next:
                raise ValueError(
                    f"SLPS PR offset mismatch for PR {pr_id:03d}: SLPS has "
                    f"0x{slps_offs[pr_id]:X}..0x{slps_offs[pr_id+1]:X}, PR.BIN scan had 0x{b_start:X}..0x{b_next:X}."
                )

            final_alloc = max(cur_alloc, needed_alloc)
            delta_bytes = final_alloc - cur_alloc
            padded_blk = unpadded_blk.ljust(final_alloc, b"\x00")
            new_pr_data = bytearray(pr_data[:b_start]) + padded_blk + pr_data[b_next:]
            if len(new_pr_data) % 0x800:
                new_pr_data.extend(b"\x00" * (0x800 - (len(new_pr_data) % 0x800)))

            fo_tbl = elf_vaddr_to_file(PR_SLPS_OFFSET_TABLE_VA, slps_segs)
            if delta_bytes != 0:
                for eid in range(pr_id + 1, PR_SLPS_TOTAL_ENTRIES):
                    old_val = struct.unpack_from("<I", slps_mut, fo_tbl + eid * 4)[0]
                    struct.pack_into("<I", slps_mut, fo_tbl + eid * 4, old_val + delta_bytes)

            old_pr_len = len(pr_data)
            new_pr_len = len(new_pr_data)
            fo_lui = elf_vaddr_to_file(PR_SLPS_HEAP_LUI_VA, slps_segs)
            fo_ori = elf_vaddr_to_file(PR_SLPS_HEAP_ORI_VA, slps_segs)
            if fo_lui is not None and fo_ori is not None:
                w_lui = (struct.unpack_from("<I", slps_mut, fo_lui)[0] & 0xFFFF0000) | ((new_pr_len >> 16) & 0xFFFF)
                w_ori = (struct.unpack_from("<I", slps_mut, fo_ori)[0] & 0xFFFF0000) | (new_pr_len & 0xFFFF)
                struct.pack_into("<I", slps_mut, fo_lui, w_lui)
                struct.pack_into("<I", slps_mut, fo_ori, w_ori)

            arc_patched = sync_slps_archive_descriptor_size(slps_mut, "pr.bin", old_pr_len, new_pr_len)
            desc_note = ("\nSynced 0x00237980 archive descriptor: " + ", ".join(arc_patched)) if arc_patched else ""
            if dims_changed and blk["desc_va"]:
                fo_desc = elf_vaddr_to_file(blk["desc_va"], slps_segs)
                if fo_desc is None:
                    raise ValueError(f"Could not resolve PrVramUploadDesc @ 0x{blk['desc_va']:08X} in SLPS.")
                tot_raw_b = sum(len(c) for c in new_raw_chunks)
                chk_raw_b = len(new_raw_chunks[0])
                struct.pack_into("<IIHH", slps_mut, fo_desc + 0x00, tot_raw_b, chk_raw_b, new_total_h, new_chunk_h)
                struct.pack_into("<HH", slps_mut, fo_desc + 0x16, target_w, new_total_h)
                desc_note += f"\nUpdated PrVramUploadDesc @ 0x{blk['desc_va']:08X} -> {target_w}x{new_total_h} (0x{tot_raw_b:X} B)."

            slps_bak = self.pr_slps_path + ".bak"
            if not os.path.exists(slps_bak):
                shutil.copy2(self.pr_slps_path, slps_bak)

            tmp_pr = bin_path + ".tmp"
            with open(tmp_pr, "wb") as f:
                f.write(new_pr_data)
            os.replace(tmp_pr, bin_path)

            tmp_slps = self.pr_slps_path + ".tmp"
            with open(tmp_slps, "wb") as f:
                f.write(slps_mut)
            os.replace(tmp_slps, self.pr_slps_path)

            shifted_pal_off = pal_offset + delta_bytes if pal_offset > b_start else pal_offset
            self._load_pr_slps_from_path(self.pr_slps_path, quiet=True)
            self.scan_pr_archive(quiet=True, populate=False)
            self._populate_pr_dropdown(auto_load=True, preserve_pr_id=pr_id, preserve_pal_offset=shifted_pal_off)

            messagebox.showinfo(
                "PR.BIN & SLPS_255.99 Updated",
                f"Injected {os.path.basename(png_path)} into PR {pr_id:03d} ({blk['label']})!\n\n"
                f"Block Alloc: 0x{cur_alloc:X} -> 0x{final_alloc:X} B (+0x{delta_bytes:X} B / +{delta_bytes // 0x800} sectors)\n"
                f"PR.BIN Size: 0x{new_pr_len:X} B (SLPS heap cap & 0x00238900 offsets synced){desc_note}",
            )

        self.run_bg_task(
            f"Quantizing & compressing PR {pr_id:03d} ({new_num_chunks} chunk{'s' if new_num_chunks != 1 else ''})",
            _worker,
            _on_done,
            error_title="Injection Error",
        )

    # ------------------------------------------
    # TAB 2: BACKGROUNDS (BK.AFS / .obj Extract & Repack)
    # ------------------------------------------
    def init_bg_tab(self):
        self.bg_ext_afs = None
        self.bg_pk_afs = None

        bg_notebook = ttk.Notebook(self.tab_bg)
        bg_notebook.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.bg_ext_frame = ttk.Frame(bg_notebook)
        self.bg_pk_frame = ttk.Frame(bg_notebook)

        bg_notebook.add(self.bg_ext_frame, text="Extract Background (BK.AFS / .obj)")
        bg_notebook.add(self.bg_pk_frame, text="Repack / Inject Background (BK.AFS / .obj)")

        # --- SUB-TAB 1: EXTRACT ---
        f_ext = tk.LabelFrame(self.bg_ext_frame, text="Extract Background from BK.AFS or Standalone .obj to PNG", padx=10, pady=10)
        f_ext.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        tk.Label(f_ext, text="BK.AFS Archive:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_bg_ext_afs = tk.Entry(f_ext, width=50, state="readonly")
        self.ent_bg_ext_afs.grid(row=0, column=1, padx=5, sticky="ew")
        bg_ext_afs_btns = tk.Frame(f_ext)
        bg_ext_afs_btns.grid(row=0, column=2, sticky="w")
        tk.Button(bg_ext_afs_btns, text="Import .AFS...", bg="lightsteelblue", command=self._browse_bg_ext_afs).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(bg_ext_afs_btns, text="Clear", command=self._clear_bg_ext_afs).pack(side=tk.LEFT)

        self.lbl_bg_ext_afs_file = tk.Label(f_ext, text="File in BK.AFS:")
        self.cbo_bg_ext_afs_files = ttk.Combobox(f_ext, state="readonly", width=48)

        tk.Label(f_ext, text="Or Standalone .obj:").grid(row=2, column=0, sticky="e", pady=5)
        self.ent_bg_ext_obj = tk.Entry(f_ext, width=50)
        self.ent_bg_ext_obj.grid(row=2, column=1, padx=5, sticky="ew")
        tk.Button(f_ext, text="Browse...", command=self._browse_bg_ext_obj).grid(row=2, column=2, sticky="w")

        tk.Label(f_ext, text="Canvas Width (Pixels):").grid(row=3, column=0, sticky="e", pady=5)
        self.ent_bg_ext_width = tk.Entry(f_ext, width=15)
        self.ent_bg_ext_width.insert(0, "640")
        self.ent_bg_ext_width.grid(row=3, column=1, sticky="w", padx=5)

        tk.Button(
            f_ext, text="Extract Background PNG", command=self.extract_background,
            bg="lightblue", font=("Arial", 10, "bold")
        ).grid(row=4, column=1, pady=20)
        f_ext.columnconfigure(1, weight=1)

        # --- SUB-TAB 2: REPACK / INJECT ---
        f_pk = tk.LabelFrame(self.bg_pk_frame, text="Build Background OBJ from PNG & Inject into BK.AFS (No Donor Required)", padx=10, pady=10)
        f_pk.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        tk.Label(f_pk, text="Background PNG Image:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_bg_png = tk.Entry(f_pk, width=50)
        self.ent_bg_png.grid(row=0, column=1, padx=5, sticky="ew")
        tk.Button(f_pk, text="Browse...", command=lambda: self.browse_file(self.ent_bg_png, [("PNG Image", "*.png")])).grid(row=0, column=2, sticky="w")

        tk.Label(f_pk, text="Target BK.AFS (Optional):").grid(row=1, column=0, sticky="e", pady=5)
        self.ent_bg_pk_afs = tk.Entry(f_pk, width=50, state="readonly")
        self.ent_bg_pk_afs.grid(row=1, column=1, padx=5, sticky="ew")
        bg_pk_afs_btns = tk.Frame(f_pk)
        bg_pk_afs_btns.grid(row=1, column=2, sticky="w")
        tk.Button(bg_pk_afs_btns, text="Import .AFS...", bg="lightsteelblue", command=self._browse_bg_pk_afs).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(bg_pk_afs_btns, text="Clear", command=self._clear_bg_pk_afs).pack(side=tk.LEFT)

        self.lbl_bg_pk_afs_file = tk.Label(f_pk, text="Target File in AFS:")
        self.cbo_bg_pk_afs_files = ttk.Combobox(f_pk, state="readonly", width=48)

        tk.Label(f_pk, text="Standalone Output .obj:").grid(row=3, column=0, sticky="e", pady=5)
        self.ent_bg_out = tk.Entry(f_pk, width=50)
        self.ent_bg_out.grid(row=3, column=1, padx=5, sticky="ew")
        tk.Button(f_pk, text="Browse...", command=lambda: self.browse_save(self.ent_bg_out, [("OBJ Files", "*.obj")])).grid(row=3, column=2, sticky="w")

        tk.Button(
            f_pk, text="Build / Inject Background OBJ", command=self.repack_background,
            bg="lightgreen", font=("Arial", 11, "bold")
        ).grid(row=4, column=1, pady=20)
        f_pk.columnconfigure(1, weight=1)

    def _set_readonly_entry(self, entry_widget, value: str):
        entry_widget.config(state=tk.NORMAL)
        entry_widget.delete(0, tk.END)
        entry_widget.insert(0, value)
        entry_widget.config(state="readonly")

    def _format_afs_items(self, afs: AFSArchive, tags=None):
        items = []
        for i, ent in enumerate(afs.entries):
            t_str = f" [{tags[i]}]" if tags and i < len(tags) and tags[i] else ""
            items.append(f"[{i:03d}] {ent['name']} ({format_file_size(ent['size'])}){t_str}")
        return items

    def _browse_bg_ext_afs(self):
        p = filedialog.askopenfilename(title="Select BK.AFS Archive", filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")])
        if not p:
            return
        try:
            afs = AFSArchive(p)
            if not afs.entries:
                raise ValueError("Selected AFS archive contains no files.")
            self.bg_ext_afs = afs
            self._set_readonly_entry(self.ent_bg_ext_afs, p)
            self.ent_bg_ext_obj.delete(0, tk.END)
            self.cbo_bg_ext_afs_files["values"] = self._format_afs_items(afs)
            self.cbo_bg_ext_afs_files.current(0)
            self.lbl_bg_ext_afs_file.grid(row=1, column=0, sticky="e", pady=5)
            self.cbo_bg_ext_afs_files.grid(row=1, column=1, sticky="ew", padx=5)
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e))

    def _clear_bg_ext_afs(self):
        self.bg_ext_afs = None
        self._set_readonly_entry(self.ent_bg_ext_afs, "")
        self.cbo_bg_ext_afs_files["values"] = []
        self.cbo_bg_ext_afs_files.set("")
        self.lbl_bg_ext_afs_file.grid_forget()
        self.cbo_bg_ext_afs_files.grid_forget()

    def _browse_bg_ext_obj(self):
        p = filedialog.askopenfilename(filetypes=[("OBJ Files", "*.obj"), ("All Files", "*.*")])
        if p:
            self._clear_bg_ext_afs()
            self.ent_bg_ext_obj.delete(0, tk.END)
            self.ent_bg_ext_obj.insert(0, p)

    def _browse_bg_pk_afs(self):
        p = filedialog.askopenfilename(title="Select Target BK.AFS Archive", filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")])
        if not p:
            return
        try:
            afs = AFSArchive(p)
            if not afs.entries:
                raise ValueError("Selected AFS archive contains no files.")
            self.bg_pk_afs = afs
            self._set_readonly_entry(self.ent_bg_pk_afs, p)
            self.cbo_bg_pk_afs_files["values"] = self._format_afs_items(afs)
            self.cbo_bg_pk_afs_files.current(0)
            self.lbl_bg_pk_afs_file.grid(row=2, column=0, sticky="e", pady=5)
            self.cbo_bg_pk_afs_files.grid(row=2, column=1, sticky="ew", padx=5)
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e))

    def _clear_bg_pk_afs(self):
        self.bg_pk_afs = None
        self._set_readonly_entry(self.ent_bg_pk_afs, "")
        self.cbo_bg_pk_afs_files["values"] = []
        self.cbo_bg_pk_afs_files.set("")
        self.lbl_bg_pk_afs_file.grid_forget()
        self.cbo_bg_pk_afs_files.grid_forget()

    def extract_background(self):
        try:
            width = int(self.ent_bg_ext_width.get())
        except ValueError:
            messagebox.showerror("Error", "Invalid canvas width.")
            return

        if self.bg_ext_afs is not None:
            idx = self.cbo_bg_ext_afs_files.current()
            if idx < 0 or idx >= len(self.bg_ext_afs.entries):
                messagebox.showerror("Error", "Select a file from the BK.AFS dropdown.")
                return
            ent = self.bg_ext_afs.entries[idx]
            stem = os.path.splitext(ent["name"])[0]
            out_png = filedialog.asksaveasfilename(
                title=f"Save Extracted PNG for [{idx:03d}] {ent['name']}",
                initialfile=f"{stem}.png",
                defaultextension=".png",
                filetypes=[("PNG Image", "*.png")],
            )
            if not out_png:
                return
            afs_ref = self.bg_ext_afs
            ent_name = ent["name"]

            def _worker_afs():
                data = afs_ref.read_entry(idx)
                return extract_vridge_indexed_png(data, width, 0x1800, out_png)

            def _done_afs(res):
                w, h, nsec = res
                messagebox.showinfo(
                    "Success",
                    f"Extracted [{idx:03d}] {ent_name} ({w}x{h}, {nsec} chunks) as 256-color indexed PNG!\n"
                    f"Saved to: {out_png}",
                )

            self.run_bg_task(f"Extracting [{idx:03d}] {ent_name}", _worker_afs, _done_afs, error_title="Extraction Error")
            return

        obj_path = self.ent_bg_ext_obj.get().strip()
        if not obj_path:
            messagebox.showerror("Error", "Please import a BK.AFS archive or select a standalone background .obj file.")
            return
        out_png = os.path.splitext(obj_path)[0] + ".png"

        def _worker_obj():
            with open(obj_path, "rb") as f:
                data = f.read()
            return extract_vridge_indexed_png(data, width, 0x1800, out_png)

        def _done_obj(res):
            w, h, nsec = res
            messagebox.showinfo(
                "Success",
                f"Extracted 256-color indexed background ({w}x{h}, {nsec} chunks) successfully!\n"
                f"Saved to: {out_png}",
            )

        self.run_bg_task(f"Extracting {os.path.basename(obj_path)}", _worker_obj, _done_obj, error_title="Extraction Error")

    def repack_background(self):
        png_path = self.ent_bg_png.get().strip()
        output_path = self.ent_bg_out.get().strip()

        if not png_path:
            messagebox.showerror("Error", "Please select a Background PNG image.")
            return
        if self.bg_pk_afs is None and not output_path:
            messagebox.showerror("Error", "Please import a target BK.AFS archive or specify a Standalone Output .obj path.")
            return

        def _worker():
            return build_vridge_indexed_obj(png_path, table_base=0x1800)

        def _on_done(result):
            obj_bytes, info = result
            out_p = output_path
            default_name = os.path.splitext(os.path.basename(png_path))[0] + ".obj"

            if self.bg_pk_afs is not None:
                sel_idx = self.cbo_bg_pk_afs_files.current()
                action, append_name, _ = self._prompt_afs_inject_dialog(
                    self.bg_pk_afs, sel_idx, obj_bytes, default_ext=".obj"
                )
                if action == "cancel":
                    return
                if action == "replace":
                    ent = self.bg_pk_afs.entries[sel_idx]
                    self.bg_pk_afs.replace_entry_and_save(sel_idx, obj_bytes, make_backup=True)
                    self.cbo_bg_pk_afs_files["values"] = self._format_afs_items(self.bg_pk_afs)
                    self.cbo_bg_pk_afs_files.current(sel_idx)
                    messagebox.showinfo(
                        "AFS Updated",
                        f"Built and reinserted background into {os.path.basename(self.bg_pk_afs.path)}!\n\n"
                        f"Slot: [{sel_idx:03d}] {ent['name']} ({len(obj_bytes):,} bytes)\n"
                        f"Size: {info['width']}x{info['height']} | Chunks: {info['num_sections']} | Colors: {info['colors']}/256",
                    )
                    return
                if action == "append":
                    new_idx = self.bg_pk_afs.append_entry_and_save(append_name, obj_bytes, make_backup=True)
                    new_ent = self.bg_pk_afs.entries[new_idx]
                    self.cbo_bg_pk_afs_files["values"] = self._format_afs_items(self.bg_pk_afs)
                    self.cbo_bg_pk_afs_files.current(new_idx)
                    messagebox.showinfo(
                        "Appended to AFS",
                        f"Built and appended new background to {os.path.basename(self.bg_pk_afs.path)}!\n\n"
                        f"New Slot: [{new_idx:03d}] {new_ent['name']} ({len(obj_bytes):,} bytes)\n"
                        f"Total Files: {len(self.bg_pk_afs.entries)}\n"
                        f"Size: {info['width']}x{info['height']} | Chunks: {info['num_sections']} | Colors: {info['colors']}/256",
                    )
                    return
                if sel_idx is not None and 0 <= sel_idx < len(self.bg_pk_afs.entries):
                    default_name = self.bg_pk_afs.entries[sel_idx]["name"]

            if not out_p:
                out_p = filedialog.asksaveasfilename(
                    title="Save Background .obj As...",
                    initialfile=default_name,
                    defaultextension=".obj",
                    filetypes=[("OBJ Files", "*.obj"), ("All Files", "*.*")],
                )
                if not out_p:
                    return

            with open(out_p, "wb") as f:
                f.write(obj_bytes)
            messagebox.showinfo(
                "Success",
                f"Background OBJ built successfully!\n"
                f"Size: {info['width']}x{info['height']} | Chunks: {info['num_sections']} | Colors: {info['colors']}/256\n"
                f"Saved to: {out_p}",
            )

        self.run_bg_task(
            f"Compressing background {os.path.basename(png_path)}",
            _worker,
            _on_done,
            error_title="Background Build Error",
        )

    # ------------------------------------------
    # TAB 3: CHARACTERS SP/BU (Unscramble & Create/Inject)
    # ------------------------------------------
    def init_chr_tab(self):
        self.chr_unscr_afs = None
        self.chr_new_afs = None
        self._last_built_chr_size = None

        container = ttk.Notebook(self.tab_chr)
        container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.chr_unscramble_frame = ttk.Frame(container)
        self.chr_create_frame = ttk.Frame(container)

        container.add(self.chr_unscramble_frame, text="Unscramble Character (SP/BU.AFS)")
        container.add(self.chr_create_frame, text="Create / Inject Custom Sprite (SP/BU.AFS)")

        # --- SUB-TAB 1: UNSCRAMBLE CHARACTER ---
        f_unscr = tk.LabelFrame(self.chr_unscramble_frame, text="Unscramble SP/BU .AFS Entry or .obj into Screen-Aligned Body & Expressions PNGs", padx=10, pady=10)
        f_unscr.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        tk.Label(f_unscr, text="SP/BU .AFS Archive:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_unscr_afs = tk.Entry(f_unscr, width=50, state="readonly")
        self.ent_unscr_afs.grid(row=0, column=1, padx=5, sticky="ew")
        unscr_afs_btns = tk.Frame(f_unscr)
        unscr_afs_btns.grid(row=0, column=2, sticky="w")
        tk.Button(unscr_afs_btns, text="Import .AFS...", bg="lightsteelblue", command=self._browse_unscr_afs).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(unscr_afs_btns, text="Clear", command=self._clear_unscr_afs).pack(side=tk.LEFT)

        self.lbl_unscr_afs_file = tk.Label(f_unscr, text="File in AFS:")
        self.cbo_unscr_afs_files = ttk.Combobox(f_unscr, state="readonly", width=48)

        tk.Label(f_unscr, text="Or Standalone .obj:").grid(row=2, column=0, sticky="e", pady=5)
        self.ent_unscr_obj = tk.Entry(f_unscr, width=50)
        self.ent_unscr_obj.grid(row=2, column=1, padx=5, sticky="ew")
        tk.Button(f_unscr, text="Browse...", command=self._browse_unscr_obj).grid(row=2, column=2, sticky="w")

        tk.Label(f_unscr, text="Override Atlas PNG (Optional):").grid(row=3, column=0, sticky="e", pady=5)
        self.ent_unscr_atlas = tk.Entry(f_unscr, width=50)
        self.ent_unscr_atlas.grid(row=3, column=1, padx=5, sticky="ew")
        tk.Button(f_unscr, text="Browse...", command=lambda: self.browse_file(self.ent_unscr_atlas, [("PNG Image", "*.png")])).grid(row=3, column=2, sticky="w")

        unscr_opts = tk.Frame(f_unscr)
        unscr_opts.grid(row=4, column=1, sticky="w", pady=6)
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

        tk.Button(
            f_unscr, text="Unscramble Character Assets", command=self.unscramble_character,
            bg="khaki", font=("Arial", 10, "bold")
        ).grid(row=5, column=1, pady=16)
        f_unscr.columnconfigure(1, weight=1)

        # --- SUB-TAB 2: CREATE / INJECT CUSTOM SPRITE ---
        self._build_chr_create_ui(self.chr_create_frame)

    def _browse_unscr_afs(self):
        p = filedialog.askopenfilename(title="Select SP.AFS or BU.AFS Archive", filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")])
        if not p:
            return
        try:
            afs = AFSArchive(p)
            if not afs.entries:
                raise ValueError("Selected AFS archive contains no files.")
            self.chr_unscr_afs = afs
            self._set_readonly_entry(self.ent_unscr_afs, p)
            self.ent_unscr_obj.delete(0, tk.END)
            self.cbo_unscr_afs_files["values"] = self._format_afs_items(afs)
            self.cbo_unscr_afs_files.current(0)
            self.lbl_unscr_afs_file.grid(row=1, column=0, sticky="e", pady=5)
            self.cbo_unscr_afs_files.grid(row=1, column=1, sticky="ew", padx=5)
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e))

    def _clear_unscr_afs(self):
        self.chr_unscr_afs = None
        self._set_readonly_entry(self.ent_unscr_afs, "")
        self.cbo_unscr_afs_files["values"] = []
        self.cbo_unscr_afs_files.set("")
        self.lbl_unscr_afs_file.grid_forget()
        self.cbo_unscr_afs_files.grid_forget()

    def _browse_unscr_obj(self):
        p = filedialog.askopenfilename(filetypes=[("OBJ Files", "*.obj"), ("All Files", "*.*")])
        if p:
            self._clear_unscr_afs()
            self.ent_unscr_obj.delete(0, tk.END)
            self.ent_unscr_obj.insert(0, p)

    def unscramble_character(self):
        atlas_path = self.ent_unscr_atlas.get().strip()
        full_canvas_opt = bool(self.var_unscr_full_canvas.get())
        save_atlas_opt = bool(self.var_unscr_save_atlas.get())

        if self.chr_unscr_afs is not None:
            idx = self.cbo_unscr_afs_files.current()
            if idx < 0 or idx >= len(self.chr_unscr_afs.entries):
                messagebox.showerror("Error", "Select a file from the SP/BU AFS dropdown.")
                return
            ent = self.chr_unscr_afs.entries[idx]
            out_dir = filedialog.askdirectory(title=f"Select Output Folder for [{idx:03d}] {ent['name']} PNGs")
            if not out_dir:
                return
            afs_ref = self.chr_unscr_afs
            base_name = os.path.join(out_dir, os.path.splitext(ent["name"])[0])
            read_fn = lambda: afs_ref.read_entry(idx)
            task_lbl = f"Unscrambling [{idx:03d}] {ent['name']}"
        else:
            obj_path = self.ent_unscr_obj.get().strip()
            if not obj_path:
                messagebox.showerror("Error", "Please import an SP/BU .AFS archive or select a standalone Character .obj file.")
                return
            base_name = os.path.splitext(obj_path)[0]
            def read_fn():
                with open(obj_path, "rb") as f:
                    return f.read()
            task_lbl = f"Unscrambling {os.path.basename(obj_path)}"

        def _worker():
            data = read_fn()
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
                if raw_y == -1:
                    continue
                src_x = (i % vram_cols) * tile_w
                src_y = (i // vram_cols) * tile_h + base_y_offset
                if src_x + tile_w > atlas.width or src_y + tile_h > atlas.height:
                    continue

                dest_x = raw_x // 16
                dest_y = raw_y // 8
                tile = atlas.crop((src_x, src_y, src_x + tile_w, src_y + tile_h))

                crop_l = max(0, -dest_x)
                crop_t = max(0, -dest_y)
                crop_r = min(tile_w, 640 - dest_x)
                crop_b = min(tile_h, 448 - dest_y)
                if crop_r > crop_l and crop_b > crop_t:
                    sub = tile.crop((crop_l, crop_t, crop_r, crop_b))
                    body_canvas.alpha_composite(sub, (dest_x + crop_l, dest_y + crop_t))
                    drawn_tiles += 1

            bbox = body_canvas.getbbox()
            if not full_canvas_opt and bbox:
                body_canvas = body_canvas.crop(bbox)

            body_out = f"{base_name}_BODY.png"
            body_canvas.save(body_out)
            saved_list = [f"- {body_out} ({body_canvas.width}x{body_canvas.height})"]

            if base_y_offset > 0:
                expr_h = min(base_y_offset, atlas.height)
                expr_canvas = atlas.crop((0, 0, atlas.width, expr_h))
                expr_out = f"{base_name}_EXPRESSIONS.png"
                expr_canvas.save(expr_out)
                saved_list.append(f"- {expr_out} ({expr_canvas.width}x{expr_canvas.height})")

            if save_atlas_opt:
                atlas_out = f"{base_name}_ATLAS.png"
                atlas.save(atlas_out)
                saved_list.append(f"- {atlas_out} ({atlas.width}x{atlas.height})")

            bbox_note = f"Visible Bounds: ({bbox[0]}, {bbox[1]}) to ({bbox[2]}, {bbox[3]})" if bbox else "Visible Bounds: Empty"
            return (
                f"Unscrambled {drawn_tiles} tiles ({tile_w}x{tile_h}) | VRAM: {vram_w}x{meta['vram_h']} | Anchor +0x1A: 0x{meta['anchor_1a']:04X}\n"
                f"{bbox_note}\n\nSaved:\n" + "\n".join(saved_list)
            )

        self.run_bg_task(task_lbl, _worker, lambda msg: messagebox.showinfo("Success", msg), error_title="Unscramble Error")

    def _build_chr_create_ui(self, parent):
        # 0. Target SLPS_255.99 Executable
        f_slps = tk.LabelFrame(parent, text="0. Target SLPS_255.99 (Auto-Patch Eye/Mouth & AFS Sector Tables)", padx=8, pady=5)
        f_slps.pack(fill=tk.X, padx=10, pady=(6, 4))

        sr0 = tk.Frame(f_slps)
        sr0.pack(fill=tk.X, pady=2)
        tk.Label(sr0, text="SLPS_255.99:").pack(side=tk.LEFT)
        self.ent_slps_path = tk.Entry(sr0, width=26)
        self.ent_slps_path.pack(side=tk.LEFT, padx=5, fill=tk.X, expand=True)
        self.ent_slps_path.bind("<Return>", self._on_chr_slps_entry_commit)
        self.ent_slps_path.bind("<FocusOut>", self._on_chr_slps_entry_commit)
        tk.Button(sr0, text="Browse...", command=self._browse_slps_file, bg="lightsteelblue").pack(side=tk.LEFT, padx=2)
        tk.Button(sr0, text="Unlink", command=self.clear_pr_slps).pack(side=tk.LEFT, padx=(2, 4))
        tk.Button(sr0, text="Load ID from SLPS", command=self.load_sprite_entry_from_slps, bg="lightblue").pack(side=tk.LEFT, padx=3)
        tk.Button(sr0, text="Find by Pose", command=self.find_sprite_ids_by_pose, bg="lightcyan").pack(side=tk.LEFT, padx=3)
        tk.Button(sr0, text="Write Entry to SLPS", command=self.write_sprite_entry_to_slps, bg="gold").pack(side=tk.LEFT, padx=3)
        tk.Button(sr0, text="Append New ID to SLPS", command=self.append_sprite_entry_to_slps, bg="lightgreen").pack(side=tk.LEFT, padx=3)

        sr1 = tk.Frame(f_slps)
        sr1.pack(fill=tk.X, pady=2)
        self.var_auto_patch_slps = tk.BooleanVar(value=True)
        tk.Checkbutton(sr1, text="Auto-patch SLPS (44B + AFS sectors) on build", variable=self.var_auto_patch_slps).pack(side=tk.LEFT)
        self.var_append_new_pose = tk.BooleanVar(value=False)
        tk.Checkbutton(sr1, text="Also Append New Pose (.obj)", variable=self.var_append_new_pose).pack(side=tk.LEFT, padx=(8, 4))
        tk.Label(sr1, text="Char ID:").pack(side=tk.LEFT)
        self.ent_slps_char_id = tk.Entry(sr1, width=4)
        self.ent_slps_char_id.insert(0, "1")
        self.ent_slps_char_id.pack(side=tk.LEFT, padx=2)
        tk.Button(sr1, text="Sync Sectors from AFS", command=self.sync_slps_sectors_manual, bg="moccasin").pack(side=tk.LEFT, padx=(8, 4))
        self.lbl_slps_status = tk.Label(sr1, text="No SLPS selected (will only export _slps_meta.json)", fg="gray40")
        self.lbl_slps_status.pack(side=tk.RIGHT, padx=4)

        # 1. Input / Output files + Target SP/BU.AFS
        f_io = tk.LabelFrame(parent, text="1. Source PNGs, Target SP/BU.AFS & Output .obj (No Donor Required)", padx=8, pady=5)
        f_io.pack(fill=tk.X, padx=10, pady=4)
        f_io.columnconfigure(1, weight=1)

        tk.Label(f_io, text="Body PNG (Required):").grid(row=0, column=0, sticky="e", pady=2)
        self.ent_new_body = tk.Entry(f_io, width=54)
        self.ent_new_body.grid(row=0, column=1, padx=5, sticky="ew")
        tk.Button(f_io, text="Browse...", command=self._browse_new_body).grid(row=0, column=2, sticky="w")

        tk.Label(f_io, text="Expressions PNG (Optional):").grid(row=1, column=0, sticky="e", pady=2)
        self.ent_new_expr = tk.Entry(f_io, width=54)
        self.ent_new_expr.grid(row=1, column=1, padx=5, sticky="ew")
        tk.Button(f_io, text="Browse...", command=self._browse_new_expr).grid(row=1, column=2, sticky="w")

        tk.Label(f_io, text="Target SP/BU .AFS (Optional):").grid(row=2, column=0, sticky="e", pady=2)
        self.ent_new_afs = tk.Entry(f_io, width=54, state="readonly")
        self.ent_new_afs.grid(row=2, column=1, padx=5, sticky="ew")
        new_afs_btns = tk.Frame(f_io)
        new_afs_btns.grid(row=2, column=2, sticky="w")
        tk.Button(new_afs_btns, text="Import .AFS...", bg="lightsteelblue", command=self._browse_new_afs).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(new_afs_btns, text="Clear", command=self._clear_new_afs).pack(side=tk.LEFT)

        self.lbl_new_afs_file = tk.Label(f_io, text="Target Pose in AFS:")
        self.cbo_new_afs_files = ttk.Combobox(f_io, state="readonly", width=48)
        self.cbo_new_afs_files.bind("<<ComboboxSelected>>", self._on_new_afs_slot_selected)
        self.btn_new_afs_preset = tk.Button(f_io, text="Read Preset from Slot", bg="thistle", command=self._load_preset_from_afs_slot)

        tk.Label(f_io, text="Standalone Output .obj:").grid(row=4, column=0, sticky="e", pady=2)
        self.ent_new_out = tk.Entry(f_io, width=54)
        self.ent_new_out.grid(row=4, column=1, padx=5, sticky="ew")
        tk.Button(f_io, text="Browse...", command=lambda: self.browse_save(self.ent_new_out, [("OBJ Files", "*.obj")])).grid(row=4, column=2, sticky="w")

        # 2. Format & Screen Placement
        f_cfg = tk.LabelFrame(parent, text="2. Sprite Format & 640x448 Screen Placement", padx=8, pady=5)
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
        r1.pack(fill=tk.X, pady=3)
        self.var_auto_center = tk.BooleanVar(value=True)
        tk.Checkbutton(r1, text="Auto-Center Bottom (640x448)", variable=self.var_auto_center).pack(side=tk.LEFT)
        tk.Label(r1, text=" | Manual Screen X:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_new_sx = tk.Entry(r1, width=6); self.ent_new_sx.insert(0, "0"); self.ent_new_sx.pack(side=tk.LEFT)
        tk.Label(r1, text="Screen Y:").pack(side=tk.LEFT, padx=(8, 2))
        self.ent_new_sy = tk.Entry(r1, width=6); self.ent_new_sy.insert(0, "0"); self.ent_new_sy.pack(side=tk.LEFT)

        self.var_save_atlas_preview = tk.BooleanVar(value=True)
        tk.Checkbutton(r1, text="Save Atlas Preview PNG", variable=self.var_save_atlas_preview).pack(side=tk.RIGHT, padx=6)

        # 3. Optional SLPS 44-Byte Face Overlay Metadata
        f_face = tk.LabelFrame(parent, text="3. SLPS_255.99 44-Byte Face Overlay Calculator (Pixel Units)", padx=8, pady=5)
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
        grid_f.pack(fill=tk.X, pady=3)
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
            parent, text="Build / Inject Custom Sprite .obj + SLPS Entry",
            command=self.create_custom_sprite, bg="lightgreen", font=("Arial", 11, "bold")
        ).pack(pady=6)

        self.txt_new_log = tk.Text(parent, height=6, font=("Consolas", 9), bg="#1e1e1e", fg="#d4d4d4")
        self.txt_new_log.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 8))

    def _browse_new_afs(self):
        p = filedialog.askopenfilename(title="Select Target SP.AFS or BU.AFS", filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")])
        if not p:
            return
        try:
            afs = AFSArchive(p)
            if not afs.entries:
                raise ValueError("Selected AFS archive contains no files.")
            self.chr_new_afs = afs
            self._set_readonly_entry(self.ent_new_afs, p)
            self.cbo_new_afs_files["values"] = self._format_afs_items(afs)
            self.cbo_new_afs_files.current(0)
            self.lbl_new_afs_file.grid(row=3, column=0, sticky="e", pady=2)
            self.cbo_new_afs_files.grid(row=3, column=1, sticky="ew", padx=5)
            self.btn_new_afs_preset.grid(row=3, column=2, sticky="w")

            bn = os.path.basename(p).lower()
            if bn.startswith("bu"):
                self.cbo_new_type.current(1)
                self._on_new_preset_change()
            elif bn.startswith("sp"):
                self.cbo_new_type.current(0)
                self._on_new_preset_change()

            self._on_new_afs_slot_selected()
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e))

    def _clear_new_afs(self):
        self.chr_new_afs = None
        self._set_readonly_entry(self.ent_new_afs, "")
        self.cbo_new_afs_files["values"] = []
        self.cbo_new_afs_files.set("")
        self.lbl_new_afs_file.grid_forget()
        self.cbo_new_afs_files.grid_forget()
        self.btn_new_afs_preset.grid_forget()

    def _on_new_afs_slot_selected(self, event=None):
        if self.chr_new_afs is None:
            return
        idx = self.cbo_new_afs_files.current()
        if idx >= 0:
            self.ent_slps_pose.delete(0, tk.END)
            self.ent_slps_pose.insert(0, str(idx))

    def _apply_preset_from_hdr(self, hdr: bytes, source_name: str):
        if len(hdr) < 0x430 or hdr[0x400:0x404] != b"MAP\x00":
            messagebox.showerror("Invalid OBJ", f"{source_name} does not have a MAP header at 0x400.")
            return
        tw, th = struct.unpack_from("<HH", hdr, 0x408)
        anchor_1a, vw = struct.unpack_from("<HH", hdr, 0x41A)
        for ent, val in [
            (self.ent_new_vw, str(vw)),
            (self.ent_new_tw, str(tw)),
            (self.ent_new_th, str(th)),
            (self.ent_new_1a, f"0x{anchor_1a:04X}"),
        ]:
            ent.delete(0, tk.END)
            ent.insert(0, val)
        if vw == 640 and tw == 32:
            self.cbo_new_type.current(1)
        elif vw == 768 and tw == 16:
            self.cbo_new_type.current(0)
        messagebox.showinfo(
            "Preset Loaded",
            f"Loaded from {source_name}:\nVRAM W={vw}, Tile={tw}x{th}, Anchor +0x1A=0x{anchor_1a:04X}",
        )

    def _load_preset_from_afs_slot(self):
        if self.chr_new_afs is None:
            return
        idx = self.cbo_new_afs_files.current()
        if idx < 0 or idx >= len(self.chr_new_afs.entries):
            return
        try:
            hdr = self.chr_new_afs.read_entry_prefix(idx, 0x430)
            self._apply_preset_from_hdr(hdr, f"[{idx:03d}] {self.chr_new_afs.entries[idx]['name']}")
        except Exception as e:
            messagebox.showerror("Read Error", str(e))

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
                hdr = f.read(0x430)
            self._apply_preset_from_hdr(hdr, os.path.basename(p))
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

    def _on_chr_slps_entry_commit(self, event=None):
        p = self.ent_slps_path.get().strip()
        if p and os.path.isfile(p) and p != self.pr_slps_path:
            self._load_pr_slps_from_path(p, quiet=True, refresh_pr_view=True, auto_load_pr=False)

    def _get_active_slps_path(self) -> str:
        """Resolves SLPS path from Tab 3 entry (or shared Tab 1 link) and syncs across tabs if newly typed."""
        p = self.ent_slps_path.get().strip() if hasattr(self, "ent_slps_path") else ""
        if not p and self.pr_slps_path:
            p = self.pr_slps_path
        if p and os.path.isfile(p) and p != self.pr_slps_path:
            self._load_pr_slps_from_path(p, quiet=True, refresh_pr_view=True, auto_load_pr=False)
        return p

    def _browse_slps_file(self):
        p = filedialog.askopenfilename(title="Select SLPS_255.99", filetypes=[("PS2 Executable", "SLPS_*.* *.*")])
        if not p:
            return
        self._load_pr_slps_from_path(p, quiet=False, refresh_pr_view=True, auto_load_pr=False)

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

    def sync_slps_sectors_manual(self):
        slps_path = self._get_active_slps_path()
        if not slps_path or not os.path.exists(slps_path):
            messagebox.showerror("Error", "Select SLPS_255.99 first.")
            return
        if self.chr_new_afs is None:
            messagebox.showerror("Error", "Import SP.AFS or BU.AFS first.")
            return
        try:
            stype = self._current_new_sprite_type()
            with open(slps_path, "rb") as f:
                data = bytearray(f.read())
            bak_path = slps_path + ".bak"
            if not os.path.exists(bak_path):
                with open(bak_path, "wb") as bf:
                    bf.write(data)
            changed = sync_slps_sprite_sectors_from_afs(data, stype, self.chr_new_afs)
            if changed > 0:
                with open(slps_path, "wb") as f:
                    f.write(data)
            self._apply_shared_slps_bytes(slps_path, bytes(data), refresh_pr_view=False)
            msg = f"Synced {stype}_SECTORS from {os.path.basename(self.chr_new_afs.path)} ({changed} pose entries updated)."
            self.txt_new_log.insert(tk.END, msg + "\n")
            messagebox.showinfo("SLPS Sectors Synced", msg)
        except Exception as e:
            messagebox.showerror("SLPS Sync Error", str(e))

    def load_sprite_entry_from_slps(self):
        slps_path = self._get_active_slps_path()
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
            if self.chr_new_afs is not None and 0 <= pose_idx < len(self.chr_new_afs.entries):
                self.cbo_new_afs_files.current(pose_idx)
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
        slps_path = self._get_active_slps_path()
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

    def write_sprite_entry_to_slps(self, quiet: bool = False, sync_afs: AFSArchive = None, old_first_sector: int = None):
        slps_path = self._get_active_slps_path()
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

            sec_note = ""
            if sync_afs is not None:
                upd = sync_slps_sprite_sectors_from_afs(data, stype, sync_afs, old_first_sector=old_first_sector)
                sec_note = f" | Synced {stype}_SECTORS ({upd} updated)"

            with open(slps_path, "wb") as f:
                f.write(data)
            self._apply_shared_slps_bytes(slps_path, bytes(data), refresh_pr_view=False)

            msg = f"Patched {stype} ID {sprite_id} @ RAM 0x{info['t44_va'] + sprite_id * 44:08X} (file 0x{foff:X}){sec_note}."
            self.txt_new_log.insert(tk.END, msg + "\n")
            if not quiet:
                messagebox.showinfo("SLPS Patched", msg)
            return True
        except Exception as e:
            messagebox.showerror("SLPS Write Error", str(e))
            return False

    def append_sprite_entry_to_slps(self, obj_byte_size: int = None, force_add_pose: bool = None, sync_afs: AFSArchive = None, old_first_sector: int = None, quiet: bool = False):
        slps_path = self._get_active_slps_path()
        if not slps_path or not os.path.exists(slps_path):
            messagebox.showerror("Error", "Select SLPS_255.99 first.")
            return None
        try:
            stype = self._current_new_sprite_type()
            add_pose = self.var_append_new_pose.get() if force_add_pose is None else force_add_pose
            char_id = int(self.ent_slps_char_id.get(), 0)
            anchor_1a = int(self.ent_new_1a.get(), 0) if self.var_use_face.get() else 0

            obj_sectors = 0
            if add_pose:
                if obj_byte_size is not None:
                    obj_sectors = (obj_byte_size + 2047) // 2048
                elif self._last_built_chr_size is not None:
                    obj_sectors = (self._last_built_chr_size + 2047) // 2048
                else:
                    obj_path = self.ent_new_out.get().strip()
                    if not obj_path or not os.path.exists(obj_path):
                        messagebox.showerror("Error", "Build or select the Output .obj file first so its sector size can be registered.")
                        return None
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
                return None

            pose_note = ""
            if add_pose:
                new_pose_idx = info["pose_count"]
                if new_pose_idx >= SLPS_MAX_POSES:
                    messagebox.showerror("Cap Reached", f"Reached max {SLPS_MAX_POSES} {stype} poses.")
                    return None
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

            self.ent_slps_sid.delete(0, tk.END)
            self.ent_slps_sid.insert(0, str(new_sprite_id))
            entry_bytes = struct.pack("<22h", *self._build_slps_44b_fields(anchor_1a))
            t44_off = info["t44_foff"] + new_sprite_id * 44
            data[t44_off:t44_off + 44] = entry_bytes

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

            if sync_afs is not None:
                sync_slps_sprite_sectors_from_afs(data, stype, sync_afs, old_first_sector=old_first_sector)

            with open(slps_path, "wb") as f:
                f.write(data)

            self._apply_shared_slps_bytes(slps_path, bytes(data), refresh_pr_view=False)
            tail = (
                f"Call Sprite ID {new_sprite_id} in your script."
                if sync_afs is not None
                else f"Inject your .obj at the end of {stype}.AFS (0x800 aligned) and call ID {new_sprite_id} in your script."
            )
            msg = (
                f"Appended {stype} Sprite ID {new_sprite_id} (new cap = {new_cap}) @ 0x{info['t44_va'] + new_sprite_id * 44:08X}.{pose_note}\n"
                f"{tail}"
            )
            self.txt_new_log.insert(tk.END, msg + "\n")
            if not quiet:
                messagebox.showinfo("Appended to SLPS", msg)
            return new_sprite_id
        except Exception as e:
            messagebox.showerror("SLPS Append Error", str(e))
            return None

    def create_custom_sprite(self):
        body_path = self.ent_new_body.get().strip()
        expr_path = self.ent_new_expr.get().strip()
        out_path = self.ent_new_out.get().strip()

        if not body_path:
            messagebox.showerror("Error", "Select a Body PNG.")
            return
        if self.chr_new_afs is None and not out_path:
            messagebox.showerror("Error", "Import a target SP/BU.AFS or specify a Standalone Output .obj path.")
            return

        try:
            vram_w = int(self.ent_new_vw.get(), 0)
            tile_w = int(self.ent_new_tw.get(), 0)
            tile_h = int(self.ent_new_th.get(), 0)
            anchor_1a_cfg = int(self.ent_new_1a.get(), 0)
            use_face = bool(self.var_use_face.get())
            pose_idx = int(self.ent_slps_pose.get(), 0)
            sprite_id = int(self.ent_slps_sid.get(), 0)
            auto_center = bool(self.var_auto_center.get())
            manual_sx = int(self.ent_new_sx.get(), 0) if not auto_center else 0
            manual_sy = int(self.ent_new_sy.get(), 0) if not auto_center else 0
            eye_vals = [int(e.get(), 0) for e in self.face_entries["eye"]] if use_face else None
            mouth_vals = [int(e.get(), 0) for e in self.face_entries["mouth"]] if use_face else None
        except ValueError:
            messagebox.showerror("Error", "Invalid numeric parameter in format/SLPS fields.")
            return

        if vram_w <= 0 or tile_w <= 0 or tile_h <= 0 or (vram_w % tile_w) != 0:
            messagebox.showerror("Error", "VRAM Width must be a positive multiple of Tile Width.")
            return

        def _worker():
            body_img = Image.open(body_path).convert("RGBA")
            bw, bh = body_img.size

            if auto_center:
                screen_x = (640 - bw) // 2
                screen_y = 448 - bh
            else:
                screen_x = manual_sx
                screen_y = manual_sy

            expr_img = None
            base_y_offset = 0
            if expr_path:
                expr_img = Image.open(expr_path).convert("RGBA")
                if expr_img.width > vram_w:
                    raise _TitledError("Error", f"Expressions PNG width ({expr_img.width}) exceeds VRAM Width ({vram_w}).")
                base_y_offset = ((expr_img.height + 15) // 16) * 16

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
                            raise _TitledError("Coordinate Overflow", f"Tile at ({screen_x+tx}, {screen_y+ty}) exceeds signed 16-bit GS range.")
                        active_tiles.append((tile, raw_x, raw_y))

            num_tiles = len(active_tiles)
            if num_tiles == 0:
                raise _TitledError("Error", "Body PNG contains no visible pixels.")
            if num_tiles > 1024:
                raise _TitledError(
                    "Tile Limit Exceeded",
                    f"Body requires {num_tiles} non-empty {tile_w}x{tile_h} tiles, exceeding the PS2 RAM buffer cap of 1024 tiles.\n"
                    "Trim transparent space, reduce sprite size, or use larger tiles (BU).",
                )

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
                        raise _TitledError(
                            "Too Many Colors",
                            "Combined Body + Expressions exceed 256 colors (including transparent).\n"
                            "Index/reduce your PNGs to <= 255 visible colors before building.",
                        )
                    color_to_idx[px] = c_idx
                    unique_colors.append(px)
                raw_pixels[idx] = c_idx

            palette_bytes = bytearray(1024)
            for p, (r, g, b, a) in enumerate(unique_colors):
                ps2_a = 0 if p == 0 else min(128, round((a / 255.0) * 128.0))
                struct.pack_into("<BBBB", palette_bytes, swizzle_index(p) * 4, r, g, b, ps2_a)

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

            chunk_size = 65536
            raw_chunk_list = [
                bytes(raw_pixels[i:i + chunk_size])
                for i in range(0, len(raw_pixels), chunk_size)
            ]
            comp_chunk_list = parallel_compress_vridge_chunks(raw_chunk_list)
            chunks = []
            for chunk_raw, comp_b in zip(raw_chunk_list, comp_chunk_list):
                chunk_comp = bytearray(comp_b)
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
            return (
                bytes(final_obj), atlas, screen_x, screen_y,
                vram_h, base_y_offset, num_tiles, unique_colors, header_1a,
            )

        def _on_done(result):
            (
                final_bytes, atlas, screen_x, screen_y,
                vram_h, base_y_offset, num_tiles, unique_colors, header_1a,
            ) = result
            self._last_built_chr_size = len(final_bytes)
            out_p = out_path

            if use_face:
                ew, eh, eu, ev, esu, ex, ey = eye_vals
                mw, mh, mu, mv, msu, mx, my = mouth_vals
                slps_fields = [
                    pose_idx, sprite_id,
                    ew * 16, eh * 16, ew * 16, eh * 8, eu * 16, ev * 16, esu * 16, 0, ex * 16, ey * 8 + header_1a,
                    mw * 16, mh * 16, mw * 16, mh * 8, mu * 16, mv * 16, msu * 16, 0, mx * 16, my * 8 + header_1a,
                ]
            else:
                slps_fields = [pose_idx, sprite_id] + [0] * 20

            slps_bytes = struct.pack("<22h", *slps_fields)
            slps_hex = " ".join(f"{b:02X}" for b in slps_bytes)

            slps_loaded = bool(self._get_active_slps_path() and os.path.exists(self._get_active_slps_path()))
            stype = self._current_new_sprite_type()

            default_name = os.path.splitext(os.path.basename(body_path))[0] + "_custom.obj"
            if self.chr_new_afs is not None:
                sel_idx = self.cbo_new_afs_files.current()
                extra_notes = []
                if slps_loaded and self.var_auto_patch_slps.get():
                    extra_notes.append(f"• Replace will also auto-sync {stype}_SECTORS and patch Sprite ID {sprite_id} in SLPS_255.99.")
                elif not slps_loaded:
                    extra_notes.append(f"• Warning: SLPS_255.99 is not loaded — if sector count changes, sync {stype}_SECTORS in SLPS before booting!")

                slps_chk = {
                    "label": f"Also register new Pose & append Sprite ID in SLPS_255.99 (Char ID={self.ent_slps_char_id.get().strip() or '1'})",
                    "default": slps_loaded and (self.var_append_new_pose.get() or self.var_auto_patch_slps.get()),
                    "enabled": slps_loaded,
                }
                action, append_name, do_slps_append = self._prompt_afs_inject_dialog(
                    self.chr_new_afs,
                    sel_idx,
                    final_bytes,
                    default_ext=".obj",
                    extra_notes=extra_notes,
                    slps_append_checkbox=slps_chk,
                )
                if action == "cancel":
                    return

                if action in ("replace", "append"):
                    old_first_sec = self.chr_new_afs.entries[0]["offset"] // 2048 if self.chr_new_afs.entries else 1
                    preview_note = ""
                    if self.var_save_atlas_preview.get():
                        prev_path = os.path.splitext(body_path)[0] + "_atlas_preview.png"
                        atlas.save(prev_path)
                        preview_note = f"\nPreview Atlas: {prev_path}"

                    if action == "replace":
                        old_ent = self.chr_new_afs.entries[sel_idx]
                        old_secs = (old_ent["size"] + 2047) // 2048
                        new_secs = (len(final_bytes) + 2047) // 2048
                        self.chr_new_afs.replace_entry_and_save(sel_idx, final_bytes, make_backup=True)
                        self.cbo_new_afs_files["values"] = self._format_afs_items(self.chr_new_afs)
                        self.cbo_new_afs_files.current(sel_idx)
                        self.ent_slps_pose.delete(0, tk.END)
                        self.ent_slps_pose.insert(0, str(sel_idx))

                        self.txt_new_log.delete("1.0", tk.END)
                        self.txt_new_log.insert(
                            tk.END,
                            f"Reinserted into {self.chr_new_afs.path} -> [{sel_idx:03d}] {old_ent['name']} ({len(final_bytes):,} B){preview_note}\n"
                            f"Atlas: {vram_w}x{vram_h} (expr_h={base_y_offset}) | Active Tiles: {num_tiles}/1024 | Colors: {len(unique_colors)}/256\n"
                            f"Screen Placement: ({screen_x}, {screen_y}) | Face Overlay (+0x1A): 0x{header_1a:04X}\n"
                            f"SLPS 44-byte entry:\n{slps_hex}\n",
                        )
                        slps_note = ""
                        if slps_loaded and self.var_auto_patch_slps.get():
                            self.write_sprite_entry_to_slps(quiet=True, sync_afs=self.chr_new_afs, old_first_sector=old_first_sec)
                            slps_note = f"\nSLPS_255.99 patched ({stype}_SECTORS synced + Sprite ID {sprite_id} updated)."
                        elif old_secs != new_secs:
                            slps_note = f"\n\nNote: Sector size changed ({old_secs} -> {new_secs}). Load SLPS_255.99 and click 'Sync Sectors from AFS'."

                        messagebox.showinfo(
                            "AFS Updated",
                            f"Reinserted custom sprite into {os.path.basename(self.chr_new_afs.path)}!\n"
                            f"Slot: [{sel_idx:03d}] {old_ent['name']} | Tiles: {num_tiles}/1024 | Colors: {len(unique_colors)}/256{slps_note}",
                        )
                        return

                    new_idx = self.chr_new_afs.append_entry_and_save(append_name, final_bytes, make_backup=True)
                    new_ent = self.chr_new_afs.entries[new_idx]
                    self.cbo_new_afs_files["values"] = self._format_afs_items(self.chr_new_afs)
                    self.cbo_new_afs_files.current(new_idx)
                    self.ent_slps_pose.delete(0, tk.END)
                    self.ent_slps_pose.insert(0, str(new_idx))

                    self.txt_new_log.delete("1.0", tk.END)
                    self.txt_new_log.insert(
                        tk.END,
                        f"Appended to {self.chr_new_afs.path} -> New Slot [{new_idx:03d}] {new_ent['name']} ({len(final_bytes):,} B){preview_note}\n"
                        f"Atlas: {vram_w}x{vram_h} (expr_h={base_y_offset}) | Active Tiles: {num_tiles}/1024 | Colors: {len(unique_colors)}/256\n"
                        f"Screen Placement: ({screen_x}, {screen_y}) | Face Overlay (+0x1A): 0x{header_1a:04X}\n",
                    )
                    slps_note = ""
                    if do_slps_append and slps_loaded:
                        new_sid = self.append_sprite_entry_to_slps(
                            obj_byte_size=len(final_bytes),
                            force_add_pose=True,
                            sync_afs=self.chr_new_afs,
                            old_first_sector=old_first_sec,
                            quiet=True,
                        )
                        if new_sid is not None:
                            slps_note = f"\nSLPS_255.99 updated: registered Pose #{new_idx} and appended {stype} Sprite ID {new_sid}."
                    else:
                        slps_note = f"\n\nRemember to register Pose #{new_idx} in SLPS_255.99 ('Append New ID to SLPS' with 'Also Append New Pose')."

                    messagebox.showinfo(
                        "Appended to AFS",
                        f"Appended custom sprite to {os.path.basename(self.chr_new_afs.path)}!\n"
                        f"New Slot: [{new_idx:03d}] {new_ent['name']} | Tiles: {num_tiles}/1024 | Colors: {len(unique_colors)}/256{slps_note}",
                    )
                    return

                if sel_idx is not None and 0 <= sel_idx < len(self.chr_new_afs.entries):
                    default_name = self.chr_new_afs.entries[sel_idx]["name"]

            if not out_p:
                out_p = filedialog.asksaveasfilename(
                    title="Save Custom Sprite .obj As...",
                    initialfile=default_name,
                    defaultextension=".obj",
                    filetypes=[("OBJ Files", "*.obj"), ("All Files", "*.*")],
                )
                if not out_p:
                    return

            with open(out_p, "wb") as f:
                f.write(final_bytes)

            preview_note = ""
            if self.var_save_atlas_preview.get():
                prev_path = os.path.splitext(out_p)[0] + "_atlas_preview.png"
                atlas.save(prev_path)
                preview_note = f"\nPreview Atlas: {prev_path}"

            meta_path = os.path.splitext(out_p)[0] + "_slps_meta.json"
            with open(meta_path, "w") as mf:
                json.dump({
                    "sprite_type": "BU" if vram_w == 640 else "SP",
                    "obj_file": os.path.basename(out_p),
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
                f"Built: {out_p} ({len(final_bytes):,} bytes){preview_note}\n"
                f"Atlas: {vram_w}x{vram_h} (expr_h={base_y_offset}) | Active Tiles: {num_tiles}/1024 | Colors: {len(unique_colors)}/256\n"
                f"Screen Placement: ({screen_x}, {screen_y}) | Face Overlay (+0x1A): 0x{header_1a:04X}\n"
                f"SLPS 44-byte entry saved to {os.path.basename(meta_path)}:\n{slps_hex}\n",
            )
            if self.var_auto_patch_slps.get() and slps_loaded:
                self.write_sprite_entry_to_slps(quiet=True)
            messagebox.showinfo("Success", f"Custom sprite .obj built!\nTiles: {num_tiles}/1024 | Colors: {len(unique_colors)}/256")

        self.run_bg_task(
            f"Building custom sprite {os.path.basename(body_path)}",
            _worker,
            _on_done,
            error_title="Build Error",
        )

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
    # TAB 5: PT.AFS GRAPHICS (Extract & Donor-Free Repack/Inject)
    # ------------------------------------------
    def init_pt_tab(self):
        self.pt_ext_afs = None
        self.pt_ext_modes = []
        self.pt_pk_afs = None
        self.pt_pk_modes = []

        container = ttk.Notebook(self.tab_pt)
        container.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.pt_ext_frame = ttk.Frame(container)
        self.pt_pk_frame = ttk.Frame(container)

        container.add(self.pt_ext_frame, text="Extract PT.AFS Graphic")
        container.add(self.pt_pk_frame, text="Repack / Inject PT.AFS Graphic")

        # --- SUB-TAB 1: EXTRACT ---
        f_ext = tk.LabelFrame(self.pt_ext_frame, text="Extract PT.AFS Entry or Standalone .obj to PNG", padx=10, pady=10)
        f_ext.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        f_ext.columnconfigure(1, weight=1)

        tk.Label(f_ext, text="PT.AFS Archive:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_pt_ext_afs = tk.Entry(f_ext, width=50, state="readonly")
        self.ent_pt_ext_afs.grid(row=0, column=1, padx=5, sticky="ew")
        pt_ext_afs_btns = tk.Frame(f_ext)
        pt_ext_afs_btns.grid(row=0, column=2, sticky="w")
        tk.Button(pt_ext_afs_btns, text="Import .AFS...", bg="lightsteelblue", command=self._browse_pt_ext_afs).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(pt_ext_afs_btns, text="Clear", command=self._clear_pt_ext_afs).pack(side=tk.LEFT)

        self.lbl_pt_ext_afs_file = tk.Label(f_ext, text="File in PT.AFS:")
        self.cbo_pt_ext_afs_files = ttk.Combobox(f_ext, state="readonly", width=48)
        self.cbo_pt_ext_afs_files.bind("<<ComboboxSelected>>", self._on_pt_ext_afs_selected)

        tk.Label(f_ext, text="Or Standalone .obj:").grid(row=2, column=0, sticky="e", pady=5)
        self.ent_pt_ext_obj = tk.Entry(f_ext, width=50)
        self.ent_pt_ext_obj.grid(row=2, column=1, padx=5, sticky="ew")
        tk.Button(f_ext, text="Browse...", command=self._browse_pt_ext_obj).grid(row=2, column=2, sticky="w")

        tk.Label(f_ext, text="Graphic Type (Width):").grid(row=3, column=0, sticky="e", pady=5)
        self.cbo_pt_ext_width = ttk.Combobox(f_ext, state="readonly", width=34, values=[
            "512 (battle_mae graphics)",
            "768 (bg graphics)",
            "256 (sd graphics)",
            "640 (BK-style / 0x1800)",
        ])
        self.cbo_pt_ext_width.current(0)
        self.cbo_pt_ext_width.grid(row=3, column=1, sticky="w", padx=5)

        tk.Button(
            f_ext, text="Extract Graphic PNG", command=self.extract_pt_obj,
            bg="lightblue", font=("Arial", 10, "bold")
        ).grid(row=4, column=1, pady=20)

        # --- SUB-TAB 2: PACK / INJECT (DONOR-FREE REPACKER WITH PT PRESETS) ---
        f_pk = tk.LabelFrame(self.pt_pk_frame, text="Build PT.AFS Graphic OBJ from PNG & Inject (No Donor Required)", padx=10, pady=10)
        f_pk.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        f_pk.columnconfigure(1, weight=1)

        tk.Label(f_pk, text="Edited PNG Image:").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_pt_pk_png = tk.Entry(f_pk, width=50)
        self.ent_pt_pk_png.grid(row=0, column=1, padx=5, sticky="ew")
        tk.Button(f_pk, text="Browse...", command=self._browse_pt_pk_png).grid(row=0, column=2, sticky="w")

        tk.Label(f_pk, text="Target PT.AFS (Optional):").grid(row=1, column=0, sticky="e", pady=5)
        self.ent_pt_pk_afs = tk.Entry(f_pk, width=50, state="readonly")
        self.ent_pt_pk_afs.grid(row=1, column=1, padx=5, sticky="ew")
        pt_pk_afs_btns = tk.Frame(f_pk)
        pt_pk_afs_btns.grid(row=1, column=2, sticky="w")
        tk.Button(pt_pk_afs_btns, text="Import .AFS...", bg="lightsteelblue", command=self._browse_pt_pk_afs).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(pt_pk_afs_btns, text="Clear", command=self._clear_pt_pk_afs).pack(side=tk.LEFT)

        self.lbl_pt_pk_afs_file = tk.Label(f_pk, text="Target File in AFS:")
        self.cbo_pt_pk_afs_files = ttk.Combobox(f_pk, state="readonly", width=48)
        self.cbo_pt_pk_afs_files.bind("<<ComboboxSelected>>", self._on_pt_pk_afs_selected)

        tk.Label(f_pk, text="Graphic Type Preset:").grid(row=3, column=0, sticky="e", pady=5)
        self.cbo_pt_pk_type = ttk.Combobox(
            f_pk,
            state="readonly",
            width=48,
            values=[p["label"] for p in PT_GRAPHIC_PRESETS],
        )
        self.cbo_pt_pk_type.current(0)
        self.cbo_pt_pk_type.grid(row=3, column=1, sticky="w", padx=5)

        tk.Label(f_pk, text="Standalone Output .obj:").grid(row=4, column=0, sticky="e", pady=5)
        self.ent_pt_pk_out = tk.Entry(f_pk, width=50)
        self.ent_pt_pk_out.grid(row=4, column=1, padx=5, sticky="ew")
        tk.Button(f_pk, text="Browse...", command=lambda: self.browse_save(self.ent_pt_pk_out, [("OBJ Files", "*.obj")])).grid(row=4, column=2, sticky="w")

        tk.Button(
            f_pk, text="Build / Inject PT Graphic OBJ", command=self.pack_pt_obj,
            bg="lightgreen", font=("Arial", 11, "bold")
        ).grid(row=5, column=1, pady=20)

    def _scan_pt_afs_modes(self, afs: AFSArchive):
        modes = []
        for i, ent in enumerate(afs.entries):
            try:
                prefix = afs.read_entry_prefix(i, 0x1850)
                modes.append(detect_lzss_graphic_mode(prefix, total_size=ent["size"]))
            except Exception:
                modes.append("UNKNOWN")
        return modes

    def _browse_pt_ext_afs(self):
        p = filedialog.askopenfilename(title="Select PT.AFS Archive", filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")])
        if not p:
            return
        try:
            afs = AFSArchive(p)
            if not afs.entries:
                raise ValueError("Selected AFS archive contains no files.")
            modes = self._scan_pt_afs_modes(afs)
            self.pt_ext_afs = afs
            self.pt_ext_modes = modes
            self._set_readonly_entry(self.ent_pt_ext_afs, p)
            self.ent_pt_ext_obj.delete(0, tk.END)
            self.cbo_pt_ext_afs_files["values"] = self._format_afs_items(afs, tags=modes)
            first_gfx = next((i for i, m in enumerate(modes) if m.startswith("LZSS_")), 0)
            self.cbo_pt_ext_afs_files.current(first_gfx)
            self.lbl_pt_ext_afs_file.grid(row=1, column=0, sticky="e", pady=5)
            self.cbo_pt_ext_afs_files.grid(row=1, column=1, sticky="ew", padx=5)
            self._on_pt_ext_afs_selected()
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e))

    def _clear_pt_ext_afs(self):
        self.pt_ext_afs = None
        self.pt_ext_modes = []
        self._set_readonly_entry(self.ent_pt_ext_afs, "")
        self.cbo_pt_ext_afs_files["values"] = []
        self.cbo_pt_ext_afs_files.set("")
        self.lbl_pt_ext_afs_file.grid_forget()
        self.cbo_pt_ext_afs_files.grid_forget()

    def _browse_pt_ext_obj(self):
        p = filedialog.askopenfilename(filetypes=[("OBJ Files", "*.obj"), ("All Files", "*.*")])
        if p:
            self._clear_pt_ext_afs()
            self.ent_pt_ext_obj.delete(0, tk.END)
            self.ent_pt_ext_obj.insert(0, p)
            try:
                with open(p, "rb") as f:
                    prefix = f.read(0x1850)
                preset_idx = guess_pt_preset_index(os.path.basename(p), prefix, total_size=os.path.getsize(p))
                self.cbo_pt_ext_width.current(preset_idx)
            except Exception:
                pass

    def _on_pt_ext_afs_selected(self, event=None):
        if not self.pt_ext_afs:
            return
        idx = self.cbo_pt_ext_afs_files.current()
        if idx < 0 or idx >= len(self.pt_ext_afs.entries):
            return
        ent = self.pt_ext_afs.entries[idx]
        try:
            prefix = self.pt_ext_afs.read_entry_prefix(idx, 0x1850)
        except Exception:
            prefix = b""
        preset_idx = guess_pt_preset_index(ent["name"], prefix, total_size=ent["size"])
        self.cbo_pt_ext_width.current(preset_idx)

    def _browse_pt_pk_png(self):
        p = filedialog.askopenfilename(filetypes=[("PNG Image", "*.png")])
        if not p:
            return
        self.ent_pt_pk_png.delete(0, tk.END)
        self.ent_pt_pk_png.insert(0, p)
        # If no AFS slot is currently selected, auto-match preset by PNG width
        if self.pt_pk_afs is None:
            try:
                with Image.open(p) as im:
                    w = im.size[0]
                for idx, preset in enumerate(PT_GRAPHIC_PRESETS):
                    if preset["width"] == w:
                        self.cbo_pt_pk_type.current(idx)
                        break
            except Exception:
                pass

    def _browse_pt_pk_afs(self):
        p = filedialog.askopenfilename(title="Select Target PT.AFS Archive", filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")])
        if not p:
            return
        try:
            afs = AFSArchive(p)
            if not afs.entries:
                raise ValueError("Selected AFS archive contains no files.")
            modes = self._scan_pt_afs_modes(afs)
            self.pt_pk_afs = afs
            self.pt_pk_modes = modes
            self._set_readonly_entry(self.ent_pt_pk_afs, p)
            self.cbo_pt_pk_afs_files["values"] = self._format_afs_items(afs, tags=modes)
            first_gfx = next((i for i, m in enumerate(modes) if m.startswith("LZSS_")), 0)
            self.cbo_pt_pk_afs_files.current(first_gfx)
            self.lbl_pt_pk_afs_file.grid(row=2, column=0, sticky="e", pady=5)
            self.cbo_pt_pk_afs_files.grid(row=2, column=1, sticky="ew", padx=5)
            self._on_pt_pk_afs_selected()
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e))

    def _on_pt_pk_afs_selected(self, event=None):
        if not self.pt_pk_afs:
            return
        idx = self.cbo_pt_pk_afs_files.current()
        if idx < 0 or idx >= len(self.pt_pk_afs.entries):
            return
        ent = self.pt_pk_afs.entries[idx]
        try:
            prefix = self.pt_pk_afs.read_entry_prefix(idx, 0x1850)
        except Exception:
            prefix = b""
        if detect_lzss_graphic_mode(prefix, total_size=ent["size"]) == "SFD":
            return
        preset_idx = guess_pt_preset_index(ent["name"], prefix, total_size=ent["size"])
        self.cbo_pt_pk_type.current(preset_idx)

    def _clear_pt_pk_afs(self):
        self.pt_pk_afs = None
        self.pt_pk_modes = []
        self._set_readonly_entry(self.ent_pt_pk_afs, "")
        self.cbo_pt_pk_afs_files["values"] = []
        self.cbo_pt_pk_afs_files.set("")
        self.lbl_pt_pk_afs_file.grid_forget()
        self.cbo_pt_pk_afs_files.grid_forget()

    def detect_pt_mode(self, data):
        return detect_lzss_graphic_mode(data)

    def extract_pt_obj(self):
        try:
            width = int(self.cbo_pt_ext_width.get().split()[0])
        except (ValueError, IndexError):
            messagebox.showerror("Error", "Invalid canvas width selected.")
            return

        if self.pt_ext_afs is not None:
            idx = self.cbo_pt_ext_afs_files.current()
            if idx < 0 or idx >= len(self.pt_ext_afs.entries):
                messagebox.showerror("Error", "Select a file from the PT.AFS dropdown.")
                return
            ent = self.pt_ext_afs.entries[idx]
            try:
                prefix = self.pt_ext_afs.read_entry_prefix(idx, 0x1850)
            except Exception as e:
                messagebox.showerror("AFS Read Error", str(e))
                return
            mode = detect_lzss_graphic_mode(prefix, total_size=ent["size"])
            if mode == "SFD":
                messagebox.showinfo("Skipped", f"[{idx:03d}] {ent['name']} has an MPEG header (00 00 01 BA).\nIt is an SFD video file, not a graphic.")
                return
            if mode == "UNKNOWN":
                messagebox.showerror("Error", f"[{idx:03d}] {ent['name']} has no valid LZSS compression table at 0x400 or 0x1800.")
                return
            stem = os.path.splitext(ent["name"])[0]
            out_png = filedialog.asksaveasfilename(
                title=f"Save Extracted PNG for [{idx:03d}] {ent['name']}",
                initialfile=f"{stem}.png",
                defaultextension=".png",
                filetypes=[("PNG Image", "*.png")],
            )
            if not out_png:
                return
            table_base = int(mode.split("_")[1], 16)
            afs_ref = self.pt_ext_afs
            ent_name = ent["name"]

            def _worker_afs():
                data = afs_ref.read_entry(idx)
                return extract_vridge_indexed_png(data, width, table_base, out_png)

            def _done_afs(res):
                w, h, nsec = res
                messagebox.showinfo(
                    "Success",
                    f"Extracted [{idx:03d}] {ent_name} ({mode}, {w}x{h}, {nsec} chunks) successfully!\n"
                    f"Saved to: {out_png}",
                )

            self.run_bg_task(f"Extracting [{idx:03d}] {ent_name}", _worker_afs, _done_afs, error_title="Extraction Error")
            return

        obj_path = self.ent_pt_ext_obj.get().strip()
        if not obj_path:
            messagebox.showerror("Error", "Import PT.AFS or select a standalone PT.AFS .obj file.")
            return

        try:
            with open(obj_path, "rb") as f:
                prefix = f.read(0x1850)
            mode = detect_lzss_graphic_mode(prefix, total_size=os.path.getsize(obj_path))
        except Exception as e:
            messagebox.showerror("Extraction Error", str(e))
            return

        if mode == "SFD":
            messagebox.showinfo("Skipped", "This file has an MPEG header (00 00 01 BA).\nIt is an SFD video file, not a graphic.")
            return
        if mode == "UNKNOWN":
            messagebox.showerror("Error", "Could not find a valid LZSS compression table at 0x400 or 0x1800.")
            return

        table_base = int(mode.split("_")[1], 16)
        out_png = os.path.splitext(obj_path)[0] + ".png"

        def _worker_obj():
            with open(obj_path, "rb") as f:
                data = f.read()
            return extract_vridge_indexed_png(data, width, table_base, out_png)

        def _done_obj(res):
            w, h, nsec = res
            messagebox.showinfo(
                "Success",
                f"Extracted 256-color indexed graphic ({mode}, {w}x{h}, {nsec} chunks) successfully!\n"
                f"Saved to: {out_png}",
            )

        self.run_bg_task(f"Extracting {os.path.basename(obj_path)}", _worker_obj, _done_obj, error_title="Extraction Error")

    def pack_pt_obj(self):
        png_path = self.ent_pt_pk_png.get().strip()
        out_path = self.ent_pt_pk_out.get().strip()

        if not png_path:
            messagebox.showerror("Error", "Please select an Edited PNG image.")
            return
        if self.pt_pk_afs is None and not out_path:
            messagebox.showerror("Error", "Please import a target PT.AFS archive or specify a Standalone Output .obj path.")
            return

        preset_idx = max(0, self.cbo_pt_pk_type.current())
        preset = PT_GRAPHIC_PRESETS[preset_idx]
        table_base = preset["table_base"]
        chunk_size = preset["chunk_size"]
        expected_w = preset["width"]

        try:
            with Image.open(png_path) as check_im:
                png_w, png_h = check_im.size
            if png_w != expected_w:
                proceed = messagebox.askyesno(
                    "Width Mismatch Warning",
                    f"Selected PNG is {png_w}x{png_h}, but the '{preset['key']}' preset expects width {expected_w}px "
                    f"(0x{chunk_size:X}-byte chunks).\n\nContinue building with '{preset['key']}' settings anyway?",
                )
                if not proceed:
                    return
        except Exception as e:
            messagebox.showerror("Image Error", str(e))
            return

        metadata = None
        donor_chunk_sizes = None
        block_replace_reason = None
        sel_idx = None

        if self.pt_pk_afs is not None:
            sel_idx = self.cbo_pt_pk_afs_files.current()
            if 0 <= sel_idx < len(self.pt_pk_afs.entries):
                try:
                    slot_data = self.pt_pk_afs.read_entry(sel_idx)
                    slot_mode = self.detect_pt_mode(slot_data)
                    if slot_mode == "SFD":
                        block_replace_reason = "selected slot is an SFD video file"
                    elif slot_mode.startswith("LZSS_"):
                        slot_tb = int(slot_mode.split("_")[1], 16)
                        if table_base == 0x1800 and slot_tb == 0x1800 and len(slot_data) >= 0x1800:
                            metadata = slot_data[0x400:0x1800]
                        if table_base == slot_tb and len(slot_data) >= slot_tb + 8:
                            nsec = struct.unpack_from("<I", slot_data, slot_tb)[0]
                            if 0 < nsec < 50 and slot_tb + 4 + nsec * 4 <= len(slot_data):
                                cs = []
                                for i in range(nsec):
                                    rel = struct.unpack_from("<I", slot_data, slot_tb + 4 + i * 4)[0]
                                    abs_off = slot_tb + rel
                                    if abs_off + 4 <= len(slot_data):
                                        cs.append(struct.unpack_from("<I", slot_data, abs_off)[0])
                                if len(cs) == nsec:
                                    donor_chunk_sizes = cs
                except Exception:
                    pass

        def _worker():
            return build_vridge_indexed_obj(
                png_path,
                table_base=table_base,
                metadata=metadata,
                chunk_sizes=donor_chunk_sizes,
                default_chunk_size=chunk_size,
            )

        def _on_done(result):
            obj_bytes, info = result
            out_p = out_path
            mode_str = f"{preset['key']} | LZSS_0x{info['table_base']:X} (0x{chunk_size:X} chunks)"
            default_name = os.path.splitext(os.path.basename(png_path))[0] + ".obj"

            if self.pt_pk_afs is not None:
                action, append_name, _ = self._prompt_afs_inject_dialog(
                    self.pt_pk_afs,
                    sel_idx,
                    obj_bytes,
                    default_ext=".obj",
                    extra_notes=[
                        f"• Built preset: {mode_str} ({info['width']}x{info['height']}, {info['num_sections']} chunks, {info['colors']}/256 colors)."
                    ],
                    block_replace_reason=block_replace_reason,
                )
                if action == "cancel":
                    return
                if action == "replace":
                    ent = self.pt_pk_afs.entries[sel_idx]
                    self.pt_pk_afs.replace_entry_and_save(sel_idx, obj_bytes, make_backup=True)
                    self.pt_pk_modes = self._scan_pt_afs_modes(self.pt_pk_afs)
                    self.cbo_pt_pk_afs_files["values"] = self._format_afs_items(self.pt_pk_afs, tags=self.pt_pk_modes)
                    self.cbo_pt_pk_afs_files.current(sel_idx)
                    messagebox.showinfo(
                        "AFS Updated",
                        f"Built and reinserted graphic into {os.path.basename(self.pt_pk_afs.path)}!\n\n"
                        f"Slot: [{sel_idx:03d}] {ent['name']} ({len(obj_bytes):,} bytes)\n"
                        f"Preset: {mode_str} | Size: {info['width']}x{info['height']} | Chunks: {info['num_sections']} | Colors: {info['colors']}/256",
                    )
                    return
                if action == "append":
                    def _finish_append(clean_pair):
                        clean_bytes, clean_info = clean_pair
                        new_idx = self.pt_pk_afs.append_entry_and_save(append_name, clean_bytes, make_backup=True)
                        new_ent = self.pt_pk_afs.entries[new_idx]
                        self.pt_pk_modes = self._scan_pt_afs_modes(self.pt_pk_afs)
                        self.cbo_pt_pk_afs_files["values"] = self._format_afs_items(self.pt_pk_afs, tags=self.pt_pk_modes)
                        self.cbo_pt_pk_afs_files.current(new_idx)
                        messagebox.showinfo(
                            "Appended to AFS",
                            f"Built and appended new graphic to {os.path.basename(self.pt_pk_afs.path)}!\n\n"
                            f"New Slot: [{new_idx:03d}] {new_ent['name']} ({len(clean_bytes):,} bytes)\n"
                            f"Total Files: {len(self.pt_pk_afs.entries)}\n"
                            f"Preset: {mode_str} | Size: {clean_info['width']}x{clean_info['height']} | Chunks: {clean_info['num_sections']} | Colors: {clean_info['colors']}/256",
                        )

                    if metadata is not None or donor_chunk_sizes is not None:
                        self.run_bg_task(
                            f"Building clean PT graphic for append ({append_name})",
                            lambda: build_vridge_indexed_obj(png_path, table_base=table_base, default_chunk_size=chunk_size),
                            _finish_append,
                            error_title="AFS Append Error",
                        )
                    else:
                        _finish_append((obj_bytes, info))
                    return

                if sel_idx is not None and 0 <= sel_idx < len(self.pt_pk_afs.entries):
                    default_name = self.pt_pk_afs.entries[sel_idx]["name"]

            if not out_p:
                out_p = filedialog.asksaveasfilename(
                    title="Save PT Graphic .obj As...",
                    initialfile=default_name,
                    defaultextension=".obj",
                    filetypes=[("OBJ Files", "*.obj"), ("All Files", "*.*")],
                )
                if not out_p:
                    return

            with open(out_p, "wb") as f:
                f.write(obj_bytes)
            messagebox.showinfo(
                "Success",
                f"PT.AFS OBJ built successfully ({mode_str})!\n"
                f"Size: {info['width']}x{info['height']} | Chunks: {info['num_sections']} | Colors: {info['colors']}/256\n"
                f"Saved to: {out_p}",
            )

        self.run_bg_task(
            f"Compressing PT graphic {os.path.basename(png_path)}",
            _worker,
            _on_done,
            error_title="Pack Error",
        )

if __name__ == "__main__":
    multiprocessing.freeze_support()
    app = VridgeUltimateStudio()
    app.mainloop()
