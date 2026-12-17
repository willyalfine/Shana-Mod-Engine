import tkinter as tk
from tkinter import messagebox, ttk
import json
import os
import subprocess
import sys
import threading
import urllib.request
import zipfile


HTTP_HEADERS = {
    "User-Agent": "ShanaModdingHub/1.0 (+https://github.com)",
    "Accept": "*/*",
}
HTTP_TIMEOUT = 20


class ShanaModdingHub(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shakugan no Shana - PS2 Modding Hub")
        self.geometry("400x535")
        self.resizable(False, False)

        try:
            import ctypes
            myappid = "shana.modding.hub"
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        except Exception:
            pass

        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        icon_path = os.path.join(self.base_dir, "shana.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass

        self.eval("tk::PlaceWindow . center")

        # Base Path Setup - Targets the 'bin\VBin' folder
        self.vbin_dir = os.path.join(self.base_dir, "bin", "VBin")

        # Header
        tk.Label(self, text="Shana Modding Suite", font=("Georgia", 14, "bold")).pack(pady=(18, 5))
        tk.Label(self, text="Select a tool to launch:", fg="gray50", font=("Georgia", 10)).pack(pady=(0, 10))

        # Tool Launchers
        tk.Button(
            self, text="📝 Launch Script Creator",
            command=lambda: self.run_script("ShanaScriptCreator.py"),
            width=35, height=2, bg="lightblue", font=("Georgia", 10),
        ).pack(pady=5)

        tk.Button(
            self, text="🎨 Launch Texture Studio",
            command=lambda: self.run_script("ShanaTextureHandler.py"),
            width=35, height=2, bg="lightgreen", font=("Georgia", 10),
        ).pack(pady=5)

        tk.Button(
            self, text="🎬 Launch Video Studio",
            command=lambda: self.run_script("ShanaVideoHandler.py"),
            width=35, height=2, bg="lightpink", font=("Georgia", 10),
        ).pack(pady=5)

        tk.Button(
            self, text="🔊 Launch Sound Manager",
            command=lambda: self.run_script("ShanaSoundManager.py"),
            width=35, height=2, bg="paleturquoise", font=("Georgia", 10),
        ).pack(pady=5)

        tk.Button(
            self, text="🔤 Launch Text Patcher",
            command=lambda: self.run_script("ShanaTextPatcher.py"),
            width=35, height=2, bg="moccasin", font=("Georgia", 10),
        ).pack(pady=5)

        tk.Button(
            self, text="⚔️ Launch Battle Manager",
            command=lambda: self.run_script("ShanaBattleManager.py"),
            width=35, height=2, bg="lightsalmon", font=("Georgia", 10),
        ).pack(pady=5)

        tk.Button(
            self, text="💿 Launch ISO Studio",
            command=lambda: self.run_script("ShanaIsoHandler.py"),
            width=35, height=2, bg="thistle", font=("Georgia", 10),
        ).pack(pady=5)

        # Trigger the automated dependency check shortly after the main window loads
        self.after(500, self.check_startup_dependencies)

    def check_startup_dependencies(self):
        missing_pillow = False
        try:
            import PIL  # noqa: F401
        except ImportError:
            missing_pillow = True

        vgm_path = os.path.join(self.vbin_dir, "vgmstream", "vgmstream-cli.exe")
        ff_path = os.path.join(self.vbin_dir, "ffmpeg", "bin", "ffmpeg.exe")
        sfd_path = os.path.join(self.vbin_dir, "SFD_Muxer.exe")

        missing_tools = not (os.path.exists(vgm_path) and os.path.exists(ff_path) and os.path.exists(sfd_path))

        if missing_pillow or missing_tools:
            msg = "The following required dependencies are missing:\n\n"
            if missing_pillow:
                msg += "• Pillow (Required for Graphics Studio)\n"
            if missing_tools:
                msg += "• Audio/Video Tools (FFmpeg, vgmstream, SFD_Muxer)\n"
            msg += "\nWould you like the Hub to automatically download and install them now?"

            if messagebox.askyesno("Missing Dependencies Detected", msg):
                self.open_downloader(missing_pillow, missing_tools)

    def run_script(self, script_name):
        bin_path = os.path.join(self.base_dir, "bin", script_name)
        root_path = os.path.join(self.base_dir, script_name)

        target_path = None
        if os.path.exists(bin_path):
            target_path = bin_path
        elif os.path.exists(root_path):
            target_path = root_path

        if target_path:
            try:
                subprocess.Popen([sys.executable, target_path])
            except Exception as e:
                messagebox.showerror("Execution Error", f"Failed to run {script_name}:\n\n{str(e)}")
        else:
            messagebox.showerror(
                "File Not Found",
                f"Could not find '{script_name}'.\n\nPlease ensure it is located in a 'bin' sub-folder or the root folder.",
            )

    # ------------------------------------------------------------------
    # AUTOMATED DEPENDENCY DOWNLOADER (THREAD-SAFE + STREAMING)
    # ------------------------------------------------------------------
    def _resolve_ffmpeg_urls(self):
        """
        Builds an ordered list of FFmpeg Windows zip URLs:
        1. Latest essentials zip from GyanD/codexffmpeg GitHub Releases (fast CDN)
        2. Direct gyan.dev essentials zip redirect
        3. BtbN/FFmpeg-Builds latest win64 GPL zip
        """
        urls = []
        try:
            req = urllib.request.Request(
                "https://api.github.com/repos/GyanD/codexffmpeg/releases?per_page=15",
                headers=HTTP_HEADERS,
            )
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                releases = json.loads(resp.read().decode("utf-8"))
            for rel in releases:
                for asset in rel.get("assets", []):
                    name = asset.get("name", "")
                    if name.endswith("-essentials_build.zip"):
                        urls.append(("GitHub (GyanD/codexffmpeg)", asset["browser_download_url"]))
                        break
                if urls:
                    break
        except Exception:
            pass

        urls.append(("gyan.dev", "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"))
        urls.append(("GitHub (BtbN/FFmpeg-Builds)", "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"))
        return urls

    def open_downloader(self, install_pillow, install_tools):
        dl_win = tk.Toplevel(self)
        dl_win.title("Dependency Installer")
        dl_win.geometry("540x385")
        dl_win.transient(self)
        dl_win.grab_set()

        tk.Label(dl_win, text="Automated Installation in Progress...", font=("Georgia", 10, "bold")).pack(pady=(8, 4))

        log_text = tk.Text(dl_win, width=62, height=14, bg="black", fg="lime", font=("Consolas", 9))
        log_text.pack(padx=10, pady=4)
        log_text.insert(tk.END, "Initializing installation sequence...\n")
        log_text.config(state=tk.DISABLED)

        lbl_dl = tk.Label(dl_win, text="Idle", fg="gray30", font=("Segoe UI", 9))
        lbl_dl.pack(pady=(4, 2))

        progress = ttk.Progressbar(dl_win, mode="determinate", length=480)
        progress.pack(pady=(0, 8))

        btn_close = tk.Button(dl_win, text="Close", command=dl_win.destroy, font=("Georgia", 9), state=tk.DISABLED, width=14)
        btn_close.pack(pady=(0, 8))

        cancel_flag = threading.Event()

        def on_win_close():
            cancel_flag.set()
            dl_win.destroy()

        dl_win.protocol("WM_DELETE_WINDOW", on_win_close)

        def ui_call(fn):
            try:
                if dl_win.winfo_exists():
                    dl_win.after(0, fn)
            except tk.TclError:
                pass

        def log(msg):
            def _append():
                if not dl_win.winfo_exists():
                    return
                log_text.config(state=tk.NORMAL)
                log_text.insert(tk.END, f"{msg}\n")
                log_text.see(tk.END)
                log_text.config(state=tk.DISABLED)
            ui_call(_append)

        def set_progress(pct, text):
            def _upd():
                if not dl_win.winfo_exists():
                    return
                progress.configure(value=pct)
                lbl_dl.config(text=text)
            ui_call(_upd)

        def download_to_file(url, dest_path, label):
            req = urllib.request.Request(url, headers=HTTP_HEADERS)
            tmp_path = dest_path + ".part"
            try:
                with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                    total = int(resp.headers.get("Content-Length") or 0)
                    downloaded = 0
                    last_reported = -1
                    with open(tmp_path, "wb") as f_out:
                        while True:
                            if cancel_flag.is_set():
                                raise InterruptedError("Installation cancelled.")
                            chunk = resp.read(256 * 1024)
                            if not chunk:
                                break
                            f_out.write(chunk)
                            downloaded += len(chunk)
                            if total > 0:
                                pct = min(100.0, (downloaded / total) * 100.0)
                                pct_int = int(pct)
                                if pct_int != last_reported:
                                    last_reported = pct_int
                                    set_progress(
                                        pct,
                                        f"{label}: {downloaded / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB ({pct_int}%)",
                                    )
                            else:
                                set_progress(0, f"{label}: {downloaded / (1024 * 1024):.1f} MB downloaded...")
                os.replace(tmp_path, dest_path)
                set_progress(100, f"{label}: Download complete.")
            except Exception:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                raise

        def download_thread():
            try:
                # --- PILLOW (PIP INSTALL) ---
                if install_pillow and not cancel_flag.is_set():
                    log("\n--- PYTHON DEPENDENCIES ---")
                    log("Installing Pillow (PIL) via pip...")
                    set_progress(0, "Installing Pillow via pip...")
                    try:
                        creation_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        subprocess.run(
                            [sys.executable, "-m", "pip", "install", "Pillow"],
                            check=True, capture_output=True, text=True, creationflags=creation_flag,
                        )
                        log("Pillow successfully installed.")
                    except subprocess.CalledProcessError as e:
                        log(f"Pillow installation failed. Error:\n{e.stderr}")

                # --- AUDIO & VIDEO BINARIES ---
                if install_tools and not cancel_flag.is_set():
                    log("\n--- AUDIO & VIDEO TOOL DEPENDENCIES ---")
                    os.makedirs(self.vbin_dir, exist_ok=True)

                    # 1. VGMSTREAM
                    vgm_dir = os.path.join(self.vbin_dir, "vgmstream")
                    if not os.path.exists(os.path.join(vgm_dir, "vgmstream-cli.exe")):
                        vgm_zip = os.path.join(self.vbin_dir, "_vgmstream_dl.zip")
                        vgm_urls = [
                            ("vgmstream-win64.zip", "https://github.com/vgmstream/vgmstream/releases/latest/download/vgmstream-win64.zip"),
                            ("vgmstream-win.zip", "https://github.com/vgmstream/vgmstream/releases/latest/download/vgmstream-win.zip"),
                        ]
                        installed = False
                        for name, url in vgm_urls:
                            if cancel_flag.is_set():
                                break
                            try:
                                log(f"Downloading {name} from GitHub...")
                                download_to_file(url, vgm_zip, "vgmstream")
                                log("Extracting vgmstream...")
                                os.makedirs(vgm_dir, exist_ok=True)
                                with zipfile.ZipFile(vgm_zip, "r") as z:
                                    z.extractall(vgm_dir)
                                log("vgmstream successfully installed.")
                                installed = True
                                break
                            except Exception as e:
                                log(f"  {name} failed: {e}")
                            finally:
                                if os.path.exists(vgm_zip):
                                    try:
                                        os.remove(vgm_zip)
                                    except OSError:
                                        pass
                        if not installed and not cancel_flag.is_set():
                            log("ERROR: Could not install vgmstream from any source.")
                    else:
                        log("vgmstream-cli.exe already exists. Skipping.")

                    # 2. FFMPEG
                    ff_dir = os.path.join(self.vbin_dir, "ffmpeg")
                    ff_bin_dir = os.path.join(ff_dir, "bin")
                    if not os.path.exists(os.path.join(ff_bin_dir, "ffmpeg.exe")) and not cancel_flag.is_set():
                        ff_zip = os.path.join(self.vbin_dir, "_ffmpeg_dl.zip")
                        log("\nLooking up latest FFmpeg Windows build...")
                        ff_mirrors = self._resolve_ffmpeg_urls()
                        installed = False
                        for source_name, ff_url in ff_mirrors:
                            if cancel_flag.is_set():
                                break
                            try:
                                log(f"Downloading FFmpeg from {source_name}...")
                                download_to_file(ff_url, ff_zip, "FFmpeg")
                                log("Extracting FFmpeg executables (this may take a moment)...")
                                set_progress(100, "Extracting FFmpeg...")
                                os.makedirs(ff_bin_dir, exist_ok=True)
                                extracted = 0
                                with zipfile.ZipFile(ff_zip, "r") as z:
                                    for file_info in z.infolist():
                                        if not file_info.is_dir() and file_info.filename.lower().endswith(".exe"):
                                            file_name = os.path.basename(file_info.filename)
                                            target_path = os.path.join(ff_bin_dir, file_name)
                                            with z.open(file_info) as src, open(target_path, "wb") as dst:
                                                while True:
                                                    buf = src.read(1024 * 1024)
                                                    if not buf:
                                                        break
                                                    dst.write(buf)
                                            extracted += 1
                                if extracted == 0 or not os.path.exists(os.path.join(ff_bin_dir, "ffmpeg.exe")):
                                    raise RuntimeError("Archive did not contain ffmpeg.exe.")
                                log("FFmpeg successfully installed.")
                                installed = True
                                break
                            except Exception as e:
                                log(f"  {source_name} failed: {e}")
                            finally:
                                if os.path.exists(ff_zip):
                                    try:
                                        os.remove(ff_zip)
                                    except OSError:
                                        pass
                        if not installed and not cancel_flag.is_set():
                            log("ERROR: FFmpeg download failed from all mirrors.")
                    elif not cancel_flag.is_set():
                        log("ffmpeg.exe already exists. Skipping.")

                    # 3. SFD MUXER
                    sfd_muxer_path = os.path.join(self.vbin_dir, "SFD_Muxer.exe")
                    if not os.path.exists(sfd_muxer_path) and not cancel_flag.is_set():
                        try:
                            log("\nDownloading SFD_Muxer v0.5.1 from GitHub...")
                            sfd_url = "https://github.com/nebulas-star/SFD_Muxer/releases/download/0.5.1/SFD_Muxer.exe"
                            download_to_file(sfd_url, sfd_muxer_path, "SFD_Muxer")
                            log("SFD_Muxer successfully installed.")
                        except Exception as e:
                            log(f"SFD_Muxer download failed: {e}")
                    elif not cancel_flag.is_set():
                        log("SFD_Muxer.exe already exists. Skipping.")

                if not cancel_flag.is_set():
                    log("\nAll requested installations completed.")
                    set_progress(100, "Done.")
            finally:
                ui_call(lambda: btn_close.config(state=tk.NORMAL) if dl_win.winfo_exists() else None)

        threading.Thread(target=download_thread, daemon=True).start()


if __name__ == "__main__":
    app = ShanaModdingHub()
    app.mainloop()