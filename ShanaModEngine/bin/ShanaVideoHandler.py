import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import subprocess
import os
import threading
import sys

class ShanaVideoHandler(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana Video Studio")
        self.geometry("650x520")
        self.resizable(False, False)
        
        import ctypes
        myappid = 'shana.graphics'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        
        icon_path= os.path.join(os.path.dirname(os.path.abspath(__file__)), "mea.ico")
        if os.path.exists(icon_path):
            self.iconbitmap(icon_path)
        self.eval('tk::PlaceWindow . center')

        # Base Directory Paths
        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        self.vbin_dir = os.path.join(self.base_dir, "VBin")
        
        # Tool Paths
        self.vgmstream_path = os.path.join(self.vbin_dir, "vgmstream", "vgmstream-cli.exe")
        self.ffmpeg_path = os.path.join(self.vbin_dir, "ffmpeg", "bin", "ffmpeg.exe")
        self.sfdmuxer_path = os.path.join(self.vbin_dir, "SFD_Muxer.exe")

        self.setup_ui()
        self.check_dependencies()

    def check_dependencies(self):
        missing = []
        if not os.path.exists(self.vgmstream_path): missing.append("vgmstream-cli.exe")
        if not os.path.exists(self.ffmpeg_path): missing.append("ffmpeg.exe")
        if not os.path.exists(self.sfdmuxer_path): missing.append("SFD_Muxer.exe")

        if missing:
            msg = "The following tools are missing from the VBin folder:\n\n"
            msg += "\n".join(missing)
            msg += "\n\nPlease ensure your VBin folder is structured correctly."
            messagebox.showwarning("Missing Dependencies", msg)

    def setup_ui(self):
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        self.tab_extract = ttk.Frame(self.notebook)
        self.tab_pack = ttk.Frame(self.notebook)

        self.notebook.add(self.tab_extract, text="Extract ADX (vgmstream)")
        self.notebook.add(self.tab_pack, text="Encode & Pack SFD (FFmpeg + SFD_Muxer)")

        self.init_extract_tab()
        self.init_pack_tab()

    # ==========================================
    # TAB 1: ADX EXTRACTION
    # ==========================================
    def init_extract_tab(self):
        frame = tk.LabelFrame(self.tab_extract, text="Extract ADX to WAV", padx=10, pady=10)
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        tk.Label(frame, text="Input .adx File:").grid(row=0, column=0, sticky="e", pady=10)
        self.ent_ext_in = tk.Entry(frame, width=50)
        self.ent_ext_in.grid(row=0, column=1, padx=5)
        tk.Button(frame, text="Browse...", command=lambda: self.browse_file(self.ent_ext_in, [("ADX Audio", "*.adx")])).grid(row=0, column=2)

        tk.Label(frame, text="Output .wav File:").grid(row=1, column=0, sticky="e", pady=10)
        self.ent_ext_out = tk.Entry(frame, width=50)
        self.ent_ext_out.grid(row=1, column=1, padx=5)
        tk.Button(frame, text="Browse...", command=lambda: self.browse_save(self.ent_ext_out, [("WAV Audio", "*.wav")])).grid(row=1, column=2)

        self.btn_extract = tk.Button(frame, text="Extract Audio", command=self.run_extraction, bg="lightblue", font=("Arial", 11, "bold"))
        self.btn_extract.grid(row=2, column=1, pady=30)
        
        self.lbl_ext_status = tk.Label(frame, text="Ready.", fg="gray")
        self.lbl_ext_status.grid(row=3, column=1)

    def run_extraction(self):
        in_file = self.ent_ext_in.get()
        out_file = self.ent_ext_out.get()

        if not in_file or not out_file:
            messagebox.showerror("Error", "Please select both input and output files.")
            return
            
        if not os.path.exists(self.vgmstream_path):
            messagebox.showerror("Error", "vgmstream-cli.exe not found.")
            return

        cmd = [self.vgmstream_path, "-o", out_file, in_file]
        self.execute_subprocess(cmd, self.btn_extract, self.lbl_ext_status, "Extraction Complete!")

    # ==========================================
    # TAB 2: SFD ENCODING & MUXING
    # ==========================================
    def init_pack_tab(self):
        frame = tk.LabelFrame(self.tab_pack, text="Build PS2-Compliant SFD", padx=10, pady=10)
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        tk.Label(frame, text="Edited Video (MP4/AVI):").grid(row=0, column=0, sticky="e", pady=5)
        self.ent_pk_vid = tk.Entry(frame, width=50)
        self.ent_pk_vid.grid(row=0, column=1, padx=5)
        tk.Button(frame, text="Browse...", command=lambda: self.browse_file(self.ent_pk_vid, [("Video Files", "*.mp4 *.avi *.m2v")])).grid(row=0, column=2)

        tk.Label(frame, text="Edited Audio (WAV/ADX):").grid(row=1, column=0, sticky="e", pady=5)
        self.ent_pk_aud = tk.Entry(frame, width=50)
        self.ent_pk_aud.grid(row=1, column=1, padx=5)
        tk.Button(frame, text="Browse...", command=lambda: self.browse_file(self.ent_pk_aud, [("Audio Files", "*.wav *.adx")])).grid(row=1, column=2)

        # Bitrate configuration block
        tk.Label(frame, text="Video Bitrate (kbps):").grid(row=2, column=0, sticky="e", pady=5)
        self.ent_vid_bitrate = tk.Entry(frame, width=15)
        self.ent_vid_bitrate.insert(0, "3000")
        self.ent_vid_bitrate.grid(row=2, column=1, sticky="w", padx=5)

        tk.Label(frame, text="Audio Bitrate (kbps):").grid(row=3, column=0, sticky="e", pady=5)
        self.ent_aud_bitrate = tk.Entry(frame, width=15)
        self.ent_aud_bitrate.insert(0, "256")
        self.ent_aud_bitrate.grid(row=3, column=1, sticky="w", padx=5)

        tk.Label(frame, text="Output .SFD File:").grid(row=4, column=0, sticky="e", pady=5)
        self.ent_pk_out = tk.Entry(frame, width=50)
        self.ent_pk_out.grid(row=4, column=1, padx=5)
        tk.Button(frame, text="Browse...", command=lambda: self.browse_save(self.ent_pk_out, [("SFD Video", "*.sfd *.SFD")])).grid(row=4, column=2)

        tk.Label(frame, text="This process automatically transcodes the video to 640x448 (15 GOP)\nand encodes WAV to ADX before interleaving.", justify="left", fg="gray").grid(row=5, column=1, pady=15, sticky="w")

        self.btn_pack = tk.Button(frame, text="Encode & Mux to SFD", command=self.start_mux_thread, bg="lightgreen", font=("Arial", 11, "bold"))
        self.btn_pack.grid(row=6, column=1, pady=10)
        
        self.lbl_pk_status = tk.Label(frame, text="Ready.", fg="gray")
        self.lbl_pk_status.grid(row=7, column=1)

    def start_mux_thread(self):
        vid_in = self.ent_pk_vid.get()
        aud_in = self.ent_pk_aud.get()
        out_file = self.ent_pk_out.get()
        vid_bit = self.ent_vid_bitrate.get().strip()
        aud_bit = self.ent_aud_bitrate.get().strip()

        if not vid_in or not aud_in or not out_file or not vid_bit or not aud_bit:
            messagebox.showerror("Error", "Please fill in all file paths and bitrates.")
            return

        if not os.path.exists(self.ffmpeg_path) or not os.path.exists(self.sfdmuxer_path):
            messagebox.showerror("Error", "FFmpeg or SFD_Muxer not found.")
            return

        self.btn_pack.config(state=tk.DISABLED)
        self.lbl_pk_status.config(text="Processing... Please wait (this may take a minute).", fg="blue")
        threading.Thread(target=self.run_multiplex_pipeline, args=(vid_in, aud_in, out_file, vid_bit, aud_bit), daemon=True).start()

    def run_multiplex_pipeline(self, vid_in, aud_in, out_file, vid_bit, aud_bit):
        temp_video = os.path.join(self.base_dir, "temp_video_clean.m2v")
        temp_audio = os.path.join(self.base_dir, "temp_audio_clean.adx")
        
        try:
            # 1. ENCODE VIDEO
            self.update_status(f"Step 1/3: Encoding Video ({vid_bit} kbps)...")
            cmd_vid = [
                self.ffmpeg_path, "-y", "-i", vid_in, 
                "-c:v", "mpeg2video", "-pix_fmt", "yuv420p", 
                "-s", "640x448", "-aspect", "4:3", 
                "-b:v", f"{vid_bit}k", "-maxrate", f"{vid_bit}k", "-minrate", f"{vid_bit}k", 
                "-bufsize", "1835k", "-g", "15", "-bf", "2", "-an", temp_video
            ]
            # capture_output=True grabs FFmpeg's crash logs if it fails
            subprocess.run(cmd_vid, check=True, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)

            # 2. ENCODE AUDIO
            self.update_status(f"Step 2/3: Encoding Audio ({aud_bit} kbps)...")
            if aud_in.lower().endswith(".adx"):
                temp_audio = aud_in # Use directly if already ADX
            else:
                cmd_aud = [
                    self.ffmpeg_path, "-y", "-i", aud_in, 
                    "-c:a", "adpcm_adx", "-b:a", f"{aud_bit}k", "-ar", "48000", temp_audio
                ]
                subprocess.run(cmd_aud, check=True, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)

            # 3. MULTIPLEX
            self.update_status("Step 3/3: Interleaving with SFD_Muxer...")
            cmd_mux = [
                self.sfdmuxer_path, "-v", temp_video, "-a", temp_audio, "-o", out_file
            ]
            subprocess.run(cmd_mux, check=True, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)

            # Cleanup
            if os.path.exists(temp_video): os.remove(temp_video)
            if aud_in.lower().endswith(".wav") and os.path.exists(temp_audio): os.remove(temp_audio)

            self.update_status("Success! SFD File Created.", color="green")
            messagebox.showinfo("Success", f"File successfully built and saved to:\n{out_file}")

        except subprocess.CalledProcessError as e:
            self.update_status("Error occurred during processing.", color="red")
            # Pull the raw terminal output from FFmpeg/Muxer so the user knows exactly what broke
            error_details = e.stderr if e.stderr else str(e)
            messagebox.showerror("Pipeline Error", f"A background process failed to execute.\n\nTerminal Output:\n{error_details[-1000:]}")
        finally:
            self.btn_pack.config(state=tk.NORMAL)

    # ==========================================
    # UTILITIES
    # ==========================================
    def execute_subprocess(self, cmd_list, button_widget, status_label, success_msg):
        button_widget.config(state=tk.DISABLED)
        status_label.config(text="Processing...", fg="blue")
        
        def run_thread():
            try:
                subprocess.run(cmd_list, check=True, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
                self.update_status(success_msg, label=status_label, color="green")
                messagebox.showinfo("Success", success_msg)
            except subprocess.CalledProcessError as e:
                self.update_status("Failed.", label=status_label, color="red")
                error_details = e.stderr if e.stderr else str(e)
                messagebox.showerror("Execution Error", f"Process failed:\n{error_details[-1000:]}")
            finally:
                button_widget.config(state=tk.NORMAL)
                
        threading.Thread(target=run_thread, daemon=True).start()

    def update_status(self, msg, label=None, color="blue"):
        target_label = label if label else self.lbl_pk_status
        target_label.config(text=msg, fg=color)

    def browse_file(self, entry_widget, filetypes):
        p = filedialog.askopenfilename(filetypes=filetypes)
        if p:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, p)
            if entry_widget == self.ent_ext_in and not self.ent_ext_out.get():
                self.ent_ext_out.insert(0, os.path.splitext(p)[0] + ".wav")
            elif entry_widget == self.ent_pk_vid and not self.ent_pk_out.get():
                self.ent_pk_out.insert(0, os.path.splitext(p)[0] + "_Final.sfd")

    def browse_save(self, entry_widget, filetypes):
        p = filedialog.asksaveasfilename(defaultextension=filetypes[0][1].replace("*", ""), filetypes=filetypes)
        if p:
            entry_widget.delete(0, tk.END)
            entry_widget.insert(0, p)

if __name__ == "__main__":
    app = ShanaVideoHandler()
    app.mainloop()