import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import mmap
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
from datetime import datetime


# ==============================================================================
# CRI AFS ARCHIVE HELPER & PT.AFS VIDEO SCANNER (SINGLE + SPLIT 0xC000 SFDs)
# ==============================================================================
SPLIT_SFD_PAYLOAD_SIZE = 0xBE00  # 48,640 B of raw SFD stream per chunk
SPLIT_SFD_CHUNK_SIZE = 0xC000    # 49,152 B total chunk (0xBE00 data + 0x1F0 zeros + 0x10 hash/pad)
SPLIT_SFD_ZERO_END = 0xBFF0


def align_2048(val: int) -> int:
    return (val + 0x7FF) & ~0x7FF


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

    def suggest_next_filename(self, default_ext=".sfd") -> str:
        existing_lower = {ent["name"].lower() for ent in self.entries}
        next_idx = len(self.entries)
        num = next_idx + 1
        while True:
            cand = f"video_{num:03d}{default_ext}"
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

    def replace_entries_and_save(self, overrides: dict, make_backup=True):
        for idx in overrides:
            if not (0 <= idx < len(self.entries)):
                raise IndexError(f"AFS entry index {idx} out of range.")
        target_entries = [dict(e) for e in self.entries]
        self._write_archive(target_entries, overrides, make_backup=make_backup)

    def append_entry_and_save(self, new_name: str, new_bytes: bytes, make_backup=True) -> int:
        clean_name = (new_name or "").strip()
        if not clean_name:
            clean_name = self.suggest_next_filename(".sfd")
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


def _parse_mpeg_pack_info(data: bytes, off: int):
    """
    If data[off:] starts with a valid MPEG-1 or MPEG-2 pack header (00 00 01 BA),
    returns (scr_ticks, has_system_header). Otherwise returns None.
    """
    if off < 0 or off + 16 > len(data):
        return None
    if data[off : off + 4] != b"\x00\x00\x01\xBA":
        return None
    b0 = data[off + 4]
    if (b0 & 0xF0) == 0x20:  # MPEG-1 pack header (12 bytes)
        b1, b2, b3, b4 = data[off + 5 : off + 9]
        if not ((b0 & 1) and (b2 & 1) and (b4 & 1)):
            return None
        scr = (((b0 >> 1) & 0x07) << 30) | (((b1 << 7) | (b2 >> 1)) << 15) | ((b3 << 7) | (b4 >> 1))
        has_sys = data[off + 12 : off + 16] == b"\x00\x00\x01\xBB"
        return scr, has_sys
    if (b0 & 0xC0) == 0x40:  # MPEG-2 pack header (14 + stuffing bytes)
        if off + 18 > len(data):
            return None
        b1, b2, b3, b4, b5 = data[off + 5 : off + 10]
        scr = (
            (((b0 >> 3) & 0x07) << 30)
            | ((((b0 & 0x03) << 13) | (b1 << 5) | (b2 >> 3)) << 15)
            | (((b2 & 0x03) << 13) | (b3 << 5) | (b4 >> 3))
        )
        stuff = data[off + 13] & 0x07
        nxt = off + 14 + stuff
        has_sys = (nxt + 4 <= len(data)) and (data[nxt : nxt + 4] == b"\x00\x00\x01\xBB")
        return scr, has_sys
    return None


def is_vridge_texture_obj(data: bytes, total_size: int = None) -> bool:
    """
    Returns True if the entry has a valid Vridge 8bpp LZSS texture table at 0x400 or 0x1800
    (matching PT.AFS battle_mae / bg / sd graphics and BK.AFS backgrounds).
    """
    full_len = total_size if total_size is not None else len(data)
    for tb in (0x400, 0x1800):
        if len(data) < tb + 12:
            continue
        num_sec = struct.unpack_from("<I", data, tb)[0]
        if not (1 <= num_sec < 50):
            continue
        tbl_bytes = 4 + (num_sec + 1) * 4
        if tb + tbl_bytes > len(data):
            continue
        offsets = struct.unpack_from(f"<{num_sec + 1}I", data, tb + 4)
        expected_first = (tbl_bytes + 15) & ~15
        if offsets[0] != expected_first and not (tbl_bytes <= offsets[0] <= expected_first + 0x20):
            continue
        if all(offsets[k] < offsets[k + 1] for k in range(num_sec)) and (tb + offsets[-1] <= full_len):
            return True
    return False


def _filename_series_prefix(name: str) -> str:
    stem = os.path.splitext(name)[0]
    m = re.match(r"^(.*?)(\d+)$", stem)
    return m.group(1).lower() if m else stem.lower()


def scan_pt_afs_videos(afs: AFSArchive):
    """
    Scans a PT.AFS archive, skips all Vridge texture .obj files, and returns
    (video_items, stats_dict).
    Automatically groups consecutive 0xC000-byte (0xBE00 payload + 0x200 trailer)
    split SFD chunks (e.g. b_charge000.obj .. b_charge007.obj) into unified
    video entries, using MPEG pack SCR timestamps & 00 00 01 BB system headers
    so chunk 004 (which re-aligns to 0x0000 after 4*0xBE00 = 95 sectors) stays
    grouped with 000..003 as one continuous SFD stream. Also preserves trailing
    zero-padded 0xC000 chunks when a split video is replaced by a shorter SFD.
    """
    videos = []
    texture_count = 0
    other_count = 0
    active_group = None

    def flush_group():
        nonlocal active_group
        if active_group is None:
            return
        idxs = active_group["indices"]
        names = active_group["names"]
        prefix = active_group["prefix"] or os.path.splitext(names[0])[0]
        payload_bytes = len(idxs) * SPLIT_SFD_PAYLOAD_SIZE
        first_i, last_i = idxs[0], idxs[-1]
        active_group["title"] = prefix
        active_group["payload_bytes"] = payload_bytes
        active_group["label"] = (
            f"{prefix}  [Split SFD: {len(idxs)} chunks, slots {first_i:03d}..{last_i:03d}, "
            f"{format_size(payload_bytes)} stream]"
        )
        videos.append(active_group)
        active_group = None

    with open(afs.path, "rb") as f:
        for i, ent in enumerate(afs.entries):
            sz = ent["size"]
            name = ent["name"]
            if sz == 0:
                flush_group()
                other_count += 1
                continue

            f.seek(ent["offset"])
            prefix_bytes = f.read(min(sz, 0x1880))

            # Check for 0xC000 split SFD chunk (0xBE00 payload + 0x1F0 zeros + 0x10 hash/pad)
            if sz == SPLIT_SFD_CHUNK_SIZE:
                f.seek(ent["offset"] + SPLIT_SFD_PAYLOAD_SIZE)
                trailer = f.read(SPLIT_SFD_ZERO_END - SPLIT_SFD_PAYLOAD_SIZE)
                if trailer == b"\x00" * (SPLIT_SFD_ZERO_END - SPLIT_SFD_PAYLOAD_SIZE):
                    pack_at_0 = _parse_mpeg_pack_info(prefix_bytes, 0x000)
                    pack_mid = None
                    for cand_off in (0x200, 0x400, 0x600):
                        pi = _parse_mpeg_pack_info(prefix_bytes, cand_off)
                        if pi is not None:
                            pack_mid = (cand_off, pi)
                            break

                    series_key = _filename_series_prefix(name)
                    is_trailing_zero_chunk = (
                        active_group is not None
                        and series_key == active_group["series_key"]
                        and i == active_group["indices"][-1] + 1
                        and prefix_bytes == b"\x00" * len(prefix_bytes)
                    )

                    if pack_at_0 is not None or pack_mid is not None or is_trailing_zero_chunk:
                        starts_new = False
                        chunk_scr = None

                        if active_group is None:
                            starts_new = True
                        elif series_key != active_group["series_key"] or i != active_group["indices"][-1] + 1:
                            starts_new = True
                        elif not is_trailing_zero_chunk:
                            expected_off = (-(len(active_group["indices"]) * SPLIT_SFD_PAYLOAD_SIZE)) % 0x800
                            if expected_off == 0 and pack_at_0 is not None:
                                scr0, has_sys0 = pack_at_0
                                chunk_scr = scr0
                                # A fresh video starts with a System Header (00 00 01 BB), SCR==0, or SCR reset
                                if has_sys0 or scr0 == 0 or (active_group["last_scr"] is not None and scr0 <= active_group["last_scr"]):
                                    starts_new = True
                            elif expected_off != 0 and pack_mid is not None and pack_mid[0] == expected_off:
                                chunk_scr = pack_mid[1][0]
                            elif pack_at_0 is not None and (pack_at_0[1] or pack_at_0[0] == 0):
                                starts_new = True
                                chunk_scr = pack_at_0[0]

                        if starts_new:
                            flush_group()
                            first_scr = pack_at_0[0] if pack_at_0 is not None else (pack_mid[1][0] if pack_mid else None)
                            active_group = {
                                "kind": "split_sfd",
                                "series_key": series_key,
                                "prefix": re.sub(r"\d+$", "", os.path.splitext(name)[0]) or os.path.splitext(name)[0],
                                "indices": [i],
                                "names": [name],
                                "last_scr": first_scr,
                            }
                        else:
                            active_group["indices"].append(i)
                            active_group["names"].append(name)
                            if chunk_scr is not None:
                                active_group["last_scr"] = chunk_scr
                        continue

            # Not a split chunk -> close any open split group
            flush_group()

            # Check for standalone SFD starting at 0x0000
            if _parse_mpeg_pack_info(prefix_bytes, 0x000) is not None:
                stem = os.path.splitext(name)[0]
                videos.append({
                    "kind": "single_sfd",
                    "title": stem,
                    "indices": [i],
                    "names": [name],
                    "payload_bytes": sz,
                    "label": f"[{i:03d}] {name}  [Single SFD, {format_size(sz)}]",
                })
                continue

            # Skip Vridge texture .obj files
            if is_vridge_texture_obj(prefix_bytes, total_size=sz):
                texture_count += 1
            else:
                other_count += 1

    flush_group()
    stats = {
        "total_entries": len(afs.entries),
        "video_count": len(videos),
        "split_video_count": sum(1 for v in videos if v["kind"] == "split_sfd"),
        "single_video_count": sum(1 for v in videos if v["kind"] == "single_sfd"),
        "texture_count": texture_count,
        "other_count": other_count,
    }
    return videos, stats


def reassemble_pt_afs_video(afs: AFSArchive, video_item: dict, out_sfd_path: str) -> int:
    """
    Reassembles a PT.AFS video item (either a single SFD slot or a multi-chunk
    0xBE00-payload split SFD like b_charge000..007) into a standard .sfd file.
    Returns total SFD bytes written.
    """
    total_written = 0
    with open(out_sfd_path, "wb") as out_f:
        if video_item["kind"] == "split_sfd":
            for idx in video_item["indices"]:
                chunk = afs.read_entry(idx)
                payload = chunk[:SPLIT_SFD_PAYLOAD_SIZE]
                out_f.write(payload)
                total_written += len(payload)
        else:
            raw = afs.read_entry(video_item["indices"][0])
            out_f.write(raw)
            total_written = len(raw)
    return total_written


def split_sfd_for_pt_chunks(sfd_bytes: bytes, slot_count: int):
    """
    Slices raw .sfd bytes into `slot_count` fixed 0xC000-byte PT.AFS chunks,
    each containing up to 0xBE00 bytes of SFD stream followed by 0x200 zero bytes.
    Raises ValueError if sfd_bytes exceeds slot_count * 0xBE00.
    """
    max_bytes = slot_count * SPLIT_SFD_PAYLOAD_SIZE
    if len(sfd_bytes) > max_bytes:
        needed_chunks = (len(sfd_bytes) + SPLIT_SFD_PAYLOAD_SIZE - 1) // SPLIT_SFD_PAYLOAD_SIZE
        raise ValueError(
            f"Built SFD is {len(sfd_bytes):,} bytes ({format_size(len(sfd_bytes))}), which exceeds the "
            f"{slot_count}-chunk capacity of {max_bytes:,} bytes ({format_size(max_bytes)}).\n"
            f"(It would require {needed_chunks} chunks instead of {slot_count}.)\n\n"
            f"Lower the video/audio bitrate or shorten the clip to fit within {max_bytes:,} bytes."
        )

    chunks = []
    for k in range(slot_count):
        start = k * SPLIT_SFD_PAYLOAD_SIZE
        part = sfd_bytes[start : start + SPLIT_SFD_PAYLOAD_SIZE]
        buf = bytearray(SPLIT_SFD_CHUNK_SIZE)
        buf[: len(part)] = part
        chunks.append(bytes(buf))
    return chunks


VIDEO_ENCODE_PRESETS = [
    {
        "key": "cutscene_640x448_m2v",
        "label": "Standard Cutscene (640x448 | MPEG-2 | 3000 kbps)",
        "width": 640,
        "height": 448,
        "codec": "mpeg2",
        "bitrate": 3000,
        "keep_source_res": False,
    },
    {
        "key": "pt_overlay_320x192_m1v",
        "label": "PT Battle Overlay (320x192 | MPEG-1 | 800 kbps)",
        "width": 320,
        "height": 192,
        "codec": "mpeg1",
        "bitrate": 800,
        "keep_source_res": False,
    },
    {
        "key": "pt_overlay_320x192_m2v",
        "label": "PT Battle Overlay (320x192 | MPEG-2 | 800 kbps)",
        "width": 320,
        "height": 192,
        "codec": "mpeg2",
        "bitrate": 800,
        "keep_source_res": False,
    },
    {
        "key": "keep_source_m2v",
        "label": "Keep Source Resolution (MPEG-2)",
        "width": None,
        "height": None,
        "codec": "mpeg2",
        "bitrate": None,
        "keep_source_res": True,
    },
    {
        "key": "keep_source_m1v",
        "label": "Keep Source Resolution (MPEG-1)",
        "width": None,
        "height": None,
        "codec": "mpeg1",
        "bitrate": None,
        "keep_source_res": True,
    },
    {
        "key": "custom",
        "label": "Custom Resolution & Codec",
        "width": None,
        "height": None,
        "codec": None,
        "bitrate": None,
        "keep_source_res": False,
    },
]


def inspect_sfd_stream_specs(sfd_bytes: bytes) -> dict:
    """
    Lightweight MPEG-1/MPEG-2 Program Stream probe.
    Extracts elementary video width, height, codec ('mpeg1' vs 'mpeg2') from
    00 00 01 B3 / B5 headers, plus CRI ADX sample_rate and channels if present.
    """
    vid_buf = bytearray()
    aud_buf = bytearray()
    n = len(sfd_bytes)
    pos = 0

    while pos < n - 4 and (len(vid_buf) < 32768 or len(aud_buf) < 64):
        idx = sfd_bytes.find(b"\x00\x00\x01", pos)
        if idx == -1 or idx + 4 > n:
            break
        pos = idx
        sid = sfd_bytes[pos + 3]

        if sid == 0xBA:
            if pos + 12 > n:
                break
            b0 = sfd_bytes[pos + 4]
            if (b0 & 0xC0) == 0x40 and pos + 14 <= n:
                pos = pos + 14 + (sfd_bytes[pos + 13] & 0x07)
            elif (b0 & 0xF0) == 0x20:
                pos += 12
            else:
                pos += 4
        elif sid == 0xBB:
            if pos + 6 > n:
                break
            pos = pos + 6 + struct.unpack_from(">H", sfd_bytes, pos + 4)[0]
        elif sid == 0xB9:
            pos += 4
        elif sid in (0xBC, 0xBD, 0xBE, 0xBF) or sid >= 0xF0:
            if pos + 6 > n:
                break
            plen = struct.unpack_from(">H", sfd_bytes, pos + 4)[0]
            pos = (pos + 4) if plen == 0 else (pos + 6 + plen)
        elif (0xC0 <= sid <= 0xDF) or (0xE0 <= sid <= 0xEF):
            if pos + 6 > n:
                break
            plen = struct.unpack_from(">H", sfd_bytes, pos + 4)[0]
            if plen == 0:
                pos += 4
                continue
            pkt_end = min(n, pos + 6 + plen)
            p = pos + 6
            if p < pkt_end:
                b0 = sfd_bytes[p]
                if (b0 & 0xC0) == 0x80:
                    payload_start = (p + 3 + sfd_bytes[p + 2]) if (p + 3 <= pkt_end) else pkt_end
                else:
                    while p < pkt_end and sfd_bytes[p] == 0xFF:
                        p += 1
                    if p < pkt_end and (sfd_bytes[p] & 0xC0) == 0x40:
                        p += 2
                    if p < pkt_end:
                        hi = sfd_bytes[p] & 0xF0
                        if hi == 0x20:
                            p += 5
                        elif hi == 0x30:
                            p += 10
                        elif sfd_bytes[p] == 0x0F:
                            p += 1
                    payload_start = p
            else:
                payload_start = pkt_end

            if payload_start < pkt_end:
                chunk = sfd_bytes[payload_start:pkt_end]
                if 0xE0 <= sid <= 0xEF and len(vid_buf) < 32768:
                    vid_buf.extend(chunk)
                elif 0xC0 <= sid <= 0xDF and len(aud_buf) < 64:
                    aud_buf.extend(chunk)
            pos = pkt_end
        else:
            pos += 3

    width = None
    height = None
    codec = None
    seq_idx = vid_buf.find(b"\x00\x00\x01\xB3")
    if seq_idx != -1 and seq_idx + 7 <= len(vid_buf):
        b0, b1, b2 = vid_buf[seq_idx + 4 : seq_idx + 7]
        width = (b0 << 4) | (b1 >> 4)
        height = ((b1 & 0x0F) << 8) | b2
        codec = "mpeg2" if b"\x00\x00\x01\xB5" in vid_buf[seq_idx:] else "mpeg1"

    audio_rate = None
    audio_channels = None
    if len(aud_buf) >= 12 and aud_buf[:2] == b"\x80\x00":
        audio_channels = aud_buf[7]
        audio_rate = struct.unpack_from(">I", aud_buf, 8)[0]

    return {
        "width": width,
        "height": height,
        "codec": codec,
        "audio_rate": audio_rate,
        "audio_channels": audio_channels,
    }


def inspect_pt_afs_video_specs(afs: AFSArchive, video_item: dict) -> dict:
    """Reads the opening ~128 KB of a PT.AFS video item and probes its resolution/codec/audio."""
    raw = bytearray()
    if video_item["kind"] == "split_sfd":
        for idx in video_item["indices"][:3]:
            chunk = afs.read_entry(idx)
            raw.extend(chunk[:SPLIT_SFD_PAYLOAD_SIZE])
            if len(raw) >= 0x20000:
                break
    else:
        ent = afs.entries[video_item["indices"][0]]
        with open(afs.path, "rb") as f:
            f.seek(ent["offset"])
            raw.extend(f.read(min(ent["size"], 0x20000)))
    return inspect_sfd_stream_specs(bytes(raw))


# ==============================================================================
# PURE-PYTHON CRI SOFDEC (.SFD) DEMUXER & SOFDEC AUDIO (.SFA/.ADX) NORMALIZER
# ==============================================================================
def demux_sfd(sfd_path: str, out_dir: str, progress_cb=None):
    """
    Demuxes a CRI Sofdec (.SFD) MPEG-1/MPEG-2 Program Stream into raw
    elementary video (.m2v/.m1v) and audio (.adx) files.
    Returns (video_files, audio_files).
    """
    base_name = os.path.splitext(os.path.basename(sfd_path))[0]
    file_size = os.path.getsize(sfd_path)
    if file_size < 16:
        raise ValueError("Selected SFD file is empty or too small.")

    video_handles = {}  # stream_id -> (tmp_path, file_obj)
    audio_handles = {}  # stream_id -> (tmp_path, file_obj)
    video_is_mpeg2 = {}

    def get_stream_handle(handles_map, stream_id, kind):
        if stream_id not in handles_map:
            tmp_path = os.path.join(out_dir, f".{base_name}_{kind}_{stream_id:02X}.tmp")
            handles_map[stream_id] = (tmp_path, open(tmp_path, "wb"))
        return handles_map[stream_id][1]

    try:
        with open(sfd_path, "rb") as f:
            mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                pos = 0
                last_pct = -1

                while pos < file_size - 4:
                    idx = mm.find(b"\x00\x00\x01", pos)
                    if idx == -1 or idx + 4 > file_size:
                        break
                    pos = idx
                    stream_id = mm[pos + 3]

                    # Pack header (0x000001BA)
                    if stream_id == 0xBA:
                        if pos + 12 > file_size:
                            break
                        b0 = mm[pos + 4]
                        if (b0 & 0xC0) == 0x40:  # MPEG-2 Pack Header
                            if pos + 14 > file_size:
                                break
                            stuffing = mm[pos + 13] & 0x07
                            pos = pos + 14 + stuffing
                        elif (b0 & 0xF0) == 0x20:  # MPEG-1 Pack Header
                            pos = pos + 12
                        else:
                            pos += 4

                    # System header (0x000001BB)
                    elif stream_id == 0xBB:
                        if pos + 6 > file_size:
                            break
                        hdr_len = struct.unpack_from(">H", mm, pos + 4)[0]
                        pos = pos + 6 + hdr_len

                    # Program End Code (0x000001B9)
                    elif stream_id == 0xB9:
                        pos += 4

                    # Padding / Sofdec Metadata / Private Streams
                    elif stream_id in (0xBC, 0xBD, 0xBE, 0xBF) or stream_id >= 0xF0:
                        if pos + 6 > file_size:
                            break
                        pes_len = struct.unpack_from(">H", mm, pos + 4)[0]
                        if pes_len == 0:
                            pos += 4
                        else:
                            pos = pos + 6 + pes_len

                    # Video (0xE0..0xEF) & Audio (0xC0..0xDF) PES packets
                    elif (0xC0 <= stream_id <= 0xDF) or (0xE0 <= stream_id <= 0xEF):
                        if pos + 6 > file_size:
                            break
                        pes_len = struct.unpack_from(">H", mm, pos + 4)[0]
                        if pes_len == 0:
                            pos += 4
                            continue

                        pkt_end = min(file_size, pos + 6 + pes_len)
                        p = pos + 6

                        if p < pkt_end:
                            b0 = mm[p]
                            if (b0 & 0xC0) == 0x80:  # MPEG-2 PES Header
                                if p + 3 <= pkt_end:
                                    opt_len = mm[p + 2]
                                    payload_start = p + 3 + opt_len
                                else:
                                    payload_start = pkt_end
                            else:  # MPEG-1 PES Header
                                while p < pkt_end and mm[p] == 0xFF:
                                    p += 1
                                if p < pkt_end and (mm[p] & 0xC0) == 0x40:
                                    p += 2
                                if p < pkt_end:
                                    hi = mm[p] & 0xF0
                                    if hi == 0x20:
                                        p += 5
                                    elif hi == 0x30:
                                        p += 10
                                    elif mm[p] == 0x0F:
                                        p += 1
                                payload_start = p
                        else:
                            payload_start = pkt_end

                        if payload_start < pkt_end:
                            payload = mm[payload_start:pkt_end]
                            if 0xE0 <= stream_id <= 0xEF:
                                fh = get_stream_handle(video_handles, stream_id, "vid")
                                if stream_id not in video_is_mpeg2 and b"\x00\x00\x01\xb5" in payload:
                                    video_is_mpeg2[stream_id] = True
                                fh.write(payload)
                            else:
                                fh = get_stream_handle(audio_handles, stream_id, "aud")
                                fh.write(payload)

                        pos = pkt_end

                    else:
                        pos += 3

                    if progress_cb:
                        pct = int((pos / file_size) * 100)
                        if pct != last_pct:
                            last_pct = pct
                            progress_cb(pct)
            finally:
                mm.close()
    except Exception:
        for tmp_path, fh in list(video_handles.values()) + list(audio_handles.values()):
            try:
                fh.close()
            except OSError:
                pass
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
        raise

    # Close and finalize stream filenames
    video_files = []
    sorted_vids = sorted(video_handles.items())
    for i, (sid, (tmp_path, fh)) in enumerate(sorted_vids):
        fh.close()
        ext = ".m2v" if video_is_mpeg2.get(sid, False) else ".m1v"
        suffix = "" if len(sorted_vids) == 1 else f"_v{i}"
        final_path = os.path.join(out_dir, f"{base_name}{suffix}{ext}")
        os.replace(tmp_path, final_path)
        video_files.append(final_path)

    audio_files = []
    sorted_auds = sorted(audio_handles.items())
    for i, (sid, (tmp_path, fh)) in enumerate(sorted_auds):
        fh.close()
        with open(tmp_path, "rb") as chk:
            hdr = chk.read(2)
        ext = ".adx" if hdr == b"\x80\x00" else ".bin"
        suffix = "" if len(sorted_auds) == 1 else f"_a{i}"
        final_path = os.path.join(out_dir, f"{base_name}{suffix}{ext}")
        os.replace(tmp_path, final_path)
        audio_files.append(final_path)

    if progress_cb:
        progress_cb(100)

    return video_files, audio_files


def normalize_adx_for_sofdec(src_path: str, dst_path: str, version: int = 4):
    """
    Rewrites an FFmpeg or standalone ADX into CRI Sofdec Audio (.sfa/.adx)
    matching stock SFD audio headers byte-for-byte:
    - 288-byte (0x0120) header: c_off = 0x011C, '(c)CRI' at 0x011A, version = 4
    - Fixes FFmpeg's total_samples = 0 bug by counting exact 18-byte/ch ADX frames
    - Appends a frame-aligned 0x8001 end-of-stream block
    """
    with open(src_path, "rb") as f:
        raw = f.read()

    if len(raw) < 36 or raw[:2] != b"\x80\x00":
        raise ValueError("Audio file does not have a valid CRI ADX header (0x8000).")

    orig_c_off = struct.unpack_from(">H", raw, 2)[0]
    orig_data_start = orig_c_off + 4
    enc_type = raw[4]
    block_size = raw[5]
    bit_depth = raw[6]
    channels = raw[7]
    sample_rate = struct.unpack_from(">I", raw, 8)[0]
    highpass = struct.unpack_from(">H", raw, 16)[0] or 500

    if enc_type != 3 or block_size != 18 or bit_depth != 4:
        raise ValueError(
            f"Unsupported ADX parameters for Sofdec Audio (enc={enc_type}, block={block_size}, bits={bit_depth})."
        )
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

    header = bytearray(0x0120)
    struct.pack_into(
        ">HHBBBBIIHBB",
        header,
        0,
        0x8000,         # +0x00: Magic
        0x011C,         # +0x02: Copyright offset (audio data begins at 0x0120)
        3,              # +0x04: Standard ADX encoding
        18,             # +0x05: Block size (18 bytes/ch)
        4,              # +0x06: Sample bit depth (4-bit ADPCM)
        channels,       # +0x07: Channels (1 or 2)
        sample_rate,    # +0x08: Sample rate (48000)
        total_samples,  # +0x0C: Exact total samples (> 0)
        highpass,       # +0x10: Cutoff frequency (500 Hz)
        version,        # +0x12: ADX version (4)
        0,              # +0x13: Flags (0 = unencrypted)
    )
    header[0x011A:0x0120] = b"(c)CRI"

    pad_len = frame_stride - 4
    footer = struct.pack(">HH", 0x8001, pad_len) + (b"\x00" * pad_len)

    with open(dst_path, "wb") as f:
        f.write(header)
        f.write(audio_bytes)
        f.write(footer)


def adx_needs_sofdec_fix(adx_path: str) -> bool:
    try:
        with open(adx_path, "rb") as f:
            hdr = f.read(0x0120)
        if len(hdr) < 0x0120 or hdr[:2] != b"\x80\x00":
            return True
        c_off = struct.unpack_from(">H", hdr, 2)[0]
        total_samples = struct.unpack_from(">I", hdr, 12)[0]
        return total_samples == 0 or c_off != 0x011C or hdr[0x011A:0x0120] != b"(c)CRI"
    except OSError:
        return True


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


# ==============================================================================
# MAIN APPLICATION
# ==============================================================================
class ShanaVideoHandler(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana Video Studio")
        self.geometry("850x660")
        self.minsize(780, 610)

        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("shana.graphics")
        except Exception:
            pass

        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        icon_path = os.path.join(self.base_dir, "mea.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass
        try:
            self.eval("tk::PlaceWindow . center")
        except Exception:
            pass

        # Tool Paths
        self.vbin_dir = os.path.join(self.base_dir, "VBin")
        self.ffmpeg_path = os.path.join(self.vbin_dir, "ffmpeg", "bin", "ffmpeg.exe")
        self.sfdmuxer_path = os.path.join(self.vbin_dir, "SFD_Muxer.exe")

        # PT.AFS state (separate for Extract and Pack tabs)
        self.ext_afs = None
        self.ext_afs_videos = []
        self.pk_afs = None
        self.pk_afs_videos = []

        self.var_save_reassembled_sfd = tk.BooleanVar(value=True)
        self.var_export_wav = tk.BooleanVar(value=False)
        self.var_export_mp4 = tk.BooleanVar(value=False)
        self.var_use_vid_audio = tk.BooleanVar(value=False)
        self.var_direct_sfd_inject = tk.BooleanVar(value=False)

        self.setup_ui()
        self.check_dependencies()

    def check_dependencies(self):
        missing = []
        if not os.path.exists(self.ffmpeg_path):
            missing.append("ffmpeg.exe (VBin/ffmpeg/bin/ffmpeg.exe)")
        if not os.path.exists(self.sfdmuxer_path):
            missing.append("SFD_Muxer.exe (VBin/SFD_Muxer.exe)")

        if missing:
            msg = "The following tools are missing from the VBin folder:\n\n"
            msg += "\n".join(f"• {m}" for m in missing)
            msg += "\n\nRaw SFD demuxing (.m2v/.m1v + .adx) and PT.AFS extraction/injection will still work, but MP4/WAV export and SFD encoding require these tools."
            messagebox.showwarning("Missing Dependencies", msg)

    def setup_ui(self):
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        self.tab_extract = ttk.Frame(self.notebook)
        self.tab_pack = ttk.Frame(self.notebook)

        self.notebook.add(self.tab_extract, text="  Extract SFD / PT.AFS (Demux)  ")
        self.notebook.add(self.tab_pack, text="  Encode, Pack & Inject SFD / PT.AFS  ")

        self.init_extract_tab()
        self.init_pack_tab()

    def _set_readonly_entry(self, entry_widget, value: str):
        entry_widget.config(state=tk.NORMAL)
        entry_widget.delete(0, tk.END)
        entry_widget.insert(0, value)
        entry_widget.config(state="readonly")

    # ==========================================
    # TAB 1: SFD / PT.AFS EXTRACTION (DEMUX)
    # ==========================================
    def init_extract_tab(self):
        frame = tk.LabelFrame(
            self.tab_extract,
            text="Extract Elementary Video (.m2v/.m1v) & Audio (.adx) from SFD or PT.AFS",
            padx=12, pady=10,
        )
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        frame.columnconfigure(1, weight=1)

        # Row 0: PT.AFS import
        tk.Label(frame, text="PT.AFS Archive (Optional):").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_ext_afs = tk.Entry(frame, state="readonly")
        self.ent_ext_afs.grid(row=0, column=1, sticky="ew", padx=6, pady=5)
        ext_afs_btns = tk.Frame(frame)
        ext_afs_btns.grid(row=0, column=2, sticky="w", pady=5)
        tk.Button(ext_afs_btns, text="Import PT.AFS...", bg="lightsteelblue", command=self._browse_ext_afs).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(ext_afs_btns, text="Clear", command=self._clear_ext_afs).pack(side=tk.LEFT)

        # Row 1-2: Collapsible PT.AFS Video dropdown + summary
        self.lbl_ext_afs_vid = tk.Label(frame, text="Video in PT.AFS:")
        self.cbo_ext_afs_vids = ttk.Combobox(frame, state="readonly")
        self.lbl_ext_afs_info = tk.Label(frame, text="", fg="navy", anchor="w")

        # Row 3: Standalone .SFD input
        tk.Label(frame, text="Or Standalone .SFD File:").grid(row=3, column=0, sticky="e", pady=5)
        self.ent_sfd_in = tk.Entry(frame)
        self.ent_sfd_in.grid(row=3, column=1, sticky="ew", padx=6, pady=5)
        tk.Button(
            frame, text="Browse...", width=10,
            command=self._browse_standalone_sfd_in,
        ).grid(row=3, column=2, sticky="w", pady=5)

        # Row 4: Output folder
        tk.Label(frame, text="Output Folder:").grid(row=4, column=0, sticky="e", pady=5)
        self.ent_sfd_out = tk.Entry(frame)
        self.ent_sfd_out.grid(row=4, column=1, sticky="ew", padx=6, pady=5)
        tk.Button(frame, text="Browse...", width=10, command=self.browse_sfd_out_dir).grid(row=4, column=2, sticky="w", pady=5)

        # Row 5: Options
        opt_frame = tk.LabelFrame(frame, text="Export Options", padx=10, pady=8)
        opt_frame.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(10, 8))

        tk.Checkbutton(
            opt_frame,
            text="Keep reassembled raw .SFD file (when extracting from PT.AFS)",
            variable=self.var_save_reassembled_sfd,
        ).pack(anchor="w", pady=2)

        tk.Checkbutton(
            opt_frame,
            text="Also convert extracted audio (.adx) to .WAV (Requires VBin FFmpeg)",
            variable=self.var_export_wav,
        ).pack(anchor="w", pady=2)

        tk.Checkbutton(
            opt_frame,
            text="Also export editable .MP4 (H.264 + AAC combined video/audio, Requires VBin FFmpeg)",
            variable=self.var_export_mp4,
        ).pack(anchor="w", pady=2)

        tk.Label(
            frame,
            text="Automatically detects non-texture videos in PT.AFS (grouping split 0xC000 chunks like b_charge000..007 into one .SFD) and demuxes bit-for-bit.",
            fg="gray40",
            justify="left",
            wraplength=740,
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(2, 8))

        self.ext_progress = ttk.Progressbar(frame, mode="determinate")
        self.ext_progress.grid(row=7, column=0, columnspan=3, sticky="ew", padx=20, pady=(4, 10))

        self.btn_extract = tk.Button(
            frame, text="Extract SFD", command=self.start_extract_thread,
            bg="lightblue", font=("Arial", 11, "bold"), padx=16, pady=4
        )
        self.btn_extract.grid(row=8, column=0, columnspan=3, pady=4)

        self.lbl_ext_status = tk.Label(frame, text="Ready.", fg="gray")
        self.lbl_ext_status.grid(row=9, column=0, columnspan=3, pady=(4, 0))

    def _browse_ext_afs(self):
        p = filedialog.askopenfilename(
            title="Select PT.AFS Archive",
            filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")],
        )
        if not p:
            return
        try:
            afs = AFSArchive(p)
            videos, stats = scan_pt_afs_videos(afs)
            if not videos:
                messagebox.showinfo(
                    "No Videos Found",
                    f"Scanned {os.path.basename(p)} ({stats['total_entries']} entries: "
                    f"{stats['texture_count']} textures, {stats['other_count']} other).\n\n"
                    f"No SFD or split-SFD video entries were found.",
                )
                return
            self.ext_afs = afs
            self.ext_afs_videos = videos
            self._set_readonly_entry(self.ent_ext_afs, p)
            self.ent_sfd_in.delete(0, tk.END)
            self.cbo_ext_afs_vids["values"] = [v["label"] for v in videos]
            self.cbo_ext_afs_vids.current(0)
            self.lbl_ext_afs_info.config(
                text=(
                    f"Found {stats['video_count']} video(s) "
                    f"({stats['split_video_count']} split SFD, {stats['single_video_count']} single SFD) — "
                    f"skipped {stats['texture_count']} texture(s)"
                )
            )
            self.lbl_ext_afs_vid.grid(row=1, column=0, sticky="e", pady=4)
            self.cbo_ext_afs_vids.grid(row=1, column=1, columnspan=2, sticky="ew", padx=6, pady=4)
            self.lbl_ext_afs_info.grid(row=2, column=1, columnspan=2, sticky="w", padx=6, pady=(0, 4))
            if not self.ent_sfd_out.get().strip():
                self.ent_sfd_out.insert(0, os.path.dirname(p))
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e))

    def _clear_ext_afs(self):
        self.ext_afs = None
        self.ext_afs_videos = []
        self._set_readonly_entry(self.ent_ext_afs, "")
        self.cbo_ext_afs_vids["values"] = []
        self.cbo_ext_afs_vids.set("")
        self.lbl_ext_afs_vid.grid_forget()
        self.cbo_ext_afs_vids.grid_forget()
        self.lbl_ext_afs_info.grid_forget()

    def _browse_standalone_sfd_in(self):
        p = filedialog.askopenfilename(filetypes=[("Sofdec Video", "*.sfd *.SFD"), ("All Files", "*.*")])
        if p:
            self._clear_ext_afs()
            self.ent_sfd_in.delete(0, tk.END)
            self.ent_sfd_in.insert(0, p)
            if not self.ent_sfd_out.get().strip():
                self.ent_sfd_out.insert(0, os.path.dirname(p))

    def browse_sfd_out_dir(self):
        initial = self.ent_sfd_out.get().strip() or self.base_dir
        folder = filedialog.askdirectory(title="Select Output Folder for Extracted SFD Streams", initialdir=initial)
        if folder:
            self.ent_sfd_out.delete(0, tk.END)
            self.ent_sfd_out.insert(0, folder)

    def start_extract_thread(self):
        out_dir = self.ent_sfd_out.get().strip()
        want_wav = self.var_export_wav.get()
        want_mp4 = self.var_export_mp4.get()
        keep_sfd = self.var_save_reassembled_sfd.get()

        pt_afs_job = None
        sfd_in = ""

        if self.ext_afs is not None:
            idx = self.cbo_ext_afs_vids.current()
            if idx < 0 or idx >= len(self.ext_afs_videos):
                messagebox.showerror("Error", "Select a video from the PT.AFS dropdown.")
                return
            pt_afs_job = (self.ext_afs, self.ext_afs_videos[idx], keep_sfd)
            if not out_dir:
                out_dir = os.path.dirname(self.ext_afs.path)
                self.ent_sfd_out.insert(0, out_dir)
        else:
            sfd_in = self.ent_sfd_in.get().strip()
            if not sfd_in or not os.path.exists(sfd_in):
                messagebox.showerror("Error", "Please import a PT.AFS archive or select an existing .SFD file.")
                return
            if not out_dir:
                out_dir = os.path.dirname(sfd_in)
                self.ent_sfd_out.insert(0, out_dir)

        if (want_wav or want_mp4) and not os.path.exists(self.ffmpeg_path):
            messagebox.showerror(
                "Missing FFmpeg",
                "ffmpeg.exe was not found in VBin/ffmpeg/bin/.\nUncheck the FFmpeg export options to extract raw .m2v/.m1v/.adx only.",
            )
            return

        os.makedirs(out_dir, exist_ok=True)
        self.btn_extract.config(state=tk.DISABLED)
        self.ext_progress.configure(value=0)
        self.update_status("Preparing SFD extraction...", label=self.lbl_ext_status, color="blue")

        threading.Thread(
            target=self.run_sfd_extract_pipeline,
            args=(sfd_in, pt_afs_job, out_dir, want_wav, want_mp4),
            daemon=True,
        ).start()

    def run_sfd_extract_pipeline(self, sfd_in, pt_afs_job, out_dir, want_wav, want_mp4):
        temp_reassembled = None
        saved_sfd_paths = []
        try:
            def prog(pct):
                self.after(0, lambda p=pct: self.ext_progress.configure(value=p))

            if pt_afs_job is not None:
                afs, video_item, keep_sfd = pt_afs_job
                title = video_item["title"]
                self.update_status(f"Reassembling {title} from {os.path.basename(afs.path)}...", label=self.lbl_ext_status, color="blue")
                if keep_sfd:
                    sfd_in = os.path.join(out_dir, f"{title}.sfd")
                    reassemble_pt_afs_video(afs, video_item, sfd_in)
                    saved_sfd_paths.append(sfd_in)
                else:
                    temp_reassembled = os.path.join(out_dir, f".{title}_tmp.sfd")
                    reassemble_pt_afs_video(afs, video_item, temp_reassembled)
                    sfd_in = temp_reassembled
                display_base = title
            else:
                display_base = os.path.splitext(os.path.basename(sfd_in))[0]

            self.update_status("Demuxing SFD streams...", label=self.lbl_ext_status, color="blue")
            video_files, audio_files = demux_sfd(sfd_in, out_dir, progress_cb=prog)
            if not video_files and not audio_files:
                raise ValueError("No MPEG video or ADX audio packets were found in this file.")

            if temp_reassembled is not None:
                renamed_vids = []
                for idx_v, vp in enumerate(video_files):
                    ext = os.path.splitext(vp)[1]
                    suf = "" if len(video_files) == 1 else f"_v{idx_v}"
                    dst_v = os.path.join(out_dir, f"{display_base}{suf}{ext}")
                    os.replace(vp, dst_v)
                    renamed_vids.append(dst_v)
                video_files = renamed_vids

                renamed_auds = []
                for idx_a, ap in enumerate(audio_files):
                    ext = os.path.splitext(ap)[1]
                    suf = "" if len(audio_files) == 1 else f"_a{idx_a}"
                    dst_a = os.path.join(out_dir, f"{display_base}{suf}{ext}")
                    os.replace(ap, dst_a)
                    renamed_auds.append(dst_a)
                audio_files = renamed_auds

            extra_files = []
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

            if want_wav and audio_files:
                self.update_status("Converting extracted ADX to WAV...", label=self.lbl_ext_status, color="blue")
                for aud_path in audio_files:
                    wav_path = os.path.splitext(aud_path)[0] + ".wav"
                    cmd_wav = [self.ffmpeg_path, "-y", "-i", aud_path, "-c:a", "pcm_s16le", wav_path]
                    subprocess.run(cmd_wav, check=True, capture_output=True, text=True, creationflags=creation_flags)
                    extra_files.append(wav_path)

            if want_mp4 and video_files:
                self.update_status("Exporting editable MP4 via FFmpeg...", label=self.lbl_ext_status, color="blue")
                mp4_path = os.path.join(out_dir, f"{display_base}_editable.mp4")
                cmd_mp4 = [self.ffmpeg_path, "-y", "-i", video_files[0]]
                if audio_files:
                    cmd_mp4.extend(["-i", audio_files[0]])
                cmd_mp4.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18"])
                if audio_files:
                    cmd_mp4.extend(["-c:a", "aac", "-b:a", "256k"])
                cmd_mp4.append(mp4_path)
                subprocess.run(cmd_mp4, check=True, capture_output=True, text=True, creationflags=creation_flags)
                extra_files.append(mp4_path)

            all_outputs = saved_sfd_paths + video_files + audio_files + extra_files
            summary_lines = [
                f"• {os.path.basename(p)} ({format_size(os.path.getsize(p))})"
                for p in all_outputs
            ]
            self.update_status("SFD Extraction Complete!", label=self.lbl_ext_status, color="green")
            self.after(
                0,
                lambda: messagebox.showinfo(
                    "Extraction Complete",
                    f"Extracted to:\n{out_dir}\n\nFiles created:\n" + "\n".join(summary_lines),
                ),
            )

        except subprocess.CalledProcessError as e:
            self.update_status("FFmpeg conversion failed.", label=self.lbl_ext_status, color="red")
            err_tail = (e.stderr or str(e))[-1000:]
            self.after(0, lambda msg=err_tail: messagebox.showerror("FFmpeg Error", f"Raw demux succeeded, but FFmpeg failed:\n\n{msg}"))
        except Exception as e:
            self.update_status("Extraction failed.", label=self.lbl_ext_status, color="red")
            self.after(0, lambda err=str(e): messagebox.showerror("Extraction Error", err))
        finally:
            if temp_reassembled and os.path.exists(temp_reassembled):
                try:
                    os.remove(temp_reassembled)
                except OSError:
                    pass
            self.after(0, lambda: self.btn_extract.config(state=tk.NORMAL))

    # ==========================================
    # TAB 2: SFD ENCODING, MUXING & PT.AFS INJECTION
    # ==========================================
    def init_pack_tab(self):
        frame = tk.LabelFrame(self.tab_pack, text="Build PS2-Compliant SFD & Optionally Inject into PT.AFS", padx=12, pady=10)
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        frame.columnconfigure(1, weight=1)

        # Row 0: Video / ready SFD input
        tk.Label(frame, text="Edited Video (MP4/M2V/SFD):").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_pk_vid = tk.Entry(frame)
        self.ent_pk_vid.grid(row=0, column=1, sticky="ew", padx=6, pady=5)
        tk.Button(
            frame, text="Browse...", width=10,
            command=self._browse_pk_vid,
        ).grid(row=0, column=2, sticky="w", pady=5)

        # Row 1: Checkboxes (Use audio from video / Direct SFD inject)
        chk_row = tk.Frame(frame)
        chk_row.grid(row=1, column=1, columnspan=2, sticky="w", padx=4, pady=(0, 4))
        self.chk_use_vid_audio = tk.Checkbutton(
            chk_row,
            text="Use audio track from video file",
            variable=self.var_use_vid_audio,
            command=self._sync_pack_field_states,
        )
        self.chk_use_vid_audio.pack(side=tk.LEFT, padx=(0, 14))
        self.chk_direct_sfd = tk.Checkbutton(
            chk_row,
            text="Input is already a ready .SFD (skip encode/mux)",
            variable=self.var_direct_sfd_inject,
            command=self._sync_pack_field_states,
        )
        self.chk_direct_sfd.pack(side=tk.LEFT)

        # Row 2: Audio input
        tk.Label(frame, text="Edited Audio (WAV/ADX):").grid(row=2, column=0, sticky="e", pady=5)
        self.ent_pk_aud = tk.Entry(frame)
        self.ent_pk_aud.grid(row=2, column=1, sticky="ew", padx=6, pady=5)
        self.btn_pk_aud_browse = tk.Button(
            frame, text="Browse...", width=10,
            command=lambda: self.browse_file(self.ent_pk_aud, [("Audio Files", "*.wav *.adx *.sfa *.mp3 *.flac *.ogg"), ("All Files", "*.*")])
        )
        self.btn_pk_aud_browse.grid(row=2, column=2, sticky="w", pady=5)

        # Row 3: Video Resolution / Codec Preset dropdown
        tk.Label(frame, text="Encode Preset:").grid(row=3, column=0, sticky="e", pady=5)
        self.cbo_vid_preset = ttk.Combobox(
            frame,
            state="readonly",
            values=[p["label"] for p in VIDEO_ENCODE_PRESETS],
        )
        self.cbo_vid_preset.current(0)
        self.cbo_vid_preset.grid(row=3, column=1, columnspan=2, sticky="ew", padx=6, pady=5)
        self.cbo_vid_preset.bind("<<ComboboxSelected>>", self._on_vid_preset_selected)

        # Row 4: Explicit Codec, Resolution, Video Bitrate & Audio Sample Rate controls
        cfg_row = tk.Frame(frame)
        cfg_row.grid(row=4, column=0, columnspan=3, sticky="w", pady=5)

        tk.Label(cfg_row, text="Codec:", width=24, anchor="e").pack(side=tk.LEFT)
        self.cbo_vid_codec = ttk.Combobox(
            cfg_row, state="readonly", width=13,
            values=["MPEG-2 (.m2v)", "MPEG-1 (.m1v)"]
        )
        self.cbo_vid_codec.current(0)
        self.cbo_vid_codec.pack(side=tk.LEFT, padx=(6, 12))
        self.cbo_vid_codec.bind("<<ComboboxSelected>>", self._on_manual_encode_edit)

        tk.Label(cfg_row, text="Size:").pack(side=tk.LEFT)
        self.ent_vid_w = tk.Entry(cfg_row, width=5)
        self.ent_vid_w.insert(0, "640")
        self.ent_vid_w.pack(side=tk.LEFT, padx=(4, 2))
        tk.Label(cfg_row, text="x").pack(side=tk.LEFT)
        self.ent_vid_h = tk.Entry(cfg_row, width=5)
        self.ent_vid_h.insert(0, "448")
        self.ent_vid_h.pack(side=tk.LEFT, padx=(2, 12))
        self.ent_vid_w.bind("<KeyRelease>", self._on_manual_res_edit)
        self.ent_vid_h.bind("<KeyRelease>", self._on_manual_res_edit)

        tk.Label(cfg_row, text="Video (kbps):").pack(side=tk.LEFT)
        self.ent_vid_bitrate = tk.Entry(cfg_row, width=7)
        self.ent_vid_bitrate.insert(0, "3000")
        self.ent_vid_bitrate.pack(side=tk.LEFT, padx=(4, 12))

        tk.Label(cfg_row, text="Audio (Hz):").pack(side=tk.LEFT)
        self.cbo_aud_rate = ttk.Combobox(
            cfg_row, state="readonly", width=7,
            values=["48000", "44100", "32000", "24000", "22050"]
        )
        self.cbo_aud_rate.set("48000")
        self.cbo_aud_rate.pack(side=tk.LEFT, padx=(4, 0))

        # Row 5: Optional Target PT.AFS
        tk.Label(frame, text="Target PT.AFS (Optional):").grid(row=5, column=0, sticky="e", pady=5)
        self.ent_pk_afs = tk.Entry(frame, state="readonly")
        self.ent_pk_afs.grid(row=5, column=1, sticky="ew", padx=6, pady=5)
        pk_afs_btns = tk.Frame(frame)
        pk_afs_btns.grid(row=5, column=2, sticky="w", pady=5)
        tk.Button(pk_afs_btns, text="Import PT.AFS...", bg="lightsteelblue", command=self._browse_pk_afs).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(pk_afs_btns, text="Clear", command=self._clear_pk_afs).pack(side=tk.LEFT)

        # Row 6-7: Collapsible PT.AFS Target Video dropdown + size budget / stock specs readout
        self.lbl_pk_afs_vid = tk.Label(frame, text="Target Video in PT.AFS:")
        self.cbo_pk_afs_vids = ttk.Combobox(frame, state="readonly")
        self.cbo_pk_afs_vids.bind("<<ComboboxSelected>>", self._on_pk_afs_vid_selected)
        self.lbl_pk_afs_budget = tk.Label(frame, text="", fg="darkblue", anchor="w", justify="left", wraplength=580)

        # Row 8: Standalone Output .SFD
        tk.Label(frame, text="Standalone Output .SFD:").grid(row=8, column=0, sticky="e", pady=5)
        self.ent_pk_out = tk.Entry(frame)
        self.ent_pk_out.grid(row=8, column=1, sticky="ew", padx=6, pady=5)
        tk.Button(
            frame, text="Browse...", width=10,
            command=lambda: self.browse_save(self.ent_pk_out, [("SFD Video", "*.sfd *.SFD")])
        ).grid(row=8, column=2, sticky="w", pady=5)

        tk.Label(
            frame,
            text="Auto-detects resolution, codec (MPEG-1/2), and ADX sample rate when selecting a PT.AFS video. Prompts before modifying PT.AFS.",
            justify="left",
            fg="gray40",
            wraplength=760,
        ).grid(row=9, column=0, columnspan=3, pady=(10, 8), sticky="w")

        self.btn_pack = tk.Button(
            frame, text="Encode, Mux & Save / Inject SFD", command=self.start_mux_thread,
            bg="lightgreen", font=("Arial", 11, "bold"), padx=14, pady=4
        )
        self.btn_pack.grid(row=10, column=0, columnspan=3, pady=6)

        self.lbl_pk_status = tk.Label(frame, text="Ready.", fg="gray")
        self.lbl_pk_status.grid(row=11, column=0, columnspan=3, pady=(4, 0))

    def _current_preset(self) -> dict:
        idx = self.cbo_vid_preset.current()
        if 0 <= idx < len(VIDEO_ENCODE_PRESETS):
            return VIDEO_ENCODE_PRESETS[idx]
        return VIDEO_ENCODE_PRESETS[0]

    def _select_preset_by_key(self, key: str):
        for i, p in enumerate(VIDEO_ENCODE_PRESETS):
            if p["key"] == key:
                self.cbo_vid_preset.current(i)
                self._on_vid_preset_selected()
                return

    def _on_vid_preset_selected(self, event=None):
        p = self._current_preset()
        if p["codec"] == "mpeg1":
            self.cbo_vid_codec.current(1)
        elif p["codec"] == "mpeg2":
            self.cbo_vid_codec.current(0)

        if p["width"] is not None and p["height"] is not None:
            self.ent_vid_w.config(state=tk.NORMAL)
            self.ent_vid_h.config(state=tk.NORMAL)
            self.ent_vid_w.delete(0, tk.END)
            self.ent_vid_w.insert(0, str(p["width"]))
            self.ent_vid_h.delete(0, tk.END)
            self.ent_vid_h.insert(0, str(p["height"]))

        if p["bitrate"] is not None:
            self.ent_vid_bitrate.config(state=tk.NORMAL)
            self.ent_vid_bitrate.delete(0, tk.END)
            self.ent_vid_bitrate.insert(0, str(p["bitrate"]))

        self._sync_pack_field_states()

    def _on_manual_res_edit(self, event=None):
        p = self._current_preset()
        if p["key"] != "custom":
            for i, item in enumerate(VIDEO_ENCODE_PRESETS):
                if item["key"] == "custom":
                    self.cbo_vid_preset.current(i)
                    break

    def _on_manual_encode_edit(self, event=None):
        p = self._current_preset()
        is_m1 = self.cbo_vid_codec.current() == 1
        if p["keep_source_res"]:
            target_key = "keep_source_m1v" if is_m1 else "keep_source_m2v"
            for i, item in enumerate(VIDEO_ENCODE_PRESETS):
                if item["key"] == target_key:
                    self.cbo_vid_preset.current(i)
                    break
        elif p["key"] in ("pt_overlay_320x192_m1v", "pt_overlay_320x192_m2v"):
            target_key = "pt_overlay_320x192_m1v" if is_m1 else "pt_overlay_320x192_m2v"
            for i, item in enumerate(VIDEO_ENCODE_PRESETS):
                if item["key"] == target_key:
                    self.cbo_vid_preset.current(i)
                    break
        elif p["key"] != "custom":
            for i, item in enumerate(VIDEO_ENCODE_PRESETS):
                if item["key"] == "custom":
                    self.cbo_vid_preset.current(i)
                    break

    def _browse_pk_vid(self):
        p = filedialog.askopenfilename(
            filetypes=[("Video & SFD Files", "*.mp4 *.avi *.m2v *.m1v *.mkv *.mov *.sfd *.SFD"), ("All Files", "*.*")]
        )
        if not p:
            return
        self.ent_pk_vid.delete(0, tk.END)
        self.ent_pk_vid.insert(0, p)
        is_sfd = p.lower().endswith(".sfd")
        self.var_direct_sfd_inject.set(is_sfd)
        self._sync_pack_field_states()
        if not is_sfd and not self.ent_pk_out.get().strip():
            self.ent_pk_out.insert(0, os.path.splitext(p)[0] + "_Final.sfd")

    def _sync_pack_field_states(self):
        direct_sfd = self.var_direct_sfd_inject.get()
        use_vid_aud = self.var_use_vid_audio.get()
        keep_src_res = self._current_preset()["keep_source_res"]

        self.chk_use_vid_audio.config(state=tk.DISABLED if direct_sfd else tk.NORMAL)
        aud_state = tk.DISABLED if (direct_sfd or use_vid_aud) else tk.NORMAL
        self.ent_pk_aud.config(state=aud_state)
        self.btn_pk_aud_browse.config(state=aud_state)

        enc_cbo_state = tk.DISABLED if direct_sfd else "readonly"
        enc_ent_state = tk.DISABLED if direct_sfd else tk.NORMAL
        res_ent_state = tk.DISABLED if (direct_sfd or keep_src_res) else tk.NORMAL

        self.cbo_vid_preset.config(state=enc_cbo_state)
        self.cbo_vid_codec.config(state=enc_cbo_state)
        self.ent_vid_w.config(state=res_ent_state)
        self.ent_vid_h.config(state=res_ent_state)
        self.ent_vid_bitrate.config(state=enc_ent_state)
        self.cbo_aud_rate.config(state=enc_cbo_state)

    def _browse_pk_afs(self):
        p = filedialog.askopenfilename(
            title="Select Target PT.AFS Archive",
            filetypes=[("AFS Archive", "*.AFS *.afs"), ("All Files", "*.*")],
        )
        if not p:
            return
        try:
            afs = AFSArchive(p)
            videos, stats = scan_pt_afs_videos(afs)
            if not videos:
                messagebox.showinfo(
                    "No Videos Found",
                    f"Scanned {os.path.basename(p)} ({stats['total_entries']} entries: "
                    f"{stats['texture_count']} textures, {stats['other_count']} other).\n\n"
                    f"No SFD or split-SFD video entries were found.",
                )
                return
            self.pk_afs = afs
            self.pk_afs_videos = videos
            self._set_readonly_entry(self.ent_pk_afs, p)
            self.cbo_pk_afs_vids["values"] = [v["label"] for v in videos]
            self.cbo_pk_afs_vids.current(0)
            self.lbl_pk_afs_vid.grid(row=6, column=0, sticky="e", pady=4)
            self.cbo_pk_afs_vids.grid(row=6, column=1, columnspan=2, sticky="ew", padx=6, pady=4)
            self.lbl_pk_afs_budget.grid(row=7, column=1, columnspan=2, sticky="w", padx=6, pady=(0, 4))
            self._on_pk_afs_vid_selected()
        except Exception as e:
            messagebox.showerror("AFS Load Error", str(e))

    def _on_pk_afs_vid_selected(self, event=None):
        if not self.pk_afs or not self.pk_afs_videos:
            return
        idx = self.cbo_pk_afs_vids.current()
        if idx < 0 or idx >= len(self.pk_afs_videos):
            return
        v = self.pk_afs_videos[idx]

        # Probe stock stream resolution, codec (MPEG-1 vs MPEG-2), and ADX sample rate
        specs = {}
        try:
            specs = inspect_pt_afs_video_specs(self.pk_afs, v)
        except Exception:
            specs = {}

        sw = specs.get("width")
        sh = specs.get("height")
        scodec = specs.get("codec")
        srate = specs.get("audio_rate")
        sch = specs.get("audio_channels")

        spec_parts = []
        if sw and sh:
            spec_parts.append(f"{sw}x{sh}")
        if scodec:
            spec_parts.append(scodec.upper().replace("MPEG", "MPEG-"))
        if srate:
            ch_txt = f" {sch}ch" if sch else ""
            spec_parts.append(f"{srate}Hz{ch_txt} ADX")
        spec_str = f"  |  Stock: {', '.join(spec_parts)}" if spec_parts else ""

        # Auto-apply matching preset so user doesn't accidentally upscale or overflow split chunks
        if (sw, sh) == (320, 192):
            self._select_preset_by_key("pt_overlay_320x192_m2v" if scodec == "mpeg2" else "pt_overlay_320x192_m1v")
        elif (sw, sh) == (640, 448) and scodec != "mpeg1":
            self._select_preset_by_key("cutscene_640x448_m2v")
        elif sw and sh:
            self._select_preset_by_key("custom")
            self.cbo_vid_codec.current(1 if scodec == "mpeg1" else 0)
            self.ent_vid_w.config(state=tk.NORMAL)
            self.ent_vid_h.config(state=tk.NORMAL)
            self.ent_vid_w.delete(0, tk.END); self.ent_vid_w.insert(0, str(sw))
            self.ent_vid_h.delete(0, tk.END); self.ent_vid_h.insert(0, str(sh))
            self.ent_vid_bitrate.config(state=tk.NORMAL)
            self.ent_vid_bitrate.delete(0, tk.END)
            self.ent_vid_bitrate.insert(0, "800" if v["kind"] == "split_sfd" else "3000")
            self._sync_pack_field_states()
        elif v["kind"] == "split_sfd":
            self._select_preset_by_key("pt_overlay_320x192_m1v")
        else:
            self._select_preset_by_key("cutscene_640x448_m2v")

        if srate and str(srate) in self.cbo_aud_rate["values"]:
            self.cbo_aud_rate.set(str(srate))

        if v["kind"] == "split_sfd":
            n = len(v["indices"])
            max_b = n * SPLIT_SFD_PAYLOAD_SIZE
            self.lbl_pk_afs_budget.config(
                text=(
                    f"Split SFD budget: max {max_b:,} B ({format_size(max_b)}) across {n} fixed 0xC000 chunks "
                    f"(slots {v['indices'][0]:03d}..{v['indices'][-1]:03d}){spec_str}"
                ),
                fg="darkblue",
            )
        else:
            self.lbl_pk_afs_budget.config(
                text=(
                    f"Single SFD slot [{v['indices'][0]:03d}] {v['names'][0]} "
                    f"(current: {v['payload_bytes']:,} B){spec_str}"
                ),
                fg="darkgreen",
            )

    def _clear_pk_afs(self):
        self.pk_afs = None
        self.pk_afs_videos = []
        self._set_readonly_entry(self.ent_pk_afs, "")
        self.cbo_pk_afs_vids["values"] = []
        self.cbo_pk_afs_vids.set("")
        self.lbl_pk_afs_vid.grid_forget()
        self.cbo_pk_afs_vids.grid_forget()
        self.lbl_pk_afs_budget.grid_forget()

    def _prompt_pt_afs_inject_dialog(self, afs: AFSArchive, video_item: dict, sfd_bytes: bytes):
        """
        Prompts the user before modifying PT.AFS with the built/selected SFD:
          - For split_sfd: Replace N chunks (0xBE00 payload -> 0xC000 padded) / Export .sfd / Cancel
          - For single_sfd: Replace slot / Append new SFD / Export .sfd / Cancel
        Returns (action, append_filename).
        """
        afs_name = os.path.basename(afs.path)
        new_sz = len(sfd_bytes)
        is_split = video_item["kind"] == "split_sfd"
        suggested_name = afs.suggest_next_filename(".sfd")

        can_replace = True
        overflow_msg = None
        if is_split:
            n_slots = len(video_item["indices"])
            max_bytes = n_slots * SPLIT_SFD_PAYLOAD_SIZE
            if new_sz > max_bytes:
                can_replace = False
                needed = (new_sz + SPLIT_SFD_PAYLOAD_SIZE - 1) // SPLIT_SFD_PAYLOAD_SIZE
                overflow_msg = (
                    f"SFD ({new_sz:,} B) exceeds {n_slots}-chunk limit of {max_bytes:,} B "
                    f"(needs {needed} chunks). Lower bitrate or export standalone."
                )

        default_choice = "replace" if can_replace else "export"
        result = {"action": "cancel", "name": suggested_name}

        dlg = tk.Toplevel(self)
        dlg.title(f"Inject SFD into {afs_name}")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(False, False)

        container = tk.Frame(dlg, padx=14, pady=12)
        container.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            container,
            text=f"Archive: {afs_name}  |  Built SFD size: {new_sz:,} B ({format_size(new_sz)})",
            font=("Segoe UI", 9, "bold"),
            fg="navy",
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))

        choice_var = tk.StringVar(value=default_choice)

        if is_split:
            idxs = video_item["indices"]
            n_slots = len(idxs)
            max_bytes = n_slots * SPLIT_SFD_PAYLOAD_SIZE
            if can_replace:
                tk.Radiobutton(
                    container,
                    text=(
                        f"Split & replace '{video_item['title']}' ({n_slots} chunks: slots "
                        f"{idxs[0]:03d}..{idxs[-1]:03d}, using {new_sz:,} / {max_bytes:,} B)"
                    ),
                    variable=choice_var,
                    value="replace",
                    anchor="w",
                ).pack(fill=tk.X, pady=2)
            else:
                tk.Label(container, text=overflow_msg, fg="firebrick", justify=tk.LEFT, wraplength=520, anchor="w").pack(fill=tk.X, pady=2)
        else:
            slot_idx = video_item["indices"][0]
            slot_name = video_item["names"][0]
            old_sz = video_item["payload_bytes"]
            tk.Radiobutton(
                container,
                text=f"Replace slot [{slot_idx:03d}] {slot_name}  ({old_sz:,} B -> {new_sz:,} B, {new_sz - old_sz:+,} B)",
                variable=choice_var,
                value="replace",
                anchor="w",
            ).pack(fill=tk.X, pady=2)

            tk.Radiobutton(
                container,
                text=f"Append as new SFD at end of {afs_name} (New Slot [{len(afs.entries):03d}])",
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
                tk.Label(name_row, text="(headerless AFS)", fg="gray45").pack(side=tk.LEFT, padx=(6, 0))

            def update_name_state(*_):
                ent_name.config(state=tk.NORMAL if (choice_var.get() == "append" and afs.has_dir) else tk.DISABLED)

            choice_var.trace_add("write", update_name_state)
            update_name_state()

        tk.Radiobutton(
            container,
            text="Export as a standalone .SFD file instead...",
            variable=choice_var,
            value="export",
            anchor="w",
        ).pack(fill=tk.X, pady=(4, 6))

        notes = []
        if not os.path.exists(afs.path + ".bak"):
            notes.append("• A one-time .bak backup will be created before modifying PT.AFS.")
        if is_split:
            notes.append("• Each chunk stores 0xBE00 bytes of SFD stream zero-padded to 0xC000 (24 sectors).")
        if notes:
            tk.Label(container, text="\n".join(notes), fg="gray35", justify=tk.LEFT, anchor="w").pack(fill=tk.X, pady=(2, 8))

        def on_confirm():
            act = choice_var.get()
            fname = suggested_name
            if act == "append" and not is_split:
                fname = ent_name.get().strip()
                if afs.has_dir:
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
        self.wait_window(dlg)
        return result["action"], result["name"]

    def start_mux_thread(self):
        vid_in = self.ent_pk_vid.get().strip()
        direct_sfd = self.var_direct_sfd_inject.get()
        use_vid_audio = self.var_use_vid_audio.get()
        aud_in = self.ent_pk_aud.get().strip()
        out_file = self.ent_pk_out.get().strip()
        vid_bit = self.ent_vid_bitrate.get().strip()

        if not vid_in or not os.path.exists(vid_in):
            messagebox.showerror("Error", "Please select an existing input video (or .SFD) file.")
            return

        has_afs = self.pk_afs is not None and len(self.pk_afs_videos) > 0
        if not has_afs and not out_file:
            messagebox.showerror("Error", "Please import a target PT.AFS archive or specify a Standalone Output .SFD path.")
            return

        if direct_sfd:
            if not has_afs:
                messagebox.showerror("Error", "Direct .SFD injection requires importing a target PT.AFS archive.")
                return
            try:
                with open(vid_in, "rb") as f:
                    sfd_bytes = f.read()
                if _parse_mpeg_pack_info(sfd_bytes, 0) is None:
                    if not messagebox.askyesno(
                        "Non-Standard SFD Header",
                        "Selected file does not start with a standard MPEG pack header (00 00 01 BA).\n\nInject it into PT.AFS anyway?",
                    ):
                        return
                self._finalize_sfd_output(sfd_bytes, out_file)
            except Exception as e:
                messagebox.showerror("Read Error", str(e))
            return

        try:
            vid_bit_int = int(vid_bit)
            if vid_bit_int <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Error", "Please enter a valid positive integer for Video Bitrate (kbps).")
            return

        try:
            aud_rate = int(self.cbo_aud_rate.get().strip())
            if aud_rate <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Error", "Please select a valid Audio Sample Rate (Hz).")
            return

        preset = self._current_preset()
        keep_source_res = preset["keep_source_res"]
        codec = "mpeg1" if self.cbo_vid_codec.current() == 1 else "mpeg2"
        target_w, target_h = None, None
        if not keep_source_res:
            try:
                target_w = int(self.ent_vid_w.get().strip())
                target_h = int(self.ent_vid_h.get().strip())
                if target_w <= 0 or target_h <= 0 or (target_w % 2) != 0 or (target_h % 2) != 0:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Invalid Resolution", "Width and Height must be positive even integers (e.g. 640x448 or 320x192).")
                return

        if use_vid_audio:
            if vid_in.lower().endswith((".m2v", ".m1v")):
                messagebox.showerror(
                    "No Audio in Elementary Video",
                    "Raw .m2v / .m1v files only contain video and have no audio track.\n\n"
                    "Uncheck 'Use audio track from video file' and pick a separate audio file, or choose a video container like .mp4 / .avi.",
                )
                return
        else:
            if not aud_in or not os.path.exists(aud_in):
                messagebox.showerror("Error", "Please select an existing audio file (or check 'Use audio track from video file').")
                return

        if not os.path.exists(self.ffmpeg_path) or not os.path.exists(self.sfdmuxer_path):
            messagebox.showerror("Error", "FFmpeg or SFD_Muxer not found in VBin.")
            return

        encode_cfg = {
            "codec": codec,
            "width": target_w,
            "height": target_h,
            "keep_source_res": keep_source_res,
            "vid_bit": vid_bit_int,
            "aud_rate": aud_rate,
        }

        self.btn_pack.config(state=tk.DISABLED)
        self.update_status("Processing... Please wait (this may take a minute).", label=self.lbl_pk_status, color="blue")
        threading.Thread(
            target=self.run_multiplex_pipeline,
            args=(vid_in, aud_in, use_vid_audio, out_file, encode_cfg, has_afs),
            daemon=True,
        ).start()

    def run_multiplex_pipeline(self, vid_in, aud_in, use_vid_audio, out_file, encode_cfg, has_afs):
        codec = encode_cfg["codec"]
        target_w = encode_cfg["width"]
        target_h = encode_cfg["height"]
        keep_source_res = encode_cfg["keep_source_res"]
        vid_bit = encode_cfg["vid_bit"]
        aud_rate = encode_cfg["aud_rate"]

        vid_ext = ".m1v" if codec == "mpeg1" else ".m2v"
        vcodec_name = "mpeg1video" if codec == "mpeg1" else "mpeg2video"

        temp_video = os.path.normpath(os.path.join(self.base_dir, f"temp_video_clean{vid_ext}"))
        temp_audio_raw = os.path.normpath(os.path.join(self.base_dir, "temp_audio_raw.adx"))
        temp_audio = os.path.normpath(os.path.join(self.base_dir, "temp_audio_clean.sfa"))
        fd_sfd, temp_sfd = tempfile.mkstemp(prefix="shana_mux_", suffix=".sfd", dir=self.base_dir)
        os.close(fd_sfd)
        temp_sfd = os.path.normpath(temp_sfd)
        created_temp_audio = False
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            # 1. ENCODE VIDEO (NTSC 29.97 fps MPEG-1 or MPEG-2 for PS2 Sofdec)
            res_desc = "source res" if keep_source_res else f"{target_w}x{target_h}"
            self.update_status(f"Step 1/3: Encoding {codec.upper()} Video ({res_desc}, {vid_bit} kbps)...")
            cmd_vid = [
                self.ffmpeg_path, "-y", "-i", os.path.normpath(vid_in),
                "-c:v", vcodec_name, "-pix_fmt", "yuv420p",
                "-r", "30000/1001",
            ]
            if not keep_source_res and target_w and target_h:
                cmd_vid.extend(["-s", f"{target_w}x{target_h}"])
                if (target_w, target_h) == (640, 448):
                    cmd_vid.extend(["-aspect", "4:3"])

            buf_k = 1835 if vid_bit >= 1500 else max(327, min(1835, vid_bit))
            cmd_vid.extend(["-b:v", f"{vid_bit}k", "-maxrate", f"{vid_bit}k"])
            if codec == "mpeg2":
                cmd_vid.extend(["-minrate", f"{vid_bit}k"])
            cmd_vid.extend(["-bufsize", f"{buf_k}k", "-g", "15", "-bf", "2", "-an", temp_video])

            subprocess.run(cmd_vid, check=True, capture_output=True, text=True, creationflags=creation_flags)

            # 2. ENCODE & NORMALIZE AUDIO FOR SOFDEC (Stereo CRI Sofdec Audio)
            if use_vid_audio:
                self.update_status(f"Step 2/3: Extracting & Encoding Audio from Video ({aud_rate} Hz SFA)...")
                created_temp_audio = True
                cmd_aud = [
                    self.ffmpeg_path, "-y", "-i", os.path.normpath(vid_in),
                    "-vn", "-c:a", "adpcm_adx", "-ac", "2", "-ar", str(aud_rate), temp_audio_raw
                ]
                subprocess.run(cmd_aud, check=True, capture_output=True, text=True, creationflags=creation_flags)
                normalize_adx_for_sofdec(temp_audio_raw, temp_audio, version=4)
                mux_audio = temp_audio
            elif aud_in.lower().endswith((".adx", ".sfa")):
                norm_in = os.path.normpath(aud_in)
                if adx_needs_sofdec_fix(norm_in):
                    self.update_status("Step 2/3: Normalizing ADX header to Sofdec Audio (.sfa)...")
                    created_temp_audio = True
                    normalize_adx_for_sofdec(norm_in, temp_audio, version=4)
                    mux_audio = temp_audio
                else:
                    self.update_status("Step 2/3: Using existing Sofdec Audio directly...")
                    mux_audio = norm_in
            else:
                self.update_status(f"Step 2/3: Encoding Audio ({aud_rate} Hz SFA)...")
                created_temp_audio = True
                cmd_aud = [
                    self.ffmpeg_path, "-y", "-i", os.path.normpath(aud_in),
                    "-vn", "-c:a", "adpcm_adx", "-ac", "2", "-ar", str(aud_rate), temp_audio_raw
                ]
                subprocess.run(cmd_aud, check=True, capture_output=True, text=True, creationflags=creation_flags)
                normalize_adx_for_sofdec(temp_audio_raw, temp_audio, version=4)
                mux_audio = temp_audio

            # 3. MULTIPLEX (write to clean temp path; auto-fallback to ADX v3 if SFD_Muxer rejects v4)
            if os.path.exists(temp_sfd):
                os.remove(temp_sfd)
            self.update_status("Step 3/3: Interleaving with SFD_Muxer...")
            cmd_mux = [
                self.sfdmuxer_path, "-v", temp_video, "-a", mux_audio, "-o", temp_sfd
            ]
            try:
                subprocess.run(cmd_mux, check=True, capture_output=True, text=True, creationflags=creation_flags)
            except subprocess.CalledProcessError as mux_err:
                if (mux_err.returncode & 0xFFFFFFFF) == 0x80001101 and created_temp_audio:
                    src_for_v3 = temp_audio_raw if os.path.exists(temp_audio_raw) else os.path.normpath(aud_in)
                    self.update_status("Step 3/3: Retrying SFD_Muxer with ADX v3 header...")
                    normalize_adx_for_sofdec(src_for_v3, temp_audio, version=3)
                    if os.path.exists(temp_sfd):
                        os.remove(temp_sfd)
                    subprocess.run(cmd_mux, check=True, capture_output=True, text=True, creationflags=creation_flags)
                else:
                    raise

            if has_afs:
                with open(temp_sfd, "rb") as sf:
                    sfd_bytes = sf.read()
                self.after(0, lambda b=sfd_bytes, o=out_file: self._finalize_sfd_output(b, o))
            else:
                norm_out = os.path.normpath(out_file)
                os.replace(temp_sfd, norm_out)
                self.update_status("Success! SFD File Created.", color="green")
                self.after(0, lambda p=norm_out: messagebox.showinfo("Success", f"File successfully built and saved to:\n{p}"))

        except subprocess.CalledProcessError as e:
            self.update_status("Error occurred during processing.", color="red")
            parts = []
            if e.stdout and e.stdout.strip():
                parts.append("STDOUT:\n" + e.stdout.strip())
            if e.stderr and e.stderr.strip():
                parts.append("STDERR:\n" + e.stderr.strip())
            code_hex = f"0x{e.returncode & 0xFFFFFFFF:08X}"
            header = f"Exit Code: {e.returncode} ({code_hex})\n"
            error_details = header + ("\n\n".join(parts) if parts else str(e))
            self.after(
                0,
                lambda msg=error_details[-1500:]: messagebox.showerror(
                    "Pipeline Error",
                    f"A background process failed to execute.\n\nTerminal Output:\n{msg}",
                ),
            )
        except Exception as e:
            self.update_status("Error occurred during processing.", color="red")
            self.after(0, lambda err=str(e): messagebox.showerror("Pipeline Error", err))
        finally:
            for p, should_rm in (
                (temp_video, True),
                (temp_audio_raw, True),
                (temp_audio, created_temp_audio),
                (temp_sfd, True),
            ):
                if should_rm and os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            self.after(0, lambda: self.btn_pack.config(state=tk.NORMAL))

    def _finalize_sfd_output(self, sfd_bytes: bytes, standalone_out: str):
        """Main-thread completion handler when PT.AFS is loaded: prompts Replace / Append / Export."""
        if self.pk_afs is not None and self.pk_afs_videos:
            sel_i = self.cbo_pk_afs_vids.current()
            if sel_i < 0 or sel_i >= len(self.pk_afs_videos):
                sel_i = 0
            video_item = self.pk_afs_videos[sel_i]
            action, append_name = self._prompt_pt_afs_inject_dialog(self.pk_afs, video_item, sfd_bytes)
            if action == "cancel":
                self.update_status("Save cancelled.", color="gray")
                return

            if action == "replace":
                try:
                    if video_item["kind"] == "split_sfd":
                        idxs = video_item["indices"]
                        chunks = split_sfd_for_pt_chunks(sfd_bytes, len(idxs))
                        overrides = {slot_idx: chunk for slot_idx, chunk in zip(idxs, chunks)}
                        self.pk_afs.replace_entries_and_save(overrides, make_backup=True)
                        self.pk_afs_videos, _ = scan_pt_afs_videos(self.pk_afs)
                        self.cbo_pk_afs_vids["values"] = [v["label"] for v in self.pk_afs_videos]
                        if sel_i < len(self.pk_afs_videos):
                            self.cbo_pk_afs_vids.current(sel_i)
                        self._on_pk_afs_vid_selected()
                        self.update_status(f"Injected {len(idxs)} split chunks into {os.path.basename(self.pk_afs.path)}!", color="green")
                        messagebox.showinfo(
                            "PT.AFS Updated",
                            f"Split and reinserted '{video_item['title']}' into {os.path.basename(self.pk_afs.path)}!\n\n"
                            f"Slots updated: {idxs[0]:03d}..{idxs[-1]:03d} ({len(idxs)} chunks x 0xC000)\n"
                            f"SFD stream size: {len(sfd_bytes):,} / {len(idxs) * SPLIT_SFD_PAYLOAD_SIZE:,} B",
                        )
                    else:
                        slot_idx = video_item["indices"][0]
                        slot_name = video_item["names"][0]
                        self.pk_afs.replace_entries_and_save({slot_idx: sfd_bytes}, make_backup=True)
                        self.pk_afs_videos, _ = scan_pt_afs_videos(self.pk_afs)
                        self.cbo_pk_afs_vids["values"] = [v["label"] for v in self.pk_afs_videos]
                        if sel_i < len(self.pk_afs_videos):
                            self.cbo_pk_afs_vids.current(sel_i)
                        self._on_pk_afs_vid_selected()
                        self.update_status(f"Replaced [{slot_idx:03d}] {slot_name} in {os.path.basename(self.pk_afs.path)}!", color="green")
                        messagebox.showinfo(
                            "PT.AFS Updated",
                            f"Replaced SFD in {os.path.basename(self.pk_afs.path)}!\n\n"
                            f"Slot: [{slot_idx:03d}] {slot_name} ({len(sfd_bytes):,} bytes)",
                        )
                except Exception as e:
                    self.update_status("PT.AFS injection failed.", color="red")
                    messagebox.showerror("PT.AFS Save Error", str(e))
                return

            if action == "append":
                try:
                    new_idx = self.pk_afs.append_entry_and_save(append_name, sfd_bytes, make_backup=True)
                    new_ent = self.pk_afs.entries[new_idx]
                    self.pk_afs_videos, _ = scan_pt_afs_videos(self.pk_afs)
                    self.cbo_pk_afs_vids["values"] = [v["label"] for v in self.pk_afs_videos]
                    new_vid_pos = next((k for k, v in enumerate(self.pk_afs_videos) if new_idx in v["indices"]), 0)
                    self.cbo_pk_afs_vids.current(new_vid_pos)
                    self._on_pk_afs_vid_selected()
                    self.update_status(f"Appended [{new_idx:03d}] {new_ent['name']} to {os.path.basename(self.pk_afs.path)}!", color="green")
                    messagebox.showinfo(
                        "Appended to PT.AFS",
                        f"Appended new SFD to {os.path.basename(self.pk_afs.path)}!\n\n"
                        f"New Slot: [{new_idx:03d}] {new_ent['name']} ({len(sfd_bytes):,} bytes)\n"
                        f"Total Entries: {len(self.pk_afs.entries)}",
                    )
                except Exception as e:
                    self.update_status("PT.AFS append failed.", color="red")
                    messagebox.showerror("PT.AFS Append Error", str(e))
                return

            default_name = f"{video_item['title']}.sfd"
        else:
            default_name = "output.sfd"

        if not standalone_out:
            standalone_out = filedialog.asksaveasfilename(
                title="Save Built .SFD As...",
                initialfile=default_name,
                defaultextension=".sfd",
                filetypes=[("SFD Video", "*.sfd *.SFD"), ("All Files", "*.*")],
            )
            if not standalone_out:
                self.update_status("Save cancelled.", color="gray")
                return

        try:
            with open(standalone_out, "wb") as f:
                f.write(sfd_bytes)
            self.update_status("Success! SFD File Created.", color="green")
            messagebox.showinfo("Success", f"File successfully built and saved to:\n{standalone_out}")
        except Exception as e:
            self.update_status("Save failed.", color="red")
            messagebox.showerror("Save Error", str(e))

    # ==========================================
    # UTILITIES
    # ==========================================
    def update_status(self, msg, label=None, color="blue"):
        target_label = label if label else self.lbl_pk_status
        self.after(0, lambda: target_label.config(text=msg, fg=color))

    def browse_file(self, entry_widget, filetypes):
        p = filedialog.askopenfilename(filetypes=filetypes)
        if p:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, p)
            if entry_widget == self.ent_sfd_in and not self.ent_sfd_out.get().strip():
                self.ent_sfd_out.insert(0, os.path.dirname(p))
            elif entry_widget == self.ent_pk_vid and not self.ent_pk_out.get().strip():
                self.ent_pk_out.insert(0, os.path.splitext(p)[0] + "_Final.sfd")

    def browse_save(self, entry_widget, filetypes):
        default_ext = filetypes[0][1].split()[0].replace("*", "")
        p = filedialog.asksaveasfilename(defaultextension=default_ext, filetypes=filetypes)
        if p:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, p)


if __name__ == "__main__":
    app = ShanaVideoHandler()
    app.mainloop()
