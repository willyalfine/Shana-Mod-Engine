import tkinter as tk
from tkinter import messagebox, ttk
import subprocess
import sys
import os
import threading
import urllib.request
import json
import zipfile
import io

class ShanaModdingHub(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shakugan no Shana - PS2 Modding Hub")
        self.geometry("400x470")
        self.resizable(False, False)
        
        import ctypes
        myappid = 'shana.modding.hub' # A unique string ID for this specific app
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        
        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shana.ico")
        if os.path.exists(icon_path):
            self.iconbitmap(icon_path)
            
        self.eval('tk::PlaceWindow . center')
        
        # Base Path Setup - Targets the 'bin\VBin' folder
        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        self.vbin_dir = os.path.join(self.base_dir, "bin", "VBin")
        
        # Header
        tk.Label(self, text="Shana Modding Suite", font=("Georgia", 14, "bold")).pack(pady=(20, 5))
        tk.Label(self, text="Select a tool to launch:", fg="gray50", font=("Georgia", 10)).pack(pady=(0, 10))
        
        # Tool Launchers
        tk.Button(self, text="📝 Launch Script Creator", 
            command=lambda: self.run_script("ShanaScriptCreator.py"), 
            width=35, height=2, bg="lightblue", font=("Georgia", 10)).pack(pady=5)
                  
        tk.Button(self, text="🎨 Launch Texture Studio", 
            command=lambda: self.run_script("ShanaTextureHandler.py"), 
            width=35, height=2, bg="lightgreen", font=("Georgia", 10)).pack(pady=5)
                  
        tk.Button(self, text="🎬 Launch Video Studio", 
            command=lambda: self.run_script("ShanaVideoHandler.py"), 
            width=35, height=2, bg="lightpink", font=("Georgia", 10)).pack(pady=5)
                  
        tk.Button(self, text="🔤 Launch Text Patcher", 
            command=lambda: self.run_script("ShanaTextPatcher.py"), 
            width=35, height=2, bg="moccasin", font=("Georgia", 10)).pack(pady=5)
        tk.Button(self, text="⚔️ Launch Battle Manager",
            command=lambda: self.run_script("ShanaBattleManager.py"),
            width=35, height=2, bg="lightsalmon", font=("Georgia", 10)).pack(pady=5)
        tk.Button(self, text="💿 Launch ISO Studio", 
            command=lambda: self.run_script("ShanaIsoHandler.py"), 
            width=35, height=2, bg="thistle", font=("Georgia", 10)).pack(pady=5)

        # Trigger the automated dependency check shortly after the main window loads
        self.after(500, self.check_startup_dependencies)

    def check_startup_dependencies(self):
        missing_pillow = False
        try:
            import PIL
        except ImportError:
            missing_pillow = True

        vgm_path = os.path.join(self.vbin_dir, "vgmstream", "vgmstream-cli.exe")
        ff_path = os.path.join(self.vbin_dir, "ffmpeg", "bin", "ffmpeg.exe")
        sfd_path = os.path.join(self.vbin_dir, "SFD_Muxer.exe")
        
        missing_tools = not (os.path.exists(vgm_path) and os.path.exists(ff_path) and os.path.exists(sfd_path))

        if missing_pillow or missing_tools:
            msg = "The following required dependencies are missing:\n\n"
            if missing_pillow: msg += "• Pillow (Required for Graphics Studio)\n"
            if missing_tools: msg += "• Video Tools (FFmpeg, vgmstream, SFD_Muxer)\n"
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
            messagebox.showerror("File Not Found", f"Could not find '{script_name}'.\n\nPlease ensure it is located in a 'bin' sub-folder or the root folder.")

    def open_downloader(self, install_pillow, install_tools):
        dl_win = tk.Toplevel(self)
        dl_win.title("Dependency Installer")
        dl_win.geometry("500x320")
        dl_win.transient(self)
        dl_win.grab_set()
        
        tk.Label(dl_win, text="Automated Installation in Progress...", font=("Georgia", 10, "bold")).pack(pady=5)
        
        log_text = tk.Text(dl_win, width=55, height=14, bg="black", fg="lime", font=("Consolas", 9))
        log_text.pack(pady=5)
        log_text.insert(tk.END, "Initializing installation sequence...\n")
        log_text.config(state=tk.DISABLED)
        
        def log(msg):
            log_text.config(state=tk.NORMAL)
            log_text.insert(tk.END, f"{msg}\n")
            log_text.see(tk.END)
            log_text.config(state=tk.DISABLED)

        def download_thread():
            # --- PILLOW (PIP INSTALL) ---
            if install_pillow:
                log("\n--- PYTHON DEPENDENCIES ---")
                log("Installing Pillow (PIL) via pip...")
                try:
                    # Uses the exact Python executable running the hub to ensure it installs to the right environment
                    creation_flag = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                    subprocess.run([sys.executable, "-m", "pip", "install", "Pillow"], 
                                   check=True, capture_output=True, text=True, creationflags=creation_flag)
                    log("Pillow successfully installed.")
                except subprocess.CalledProcessError as e:
                    log(f"Pillow installation failed. Error:\n{e.stderr}")

            # --- VIDEO BINARIES ---
            if install_tools:
                log("\n--- VIDEO TOOL DEPENDENCIES ---")
                os.makedirs(self.vbin_dir, exist_ok=True)
                headers = {'User-Agent': 'Mozilla/5.0'}

                # VGMSTREAM
                vgm_dir = os.path.join(self.vbin_dir, "vgmstream")
                if not os.path.exists(os.path.join(vgm_dir, "vgmstream-cli.exe")):
                    try:
                        log("Pinging vgmstream GitHub for latest release...")
                        req = urllib.request.Request("https://api.github.com/repos/vgmstream/vgmstream/releases/latest", headers=headers)
                        with urllib.request.urlopen(req) as response:
                            api_data = json.loads(response.read())
                        
                        dl_url = None
                        for asset in api_data.get('assets', []):
                            if asset['name'].endswith('win.zip'):
                                dl_url = asset['browser_download_url']
                                break
                        
                        if dl_url:
                            log(f"Downloading vgmstream zip...")
                            zip_req = urllib.request.Request(dl_url, headers=headers)
                            with urllib.request.urlopen(zip_req) as zip_resp:
                                with zipfile.ZipFile(io.BytesIO(zip_resp.read())) as z:
                                    os.makedirs(vgm_dir, exist_ok=True)
                                    z.extractall(vgm_dir)
                            log("vgmstream successfully installed.")
                        else:
                            log("ERROR: Could not find Windows zip in vgmstream release.")
                    except Exception as e:
                        log(f"vgmstream download failed: {str(e)}")
                else:
                    log("vgmstream-cli.exe already exists. Skipping.")

                # FFMPEG
                ff_dir = os.path.join(self.vbin_dir, "ffmpeg")
                ff_bin_dir = os.path.join(ff_dir, "bin")
                if not os.path.exists(os.path.join(ff_bin_dir, "ffmpeg.exe")):
                    try:
                        log("\nConnecting to gyan.dev for latest FFmpeg Essentials...")
                        ff_url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
                        ff_req = urllib.request.Request(ff_url, headers=headers)
                        with urllib.request.urlopen(ff_req) as zip_resp:
                            log("Extracting FFmpeg payload (This may take a moment)...")
                            with zipfile.ZipFile(io.BytesIO(zip_resp.read())) as z:
                                for file_info in z.infolist():
                                    if not file_info.is_dir() and file_info.filename.endswith('.exe'):
                                        file_name = os.path.basename(file_info.filename)
                                        os.makedirs(ff_bin_dir, exist_ok=True)
                                        target_path = os.path.join(ff_bin_dir, file_name)
                                        with open(target_path, "wb") as f_out:
                                            f_out.write(z.read(file_info.filename))
                            log("FFmpeg successfully installed.")
                    except Exception as e:
                        log(f"FFmpeg download failed: {str(e)}")
                else:
                    log("ffmpeg.exe already exists. Skipping.")

                # SFD MUXER
                sfd_muxer_path = os.path.join(self.vbin_dir, "SFD_Muxer.exe")
                if not os.path.exists(sfd_muxer_path):
                    try:
                        log("\nConnecting to GitHub for SFD_Muxer v0.5.1...")
                        sfd_url = "https://github.com/nebulas-star/SFD_Muxer/releases/download/0.5.1/SFD_Muxer.exe"
                        sfd_req = urllib.request.Request(sfd_url, headers=headers)
                        with urllib.request.urlopen(sfd_req) as sfd_resp:
                            log("Downloading SFD_Muxer.exe directly...")
                            with open(sfd_muxer_path, "wb") as f_out:
                                f_out.write(sfd_resp.read())
                        log("SFD_Muxer successfully installed.")
                    except Exception as e:
                        log(f"SFD_Muxer download failed: {str(e)}")
                else:
                    log("SFD_Muxer.exe already exists. Skipping.")

            log("\nAll requested installations completed.")
            btn_close = tk.Button(dl_win, text="Close", command=dl_win.destroy, font=("Georgia", 9))
            btn_close.pack(pady=5)

        threading.Thread(target=download_thread, daemon=True).start()

if __name__ == "__main__":
    app = ShanaModdingHub()
    app.mainloop()