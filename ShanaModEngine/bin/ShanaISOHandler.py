import tkinter as tk
from tkinter import messagebox, ttk
import subprocess
import os
import threading
import struct
import math

SLPS_SPRITE_EXT_MAGIC = b"SHSP"
SLPS_MAX_POSES = 512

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
        # Always default to 96 first. 
        # If the file exists and is patched, it will overwrite this default.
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
                pass # Leaves the default 96 alone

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

        self.btn_extract.config(state=tk.DISABLED)
        self.btn_patch_mem.config(state=tk.DISABLED)
        self.btn_rebuild.config(state=tk.DISABLED)
        self.lbl_status.config(text="Patching SLPS sector tables (SC, PT, BK, BU, SP)...", fg="blue")

        def thread_task():
            try:
                for filename, afs_path, slps_offset, expected_count, ptr_xref in afs_targets:
                    self.lbl_status.config(text=f"Patching SLPS sector table for {filename}...")
                    self.patch_slps_file_table(afs_path, slps_path, slps_offset, expected_count, filename, ptr_xref)
                
                self.lbl_status.config(text="Compiling New ISO... (Please wait)")
                self.run_rebuilder_subprocess('r', name_no_ext, iso_dir)

                self.lbl_status.config(text="ISO Rebuild Complete!", fg="green")
                messagebox.showinfo(
                    "Success",
                    f"SLPS sector tables (SC, PT, BK, BU) patched and ISO rebuilt successfully.\n\nYour new ISO is located at: {iso_dir}"
                )

            except Exception as e:
                self.lbl_status.config(text="An error occurred.", fg="red")
                messagebox.showerror("Rebuild Error", str(e))
            finally:
                self.btn_extract.config(state=tk.NORMAL)
                self.btn_patch_mem.config(state=tk.NORMAL)
                self.btn_rebuild.config(state=tk.NORMAL)

        threading.Thread(target=thread_task, daemon=True).start()

    def patch_slps_file_table(self, afs_path, slps_path, stock_vaddr, expected_count, label="AFS", ptr_xref=None):
        with open(slps_path, 'rb') as f:
            slps_data = f.read()
        segs = parse_elf_load_segs(slps_data)
        is_expanded = (ptr_xref is not None) and has_sprite_ext_segment(slps_data, segs)
        table_va = read_mips_lui_addiu(slps_data, segs, *ptr_xref) if ptr_xref else stock_vaddr
        injection_offset = elf_vaddr_to_file(table_va, segs)
        if injection_offset is None:
            raise Exception(f"Could not resolve {label} table RAM 0x{table_va:08X} in SLPS_255.99.")

        with open(afs_path, 'rb') as f:
            magic = f.read(4)
            if magic != b'AFS\x00':
                raise Exception(f"Invalid {label} header. File may be corrupted.")

            file_count, = struct.unpack('<I', f.read(4))
            if is_expanded:
                if file_count > SLPS_MAX_POSES:
                    raise Exception(f"{label} has {file_count} files, exceeding expanded SLPS cap ({SLPS_MAX_POSES}).")
            elif file_count != expected_count:
                raise Exception(
                    f"{label} reports {file_count} files, but stock SLPS table at 0x{table_va:08X} expects {expected_count}.\n"
                    f"Use 'Append New ID to SLPS' in Shana Texture Studio first to expand the {label} table."
                )

            entries = [struct.unpack('<II', f.read(8)) for _ in range(file_count)]

        first_offset = next((off for off, _ in entries if off > 0), 0)
        new_array = bytearray()

        for idx, (file_offset, file_size) in enumerate(entries):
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

        with open(slps_path, 'r+b') as f:
            f.seek(injection_offset)
            f.write(new_array)

if __name__ == "__main__":
    app = ShanaIsoHandler()
    app.mainloop()