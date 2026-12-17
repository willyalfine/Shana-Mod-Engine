import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import mmap
import os
import struct
import subprocess
import threading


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
        self.geometry("740x500")
        self.minsize(700, 480)
        self.resizable(True, False)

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
        self.eval("tk::PlaceWindow . center")

        # Tool Paths
        self.vbin_dir = os.path.join(self.base_dir, "VBin")
        self.ffmpeg_path = os.path.join(self.vbin_dir, "ffmpeg", "bin", "ffmpeg.exe")
        self.sfdmuxer_path = os.path.join(self.vbin_dir, "SFD_Muxer.exe")

        self.var_export_wav = tk.BooleanVar(value=False)
        self.var_export_mp4 = tk.BooleanVar(value=False)
        self.var_use_vid_audio = tk.BooleanVar(value=False)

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
            msg += "\n\nRaw SFD demuxing (.m2v + .adx) will still work, but MP4/WAV export and SFD packing require these tools."
            messagebox.showwarning("Missing Dependencies", msg)

    def setup_ui(self):
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        self.tab_extract = ttk.Frame(self.notebook)
        self.tab_pack = ttk.Frame(self.notebook)

        self.notebook.add(self.tab_extract, text="  Extract SFD (Demux)  ")
        self.notebook.add(self.tab_pack, text="  Encode & Pack SFD (FFmpeg + SFD_Muxer)  ")

        self.init_extract_tab()
        self.init_pack_tab()

    # ==========================================
    # TAB 1: SFD EXTRACTION (DEMUX)
    # ==========================================
    def init_extract_tab(self):
        frame = tk.LabelFrame(
            self.tab_extract,
            text="Extract Elementary Video (.m2v/.m1v) & Audio (.adx) from SFD",
            padx=12, pady=12,
        )
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        frame.columnconfigure(1, weight=1)

        tk.Label(frame, text="Input .SFD File:").grid(row=0, column=0, sticky="e", pady=6)
        self.ent_sfd_in = tk.Entry(frame)
        self.ent_sfd_in.grid(row=0, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(
            frame, text="Browse...", width=10,
            command=lambda: self.browse_file(self.ent_sfd_in, [("Sofdec Video", "*.sfd *.SFD"), ("All Files", "*.*")])
        ).grid(row=0, column=2, pady=6)

        tk.Label(frame, text="Output Folder:").grid(row=1, column=0, sticky="e", pady=6)
        self.ent_sfd_out = tk.Entry(frame)
        self.ent_sfd_out.grid(row=1, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(frame, text="Browse...", width=10, command=self.browse_sfd_out_dir).grid(row=1, column=2, pady=6)

        opt_frame = tk.LabelFrame(frame, text="Optional Editable Exports (Requires VBin FFmpeg)", padx=10, pady=8)
        opt_frame.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(12, 8))

        tk.Checkbutton(
            opt_frame,
            text="Also convert extracted audio (.adx) to .WAV",
            variable=self.var_export_wav,
        ).pack(anchor="w", pady=2)

        tk.Checkbutton(
            opt_frame,
            text="Also export editable .MP4 (H.264 + AAC combined video/audio)",
            variable=self.var_export_mp4,
        ).pack(anchor="w", pady=2)

        tk.Label(
            frame,
            text="Always extracts raw .m2v (or .m1v) and .adx streams bit-for-bit without re-encoding.",
            fg="gray40",
            justify="left",
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 10))

        self.ext_progress = ttk.Progressbar(frame, mode="determinate")
        self.ext_progress.grid(row=4, column=0, columnspan=3, sticky="ew", padx=20, pady=(4, 12))

        self.btn_extract = tk.Button(
            frame, text="Extract SFD", command=self.start_extract_thread,
            bg="lightblue", font=("Arial", 11, "bold"), padx=16, pady=4
        )
        self.btn_extract.grid(row=5, column=0, columnspan=3, pady=4)

        self.lbl_ext_status = tk.Label(frame, text="Ready.", fg="gray")
        self.lbl_ext_status.grid(row=6, column=0, columnspan=3, pady=(6, 0))

    def browse_sfd_out_dir(self):
        initial = self.ent_sfd_out.get().strip() or self.base_dir
        folder = filedialog.askdirectory(title="Select Output Folder for Extracted SFD Streams", initialdir=initial)
        if folder:
            self.ent_sfd_out.delete(0, tk.END)
            self.ent_sfd_out.insert(0, folder)

    def start_extract_thread(self):
        sfd_in = self.ent_sfd_in.get().strip()
        out_dir = self.ent_sfd_out.get().strip()

        if not sfd_in or not os.path.exists(sfd_in):
            messagebox.showerror("Error", "Please select an existing .SFD file.")
            return
        if not out_dir:
            out_dir = os.path.dirname(sfd_in)
            self.ent_sfd_out.insert(0, out_dir)

        want_wav = self.var_export_wav.get()
        want_mp4 = self.var_export_mp4.get()
        if (want_wav or want_mp4) and not os.path.exists(self.ffmpeg_path):
            messagebox.showerror(
                "Missing FFmpeg",
                "ffmpeg.exe was not found in VBin/ffmpeg/bin/.\nUncheck the FFmpeg export options to extract raw .m2v/.adx only.",
            )
            return

        os.makedirs(out_dir, exist_ok=True)
        self.btn_extract.config(state=tk.DISABLED)
        self.ext_progress.configure(value=0)
        self.update_status("Demuxing SFD streams...", label=self.lbl_ext_status, color="blue")

        threading.Thread(
            target=self.run_sfd_extract_pipeline,
            args=(sfd_in, out_dir, want_wav, want_mp4),
            daemon=True,
        ).start()

    def run_sfd_extract_pipeline(self, sfd_in, out_dir, want_wav, want_mp4):
        try:
            def prog(pct):
                self.after(0, lambda p=pct: self.ext_progress.configure(value=p))

            video_files, audio_files = demux_sfd(sfd_in, out_dir, progress_cb=prog)
            if not video_files and not audio_files:
                raise ValueError("No MPEG video or ADX audio packets were found in this file.")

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
                base_name = os.path.splitext(os.path.basename(sfd_in))[0]
                mp4_path = os.path.join(out_dir, f"{base_name}_editable.mp4")
                cmd_mp4 = [self.ffmpeg_path, "-y", "-i", video_files[0]]
                if audio_files:
                    cmd_mp4.extend(["-i", audio_files[0]])
                cmd_mp4.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18"])
                if audio_files:
                    cmd_mp4.extend(["-c:a", "aac", "-b:a", "256k"])
                cmd_mp4.append(mp4_path)
                subprocess.run(cmd_mp4, check=True, capture_output=True, text=True, creationflags=creation_flags)
                extra_files.append(mp4_path)

            all_outputs = video_files + audio_files + extra_files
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
            self.after(0, lambda: self.btn_extract.config(state=tk.NORMAL))

    # ==========================================
    # TAB 2: SFD ENCODING & MUXING
    # ==========================================
    def init_pack_tab(self):
        frame = tk.LabelFrame(self.tab_pack, text="Build PS2-Compliant SFD", padx=12, pady=12)
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        frame.columnconfigure(1, weight=1)

        tk.Label(frame, text="Edited Video (MP4/AVI/M2V):").grid(row=0, column=0, sticky="e", pady=6)
        self.ent_pk_vid = tk.Entry(frame)
        self.ent_pk_vid.grid(row=0, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(
            frame, text="Browse...", width=10,
            command=lambda: self.browse_file(self.ent_pk_vid, [("Video Files", "*.mp4 *.avi *.m2v *.m1v *.mkv *.mov"), ("All Files", "*.*")])
        ).grid(row=0, column=2, pady=6)

        self.chk_use_vid_audio = tk.Checkbutton(
            frame,
            text="Use audio track from video file (extract & encode directly)",
            variable=self.var_use_vid_audio,
            command=self.toggle_video_audio_mode,
        )
        self.chk_use_vid_audio.grid(row=1, column=1, columnspan=2, sticky="w", padx=4, pady=(0, 4))

        tk.Label(frame, text="Edited Audio (WAV/ADX):").grid(row=2, column=0, sticky="e", pady=6)
        self.ent_pk_aud = tk.Entry(frame)
        self.ent_pk_aud.grid(row=2, column=1, sticky="ew", padx=6, pady=6)
        self.btn_pk_aud_browse = tk.Button(
            frame, text="Browse...", width=10,
            command=lambda: self.browse_file(self.ent_pk_aud, [("Audio Files", "*.wav *.adx *.sfa *.mp3 *.flac *.ogg"), ("All Files", "*.*")])
        )
        self.btn_pk_aud_browse.grid(row=2, column=2, pady=6)

        tk.Label(frame, text="Video Bitrate (kbps):").grid(row=3, column=0, sticky="e", pady=6)
        self.ent_vid_bitrate = tk.Entry(frame, width=15)
        self.ent_vid_bitrate.insert(0, "3000")
        self.ent_vid_bitrate.grid(row=3, column=1, sticky="w", padx=6, pady=6)

        tk.Label(frame, text="Audio Bitrate (kbps):").grid(row=4, column=0, sticky="e", pady=6)
        self.ent_aud_bitrate = tk.Entry(frame, width=15)
        self.ent_aud_bitrate.insert(0, "256")
        self.ent_aud_bitrate.grid(row=4, column=1, sticky="w", padx=6, pady=6)

        tk.Label(frame, text="Output .SFD File:").grid(row=5, column=0, sticky="e", pady=6)
        self.ent_pk_out = tk.Entry(frame)
        self.ent_pk_out.grid(row=5, column=1, sticky="ew", padx=6, pady=6)
        tk.Button(
            frame, text="Browse...", width=10,
            command=lambda: self.browse_save(self.ent_pk_out, [("SFD Video", "*.sfd *.SFD")])
        ).grid(row=5, column=2, pady=6)

        tk.Label(
            frame,
            text="Transcodes video to 640x448 (15 GOP) and encodes non-ADX audio to 48000 Hz Sofdec ADX before interleaving.",
            justify="left",
            fg="gray40",
        ).grid(row=6, column=0, columnspan=3, pady=(12, 10), sticky="w")

        self.btn_pack = tk.Button(
            frame, text="Encode & Mux to SFD", command=self.start_mux_thread,
            bg="lightgreen", font=("Arial", 11, "bold"), padx=14, pady=4
        )
        self.btn_pack.grid(row=7, column=0, columnspan=3, pady=6)

        self.lbl_pk_status = tk.Label(frame, text="Ready.", fg="gray")
        self.lbl_pk_status.grid(row=8, column=0, columnspan=3, pady=(4, 0))

    def toggle_video_audio_mode(self):
        state = tk.DISABLED if self.var_use_vid_audio.get() else tk.NORMAL
        self.ent_pk_aud.config(state=state)
        self.btn_pk_aud_browse.config(state=state)

    def start_mux_thread(self):
        vid_in = self.ent_pk_vid.get().strip()
        use_vid_audio = self.var_use_vid_audio.get()
        aud_in = self.ent_pk_aud.get().strip()
        out_file = self.ent_pk_out.get().strip()
        vid_bit = self.ent_vid_bitrate.get().strip()
        aud_bit = self.ent_aud_bitrate.get().strip()

        if not vid_in or not out_file or not vid_bit or not aud_bit:
            messagebox.showerror("Error", "Please fill in the video path, output path, and bitrates.")
            return
        if not os.path.exists(vid_in):
            messagebox.showerror("Error", "Selected video file does not exist.")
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

        self.btn_pack.config(state=tk.DISABLED)
        self.update_status("Processing... Please wait (this may take a minute).", label=self.lbl_pk_status, color="blue")
        threading.Thread(
            target=self.run_multiplex_pipeline,
            args=(vid_in, aud_in, use_vid_audio, out_file, vid_bit, aud_bit),
            daemon=True,
        ).start()

    def run_multiplex_pipeline(self, vid_in, aud_in, use_vid_audio, out_file, vid_bit, aud_bit):
        out_file = os.path.normpath(out_file)
        temp_video = os.path.normpath(os.path.join(self.base_dir, "temp_video_clean.m2v"))
        temp_audio_raw = os.path.normpath(os.path.join(self.base_dir, "temp_audio_raw.adx"))
        temp_audio = os.path.normpath(os.path.join(self.base_dir, "temp_audio_clean.sfa"))
        temp_sfd = os.path.normpath(out_file + ".tmp.sfd")
        created_temp_audio = False
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            # 1. ENCODE VIDEO (NTSC 29.97 fps MPEG-2 for PS2 Sofdec)
            self.update_status(f"Step 1/3: Encoding Video ({vid_bit} kbps)...")
            cmd_vid = [
                self.ffmpeg_path, "-y", "-i", os.path.normpath(vid_in),
                "-c:v", "mpeg2video", "-pix_fmt", "yuv420p",
                "-r", "30000/1001", "-s", "640x448", "-aspect", "4:3",
                "-b:v", f"{vid_bit}k", "-maxrate", f"{vid_bit}k", "-minrate", f"{vid_bit}k",
                "-bufsize", "1835k", "-g", "15", "-bf", "2", "-an", temp_video
            ]
            subprocess.run(cmd_vid, check=True, capture_output=True, text=True, creationflags=creation_flags)

            # 2. ENCODE & NORMALIZE AUDIO FOR SOFDEC (48 kHz Stereo CRI Sofdec Audio)
            if use_vid_audio:
                self.update_status("Step 2/3: Extracting & Encoding Audio from Video (48 kHz SFA)...")
                created_temp_audio = True
                cmd_aud = [
                    self.ffmpeg_path, "-y", "-i", os.path.normpath(vid_in),
                    "-vn", "-c:a", "adpcm_adx", "-ac", "2", "-ar", "48000", temp_audio_raw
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
                self.update_status("Step 2/3: Encoding Audio (48 kHz SFA)...")
                created_temp_audio = True
                cmd_aud = [
                    self.ffmpeg_path, "-y", "-i", os.path.normpath(aud_in),
                    "-vn", "-c:a", "adpcm_adx", "-ac", "2", "-ar", "48000", temp_audio_raw
                ]
                subprocess.run(cmd_aud, check=True, capture_output=True, text=True, creationflags=creation_flags)
                normalize_adx_for_sofdec(temp_audio_raw, temp_audio, version=4)
                mux_audio = temp_audio

            # 3. MULTIPLEX (write to a clean temp path; auto-fallback to ADX v3 if SFD_Muxer rejects v4)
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

            os.replace(temp_sfd, out_file)

            self.update_status("Success! SFD File Created.", color="green")
            self.after(0, lambda: messagebox.showinfo("Success", f"File successfully built and saved to:\n{out_file}"))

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