import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import struct
import os


def parse_elf_load_segs(data: bytes):
    if len(data) < 0x34 or data[:4] != b"\x7fELF":
        raise ValueError("Not a valid PS2 ELF file.")
    e_phoff = struct.unpack_from("<I", data, 0x1C)[0]
    e_phentsize, e_phnum = struct.unpack_from("<HH", data, 0x2A)
    segs = []
    for i in range(e_phnum):
        p_type, p_off, p_vaddr, _, p_filesz, _, _, _ = struct.unpack_from(
            "<8I", data, e_phoff + i * e_phentsize
        )
        if p_type == 1:
            segs.append((p_vaddr, p_off, p_filesz))
    return segs


def va_to_foff(vaddr: int, segs):
    for p_vaddr, p_off, p_filesz in segs:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_off + (vaddr - p_vaddr)
    return None


# Stock instructions for row * 22 in single-tile VRAM uploader (0x001B9940..58)
STOCK_ROW_MUL22 = [
    (0x001B9940, 0x00041880),  # sll  $v1, $a0, 2
    (0x001B9948, 0x00641821),  # addu $v1, $v1, $a0
    (0x001B9950, 0x00031840),  # sll  $v1, $v1, 1
    (0x001B9954, 0x00641821),  # addu $v1, $v1, $a0
    (0x001B9958, 0x00031840),  # sll  $v1, $v1, 1
]

# Stock instructions for nameplate dynamic centering (0x001A6438..50)
STOCK_NAMEPLATE_CENTER = [
    (0x001A6438, 0x00E51023),  # subu   $v0, $a3, $a1
    (0x001A643C, 0x0002183C),  # dsll32 $v1, $v0, 0
    (0x001A6440, 0x0003183F),  # dsra32 $v1, $v1, 0
    (0x001A6444, 0x00031078),  # dsll   $v0, $v1, 1
    (0x001A6448, 0x0043102D),  # daddu  $v0, $v0, $v1
    (0x001A644C, 0x000211F8),  # dsll   $v0, $v0, 7
    (0x001A6450, 0x0002107A),  # dsrl   $v0, $v0, 1
]

# Stock instructions for nameplate setup block (replaced when Nameplate Scale override is active)
STOCK_NAMEPLATE_SETUP = [
    (0x001C0C94, 0x3C040032),  # lui   $a0, 0x0032
    (0x001C0C98, 0x248450A8),  # addiu $a0, $a0, 0x50A8
    (0x001C0CB4, 0x3C040032),  # lui   $a0, 0x0032
    (0x001C0CB8, 0x24844EC0),  # addiu $a0, $a0, 0x4EC0
    (0x001C0CBC, 0x00892021),  # addu  $a0, $a0, $t1
    (0x001C0CC0, 0x249001EA),  # addiu $s0, $a0, 0x01EA
    (0x001C0CC4, 0x3C030032),  # lui   $v1, 0x0032
    (0x001C0CCC, 0x846557DE),  # lh    $a1, 0x57DE($v1)
]

# Stock instructions for choice centering block (0x001C5E14..0x001C5E58 + 0x001C5EF8)
STOCK_CHOICE_CENTER = [
    (0x001C5E14, 0x3075FFFF),  # andi   $s5, $v1, 0xFFFF
    (0x001C5E18, 0x240201E0),  # addiu  $v0, $zero, 480
    (0x001C5E1C, 0x00551823),  # subu   $v1, $v0, $s5
    (0x001C5E20, 0x04610003),  # bgez   $v1, 0x001C5E30
    (0x001C5E24, 0x00031043),  # sra    $v0, $v1, 1
    (0x001C5E28, 0x24620001),  # addiu  $v0, $v1, 1
    (0x001C5E2C, 0x00021043),  # sra    $v0, $v0, 1
    (0x001C5E30, 0x24430014),  # addiu  $v1, $v0, 20
    (0x001C5E34, 0x0011103C),  # dsll32 $v0, $s1, 0
    (0x001C5E38, 0x0003203C),  # dsll32 $a0, $v1, 0
    (0x001C5E3C, 0x0002103F),  # dsra32 $v0, $v0, 0
    (0x001C5E40, 0x0004203F),  # dsra32 $a0, $a0, 0
    (0x001C5E44, 0x00021D38),  # dsll   $v1, $v0, 20
    (0x001C5E48, 0x00042138),  # dsll   $a0, $a0, 4
    (0x001C5E4C, 0x3C020023),  # lui    $v0, 0x0023
    (0x001C5E50, 0x0004203C),  # dsll32 $a0, $a0, 0
    (0x001C5E54, 0xFC4389F0),  # sd     $v1, -0x7610($v0)
    (0x001C5E58, 0x0004203F),  # dsra32 $a0, $a0, 0
    (0x001C5EF8, 0x3C022AAA),  # lui    $v0, 0x2AAA
]

# Stock instructions for Album Blitter B centering offset (0x001D32FC..0x001D332C)
STOCK_ALBUM_CENTER = [
    (0x001D32FC, 0x2404000F),  # addiu  $a0, $zero, 15
    (0x001D3300, 0x3223FFFF),  # andi   $v1, $s1, 0xFFFF
    (0x001D3304, 0x00831823),  # subu   $v1, $a0, $v1
    (0x001D3308, 0x0000982D),  # move   $s3, $zero
    (0x001D330C, 0x0003203C),  # dsll32 $a0, $v1, 0
    (0x001D3310, 0x26940002),  # addiu  $s4, $s4, 2
    (0x001D3314, 0x26430001),  # addiu  $v1, $s2, 1
    (0x001D3318, 0x0004203F),  # dsra32 $a0, $a0, 0
    (0x001D331C, 0x3072FFFF),  # andi   $s2, $v1, 0xFFFF
    (0x001D3320, 0x26B51800),  # addiu  $s5, $s5, 0x1800
    (0x001D3324, 0x000418B8),  # dsll   $v1, $a0, 2
    (0x001D3328, 0x0064182D),  # daddu  $v1, $v1, $a0
    (0x001D332C, 0x00031978),  # dsll   $v1, $v1, 5
]

# Dialogue/Backlog 256x512 VRAM + 48 KB RAM patches (active when cols > 32)
EXPAND_DLG_256_PATCHES = [
    (0x0022869E, 2, 0x0002,     0x0004),      # Window 0 upload TBW (0x1C00..0x1CFF)
    (0x002286DE, 2, 0x0002,     0x0004),      # Window 1 upload TBW (0x3AC0..0x3BBF)
    (0x002286FE, 2, 0x0002,     0x0004),      # Nameplate upload TBW
    (0x0022888E, 2, 0x0002,     0x0004),      # Window 0 TEX0 TBW
    (0x00228896, 2, 0x0080,     0x0100),      # Window 0 TEX0 Width (128 -> 256)
    (0x002288AE, 2, 0x0002,     0x0004),      # Window 1 TEX0 TBW
    (0x002288B6, 2, 0x0080,     0x0100),      # Window 1 TEX0 Width (128 -> 256)
    (0x001B9314, 4, 0x34068000, 0x3406C000),  # ori $a2, $zero, 0xC000
    (0x001B96C0, 4, 0x34068000, 0x3406C000),  # ori $a2, $zero, 0xC000
    (0x001B9A10, 4, 0x34068000, 0x3406C000),  # ori $a2, $zero, 0xC000
    (0x001BC9F8, 4, 0x34088000, 0x3408C000),  # ori $t0, $zero, 0xC000 (Win1)
    (0x001C1CC0, 4, 0x34088000, 0x3408C000),  # ori $t0, $zero, 0xC000 (Win0 per-char)
    (0x001C57FC, 4, 0x34088000, 0x3408C000),  # ori $t0, $zero, 0xC000 (Win0 redraw)
]

# Choice 1024x128 VRAM + 64 KB RAM patches (active when ch_max > 20)
EXPAND_CHOICE_1024_PATCHES = [
    (0x002286BE, 2, 0x0008,     0x0010),      # Choice upload TBW
    (0x002286C6, 2, 0x0200,     0x0400),      # Choice upload Width (512 -> 1024)
    (0x0022892E, 2, 0x0008,     0x0010),      # Slot 5 TEX0 TBW
    (0x00228936, 2, 0x0200,     0x0400),      # Slot 5 TEX0 Width (512 -> 1024)
    (0x001B9200, 4, 0x000422C0, 0x00042300),  # sll   $a0, $a0, 12
    (0x001B92A0, 4, 0x24080200, 0x24080400),  # addiu $t0, $zero, 1024
    (0x001B934C, 4, 0x34068000, 0x3C060001),  # lui $a2, 0x0001
    (0x001B9498, 4, 0x34068000, 0x3C060001),  # lui $a2, 0x0001
]


class ShanaTextSpacingPatcher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana Text Scale, Spacing, Alignment, Choice & Album Patcher")
        self.geometry("780x685")
        self.minsize(740, 665)
        self.resizable(True, True)
        
        import ctypes
        myappid = 'shana.text.handler' # A unique string ID for this specific app
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        
        icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mea.ico")
        if os.path.exists(icon_path):
            self.iconbitmap(icon_path)
            
        self.eval('tk::PlaceWindow . center')

        # File selector
        f_top = tk.LabelFrame(self, text="Target Executable (SLPS_255.99)", padx=8, pady=6)
        f_top.pack(fill=tk.X, padx=10, pady=(10, 6))

        self.ent_path = tk.Entry(f_top)
        self.ent_path.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        tk.Button(f_top, text="Browse...", command=self.browse).pack(side=tk.LEFT, padx=2)
        tk.Button(f_top, text="Inspect", command=self.inspect_current, bg="lightblue").pack(side=tk.LEFT, padx=2)

        # Tabbed interface
        nb = ttk.Notebook(self)
        nb.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        tab_dlg = tk.Frame(nb)
        tab_ch = tk.Frame(nb)
        tab_alb = tk.Frame(nb)
        nb.add(tab_dlg, text="  Dialogue, Backlog & Nameplate  ")
        nb.add(tab_ch, text="  Choice Menu (42-Char)  ")
        nb.add(tab_alb, text="  Album / Extra Menu  ")

        # ==================== TAB 1: DIALOGUE & NAMEPLATE ====================
        f_sc = tk.LabelFrame(tab_dlg, text="1. Glyph Display Size (Dialogue & Backlog + Optional Nameplate Size)", padx=10, pady=6)
        f_sc.pack(fill=tk.X, padx=8, pady=(8, 4))

        self.var_scale = tk.BooleanVar(value=True)
        row_sc = tk.Frame(f_sc)
        row_sc.pack(fill=tk.X, pady=(0, 4))
        tk.Checkbutton(
            row_sc, text="Dialogue & Backlog glyph size (px, 12-24):",
            variable=self.var_scale, command=self._update_controls
        ).pack(side=tk.LEFT)
        self.spin_scale = self._make_spin(row_sc, 12, 24, "18")
        self.spin_scale.pack(side=tk.LEFT, padx=6)
        tk.Label(row_sc, text="(unchecked = stock 24x24)", fg="gray35").pack(side=tk.LEFT)

        self.var_name_scale = tk.BooleanVar(value=False)
        row_nsc = tk.Frame(f_sc)
        row_nsc.pack(fill=tk.X)
        tk.Checkbutton(
            row_nsc, text="Independent Nameplate glyph size (px, 12-24):",
            variable=self.var_name_scale, command=self._update_controls
        ).pack(side=tk.LEFT)
        self.spin_name_scale = self._make_spin(row_nsc, 12, 24, "22")
        self.spin_name_scale.pack(side=tk.LEFT, padx=6)
        tk.Label(row_nsc, text="(unchecked = match Dialogue size)", fg="gray35").pack(side=tk.LEFT)

        f_sp = tk.LabelFrame(tab_dlg, text="2. Horizontal Letter Spacing (Push Closer Independently)", padx=10, pady=6)
        f_sp.pack(fill=tk.X, padx=8, pady=4)

        self.var_dlg_step = tk.BooleanVar(value=True)
        row_dlg = tk.Frame(f_sp)
        row_dlg.pack(fill=tk.X, pady=(0, 4))
        tk.Checkbutton(
            row_dlg, text="Override Dialogue X-Step (px, 10-24):",
            variable=self.var_dlg_step, command=self._update_controls
        ).pack(side=tk.LEFT)
        self.spin_dlg_step = self._make_spin(row_dlg, 10, 24, "14")
        self.spin_dlg_step.pack(side=tk.LEFT, padx=6)
        tk.Label(row_dlg, text="(unchecked = auto-match Dialogue size)", fg="gray35").pack(side=tk.LEFT)

        self.var_name_step = tk.BooleanVar(value=True)
        row_name = tk.Frame(f_sp)
        row_name.pack(fill=tk.X)
        tk.Checkbutton(
            row_name, text="Override Nameplate X-Step (px, 10-24):",
            variable=self.var_name_step, command=self._update_controls
        ).pack(side=tk.LEFT)
        self.spin_name_step = self._make_spin(row_name, 10, 24, "18")
        self.spin_name_step.pack(side=tk.LEFT, padx=6)
        tk.Label(row_name, text="(unchecked = stock 24 px spacing)", fg="gray35").pack(side=tk.LEFT)

        f_dm = tk.LabelFrame(tab_dlg, text="3. Dialogue Box Origin Nudge (0x001C0A64 + 0x001C0A7C)", padx=10, pady=6)
        f_dm.pack(fill=tk.X, padx=8, pady=4)

        row_dm = tk.Frame(f_dm)
        row_dm.pack(fill=tk.X)
        tk.Label(row_dm, text="Dialogue X Nudge (px, -40..+40):").pack(side=tk.LEFT)
        self.spin_dx = self._make_spin(row_dm, -40, 40, "0")
        self.spin_dx.pack(side=tk.LEFT, padx=(6, 18))
        tk.Label(row_dm, text="Dialogue Y Nudge (px, -30..+30):").pack(side=tk.LEFT)
        self.spin_dy = self._make_spin(row_dm, -30, 30, "0")
        self.spin_dy.pack(side=tk.LEFT, padx=6)

        f_al = tk.LabelFrame(tab_dlg, text="4. Speaker Nameplate Centering & Fine Alignment", padx=10, pady=6)
        f_al.pack(fill=tk.X, padx=8, pady=4)

        self.var_auto_center = tk.BooleanVar(value=True)
        tk.Checkbutton(
            f_al,
            text="Auto-center nameplate horizontally & vertically for custom scale/spacing",
            variable=self.var_auto_center, command=self._update_preview
        ).pack(anchor="w", pady=(0, 4))

        row_nudge = tk.Frame(f_al)
        row_nudge.pack(fill=tk.X)
        tk.Label(row_nudge, text="Nameplate X Nudge (px, -40..+40):").pack(side=tk.LEFT)
        self.spin_nx = self._make_spin(row_nudge, -40, 40, "0")
        self.spin_nx.pack(side=tk.LEFT, padx=(6, 18))
        tk.Label(row_nudge, text="Nameplate Y Nudge (px, -30..+30):").pack(side=tk.LEFT)
        self.spin_ny = self._make_spin(row_nudge, -30, 30, "0")
        self.spin_ny.pack(side=tk.LEFT, padx=6)

        f_ln = tk.LabelFrame(tab_dlg, text="5. Dialogue Line Width (22 Stock | 23-32 Standard | 33-56 Expanded 256x512)", padx=10, pady=6)
        f_ln.pack(fill=tk.X, padx=8, pady=4)

        row_ln = tk.Frame(f_ln)
        row_ln.pack(fill=tk.X)
        tk.Label(row_ln, text="Max characters per line (22-56):", font=("Arial", 9, "bold")).pack(side=tk.LEFT)
        self.spin_cols = self._make_spin(row_ln, 22, 56, "40")
        self.spin_cols.pack(side=tk.LEFT, padx=8)
        tk.Label(row_ln, text="(33-56 moves Choice VRAM to 0x3BC0 & uses 48 KB RAM/win)", fg="gray35").pack(side=tk.LEFT)

        # ==================== TAB 2: CHOICE MENU ====================
        f_csc = tk.LabelFrame(tab_ch, text="1. Choice Glyph Size & Horizontal Spacing (0x00228A34 + 0x001C5F74)", padx=10, pady=8)
        f_csc.pack(fill=tk.X, padx=8, pady=(10, 6))

        self.var_ch_scale = tk.BooleanVar(value=True)
        row_csc = tk.Frame(f_csc)
        row_csc.pack(fill=tk.X, pady=(0, 6))
        tk.Checkbutton(
            row_csc, text="Choice glyph size (px, 12-24):",
            variable=self.var_ch_scale, command=self._update_controls
        ).pack(side=tk.LEFT)
        self.spin_ch_scale = self._make_spin(row_csc, 12, 24, "18")
        self.spin_ch_scale.pack(side=tk.LEFT, padx=6)
        tk.Label(row_csc, text="(unchecked = stock 24x24)", fg="gray35").pack(side=tk.LEFT)

        self.var_ch_step = tk.BooleanVar(value=True)
        row_cst = tk.Frame(f_csc)
        row_cst.pack(fill=tk.X)
        tk.Checkbutton(
            row_cst, text="Override Choice X-Step (px, 10-24):",
            variable=self.var_ch_step, command=self._update_controls
        ).pack(side=tk.LEFT)
        self.spin_ch_step = self._make_spin(row_cst, 10, 24, "14")
        self.spin_ch_step.pack(side=tk.LEFT, padx=6)
        tk.Label(row_cst, text="(unchecked = stock 24 px spacing)", fg="gray35").pack(side=tk.LEFT)

        f_cal = tk.LabelFrame(tab_ch, text="2. Choice Bar Auto-Centering & Fine Alignment (0x001C5E14 + 0x001C5D5C)", padx=10, pady=8)
        f_cal.pack(fill=tk.X, padx=8, pady=6)

        self.var_ch_auto_center = tk.BooleanVar(value=True)
        tk.Checkbutton(
            f_cal,
            text="Auto-center choices horizontally & vertically for custom scale/spacing",
            variable=self.var_ch_auto_center, command=self._update_preview
        ).pack(anchor="w", pady=(0, 6))

        row_cn = tk.Frame(f_cal)
        row_cn.pack(fill=tk.X)
        tk.Label(row_cn, text="Choice X Nudge (px, -40..+40):").pack(side=tk.LEFT)
        self.spin_cx = self._make_spin(row_cn, -40, 40, "0")
        self.spin_cx.pack(side=tk.LEFT, padx=(6, 18))
        tk.Label(row_cn, text="Choice Y Nudge (px, -30..+30):").pack(side=tk.LEFT)
        self.spin_cy = self._make_spin(row_cn, -30, 30, "0")
        self.spin_cy.pack(side=tk.LEFT, padx=6)

        f_cln = tk.LabelFrame(tab_ch, text="3. Choice Character Limit (20 Stock | 21-42 Expanded 1024x128 VRAM)", padx=10, pady=8)
        f_cln.pack(fill=tk.X, padx=8, pady=6)

        row_cln = tk.Frame(f_cln)
        row_cln.pack(fill=tk.X)
        tk.Label(row_cln, text="Max characters per choice (20-42):", font=("Arial", 9, "bold")).pack(side=tk.LEFT)
        self.spin_ch_max = self._make_spin(row_cln, 20, 42, "34")
        self.spin_ch_max.pack(side=tk.LEFT, padx=8)
        tk.Label(row_cln, text="(21-42 expands Choice VRAM 0x3BC0..0x3CBF & RAM to 64 KB)", fg="gray35").pack(side=tk.LEFT)

        tk.Label(
            f_cln,
            text=(
                "Tip: The choice bar is 520 px wide (~480 px usable inner width).\n"
                "At 18x18 scale and 14 px step, up to 34-36 characters fit cleanly inside the bar."
            ),
            fg="gray30", justify="left", anchor="w"
        ).pack(fill=tk.X, pady=(8, 0))

        # ==================== TAB 3: ALBUM / EXTRA MENU ====================
        f_asc = tk.LabelFrame(tab_alb, text="1. Album Glyph Size & Horizontal Spacing (Sprites 202 & 203)", padx=10, pady=8)
        f_asc.pack(fill=tk.X, padx=8, pady=(10, 6))

        self.var_alb_scale = tk.BooleanVar(value=False)
        row_asc = tk.Frame(f_asc)
        row_asc.pack(fill=tk.X, pady=(0, 6))
        tk.Checkbutton(
            row_asc, text="Album glyph size (px, 12-24):",
            variable=self.var_alb_scale, command=self._update_controls
        ).pack(side=tk.LEFT)
        self.spin_alb_scale = self._make_spin(row_asc, 12, 24, "20")
        self.spin_alb_scale.pack(side=tk.LEFT, padx=6)
        tk.Label(row_asc, text="(unchecked = stock 20x20)", fg="gray35").pack(side=tk.LEFT)

        self.var_alb_step = tk.BooleanVar(value=True)
        row_ast = tk.Frame(f_asc)
        row_ast.pack(fill=tk.X)
        tk.Checkbutton(
            row_ast, text="Override Album X-Step (px, 10-24):",
            variable=self.var_alb_step, command=self._update_controls
        ).pack(side=tk.LEFT)
        self.spin_alb_step = self._make_spin(row_ast, 10, 24, "14")
        self.spin_alb_step.pack(side=tk.LEFT, padx=6)
        tk.Label(row_ast, text="(unchecked = stock 20 px spacing)", fg="gray35").pack(side=tk.LEFT)

        f_aal = tk.LabelFrame(tab_alb, text="2. Album Alignment & Auto-Centering (0x001D32FC + 0x001D2E90/EC0 + 0x001D2118)", padx=10, pady=8)
        f_aal.pack(fill=tk.X, padx=8, pady=6)

        self.var_alb_auto_center = tk.BooleanVar(value=True)
        tk.Checkbutton(
            f_aal,
            text="Auto-adjust list centering & title vertical alignment for custom scale/spacing",
            variable=self.var_alb_auto_center, command=self._update_preview
        ).pack(anchor="w", pady=(0, 6))

        row_an1 = tk.Frame(f_aal)
        row_an1.pack(fill=tk.X, pady=(0, 4))
        tk.Label(row_an1, text="Title X Nudge (px, -40..+40):").pack(side=tk.LEFT)
        self.spin_atx = self._make_spin(row_an1, -40, 40, "0")
        self.spin_atx.pack(side=tk.LEFT, padx=(6, 18))
        tk.Label(row_an1, text="Title Y Nudge (px, -30..+30):").pack(side=tk.LEFT)
        self.spin_aty = self._make_spin(row_an1, -30, 30, "0")
        self.spin_aty.pack(side=tk.LEFT, padx=6)

        row_an2 = tk.Frame(f_aal)
        row_an2.pack(fill=tk.X)
        tk.Label(row_an2, text="List X Nudge (px, -40..+40):").pack(side=tk.LEFT)
        self.spin_alx = self._make_spin(row_an2, -40, 40, "0")
        self.spin_alx.pack(side=tk.LEFT, padx=6)

        f_aln = tk.LabelFrame(tab_alb, text="3. Album Title Bar Character Limit (Sprite 202: 16 Stock | up to 20 Free)", padx=10, pady=8)
        f_aln.pack(fill=tk.X, padx=8, pady=6)

        row_aln = tk.Frame(f_aln)
        row_aln.pack(fill=tk.X)
        tk.Label(row_aln, text="Max characters in Album title bar (16-20):", font=("Arial", 9, "bold")).pack(side=tk.LEFT)
        self.spin_alb_max = self._make_spin(row_aln, 16, 20, "20")
        self.spin_alb_max.pack(side=tk.LEFT, padx=8)
        tk.Label(row_aln, text="(uses existing 256x64 VRAM sheet; list entries hold up to 21 chars)", fg="gray35").pack(side=tk.LEFT)

        tk.Label(
            f_aln,
            text=(
                "Tip: Stock Album text uses 20x20 glyphs at 20 px spacing.\n"
                "Keeping scale at 18-20 px and tightening X-Step to 13-15 px removes the double-spaced look cleanly."
            ),
            fg="gray30", justify="left", anchor="w"
        ).pack(fill=tk.X, pady=(8, 0))

        # ==================== BOTTOM PREVIEW & ACTIONS ====================
        self.lbl_preview = tk.Label(self, text="", fg="darkgreen", anchor="w", justify="left")
        self.lbl_preview.pack(fill=tk.X, padx=14, pady=(4, 2))

        f_btn = tk.Frame(self)
        f_btn.pack(fill=tk.X, padx=10, pady=(4, 6))

        tk.Button(
            f_btn, text="Apply Patch to SLPS_255.99", command=self.apply_patch,
            bg="lightgreen", font=("Arial", 10, "bold"), width=28
        ).pack(side=tk.LEFT, padx=6)
        tk.Button(
            f_btn, text="Restore Stock Defaults", command=self.restore_stock,
            bg="mistyrose", font=("Arial", 10), width=24
        ).pack(side=tk.RIGHT, padx=6)

        self.lbl_status = tk.Label(
            self, text="Select SLPS_255.99 and click Inspect or Apply Patch.",
            fg="gray30", anchor="w", justify="left", wraplength=745
        )
        self.lbl_status.pack(fill=tk.X, padx=14, pady=(0, 8))

        self._update_controls()

    def _make_spin(self, parent, lo, hi, default):
        sp = tk.Spinbox(parent, from_=lo, to=hi, width=5, justify="center", command=self._update_preview)
        sp.delete(0, tk.END)
        sp.insert(0, default)
        sp.bind("<KeyRelease>", lambda e: self._update_preview())
        return sp

    def _update_controls(self):
        self.spin_scale.config(state="normal" if self.var_scale.get() else "disabled")
        self.spin_name_scale.config(state="normal" if self.var_name_scale.get() else "disabled")
        self.spin_dlg_step.config(state="normal" if self.var_dlg_step.get() else "disabled")
        self.spin_name_step.config(state="normal" if self.var_name_step.get() else "disabled")
        self.spin_ch_scale.config(state="normal" if self.var_ch_scale.get() else "disabled")
        self.spin_ch_step.config(state="normal" if self.var_ch_step.get() else "disabled")
        self.spin_alb_scale.config(state="normal" if self.var_alb_scale.get() else "disabled")
        self.spin_alb_step.config(state="normal" if self.var_alb_step.get() else "disabled")
        self._update_preview()

    def _safe_int(self, widget, default):
        try:
            return int(widget.get().strip())
        except ValueError:
            return default

    def _set_spin(self, spin, val):
        prev = spin.cget("state")
        spin.config(state="normal")
        spin.delete(0, tk.END)
        spin.insert(0, str(val))
        spin.config(state=prev)

    def _update_preview(self):
        sc = self._safe_int(self.spin_scale, 24) if self.var_scale.get() else 24
        nm_sc = self._safe_int(self.spin_name_scale, sc) if self.var_name_scale.get() else sc
        dlg = self._safe_int(self.spin_dlg_step, sc) if self.var_dlg_step.get() else sc
        nm = self._safe_int(self.spin_name_step, 24) if self.var_name_step.get() else 24
        cols = self._safe_int(self.spin_cols, 22)
        dx = self._safe_int(self.spin_dx, 0)
        dlg_fit = (528 - min(0, dx)) // max(1, dlg)

        ch_sc = self._safe_int(self.spin_ch_scale, 24) if self.var_ch_scale.get() else 24
        ch_st = self._safe_int(self.spin_ch_step, 24) if self.var_ch_step.get() else 24
        ch_max = self._safe_int(self.spin_ch_max, 20)
        ch_fit = (480 - ch_sc) // max(1, ch_st) + 1

        alb_sc = self._safe_int(self.spin_alb_scale, 20) if self.var_alb_scale.get() else 20
        alb_st = self._safe_int(self.spin_alb_step, 20) if self.var_alb_step.get() else 20
        alb_max = self._safe_int(self.spin_alb_max, 16)
        alb_fit = (300 - alb_sc) // max(1, alb_st) + 1

        self.lbl_preview.config(
            text=(
                f"Dialogue: {sc}x{sc} / {dlg}px ({cols}x3={cols*3} chars, ~{dlg_fit}/line) | Name: {nm_sc}x{nm_sc} / {nm}px\n"
                f"Choices:  {ch_sc}x{ch_sc} / {ch_st}px (max {ch_max}, ~{ch_fit} fit) | "
                f"Album: {alb_sc}x{alb_sc} / {alb_st}px (title max {alb_max}, list ~{min(21, alb_fit)} fit in 300px)"
            )
        )

    def browse(self):
        p = filedialog.askopenfilename(filetypes=[("PS2 Executable", "SLPS_*.* *.*")])
        if not p:
            return
        self.ent_path.delete(0, tk.END)
        self.ent_path.insert(0, p)
        self.inspect_current()

    def _read_u(self, data, segs, va, width):
        foff = va_to_foff(va, segs)
        if foff is None:
            raise ValueError(f"Could not resolve RAM 0x{va:08X} in ELF.")
        fmt = "<I" if width == 4 else "<H"
        return struct.unpack_from(fmt, data, foff)[0]

    def _write_u(self, data, segs, va, width, val):
        foff = va_to_foff(va, segs)
        if foff is None:
            raise ValueError(f"Could not resolve RAM 0x{va:08X} in ELF.")
        fmt = "<I" if width == 4 else "<H"
        struct.pack_into(fmt, data, foff, val)

    def inspect_current(self):
        path = self.ent_path.get().strip()
        if not path or not os.path.exists(path):
            messagebox.showerror("Error", "Select a valid SLPS_255.99 file first.")
            return
        try:
            with open(path, "rb") as f:
                data = f.read()
            segs = parse_elf_load_segs(data)

            # Dialogue & Nameplate state
            cols = self._read_u(data, segs, 0x001C53B0, 4) & 0xFFFF
            scale_px = self._read_u(data, segs, 0x001B9140, 4) & 0xFFFF
            w_cbc = self._read_u(data, segs, 0x001C0CBC, 4)
            w_bd8 = self._read_u(data, segs, 0x001C0BD8, 4)
            w_38c = self._read_u(data, segs, 0x001A638C, 4)
            w_d20 = self._read_u(data, segs, 0x001C0D20, 4)
            w_438 = self._read_u(data, segs, 0x001A6438, 4)
            imm_dx = self._read_u(data, segs, 0x001C0A64, 4) & 0xFFFF
            imm_dy = self._read_u(data, segs, 0x001C0A7C, 4) & 0xFFFF
            imm_nx = self._read_u(data, segs, 0x001C0CA8, 4) & 0xFFFF
            imm_ny = self._read_u(data, segs, 0x001C0CE4, 4) & 0xFFFF
            atlas_w = self._read_u(data, segs, 0x00228896, 2)

            # Choice Menu state
            ch_tbp = self._read_u(data, segs, 0x002286BC, 2)
            ch_atlas_w = self._read_u(data, segs, 0x00228936, 2)
            w_4c0 = self._read_u(data, segs, 0x001B94C0, 4)
            ch_sc = self._read_u(data, segs, 0x00228A34, 2) >> 4
            ch_st = (self._read_u(data, segs, 0x001C5F74, 4) & 0xFFFF) >> 4
            ch_max = self._read_u(data, segs, 0x001B92B4, 4) & 0xFFFF
            w_5e14 = self._read_u(data, segs, 0x001C5E14, 4)
            imm_cy = self._read_u(data, segs, 0x001C5D5C, 4) & 0xFFFF
            simm_cy = imm_cy - 0x10000 if (imm_cy & 0x8000) else imm_cy

            # Album Menu state
            alb_sc = self._read_u(data, segs, 0x0023D384, 2) >> 4
            alb_st = (self._read_u(data, segs, 0x001D2ED0, 4) & 0xFFFF) >> 4
            alb_max = self._read_u(data, segs, 0x001D2E94, 4) & 0xFFFF
            w_3300 = self._read_u(data, segs, 0x001D3300, 4)
            imm_atx = self._read_u(data, segs, 0x001D2E90, 4) & 0xFFFF
            imm_aty = self._read_u(data, segs, 0x001D2EC0, 4) & 0xFFFF
            imm_alx = self._read_u(data, segs, 0x001D2118, 4) & 0xFFFF

            self._set_spin(self.spin_cols, cols)
            self.var_scale.set(scale_px != 24)
            self._set_spin(self.spin_scale, scale_px)

            # Independent Nameplate Scale
            if (w_cbc & 0xFFFF0000) == 0x3C040000:
                nm_sc = (w_cbc & 0xFFFF) >> 3
                self.var_name_scale.set(True)
                self._set_spin(self.spin_name_scale, nm_sc)
                nm_sc_desc = f"{nm_sc}px"
            else:
                nm_sc = scale_px
                self.var_name_scale.set(False)
                nm_sc_desc = f"Match({scale_px})"

            # Dialogue X-step
            if w_bd8 == 0x946501C4:
                self.var_dlg_step.set(False)
                dlg_desc = f"Auto({scale_px}px)"
            elif (w_bd8 & 0xFFFF0000) == 0x24050000:
                dlg_px = (w_bd8 & 0xFFFF) >> 4
                self.var_dlg_step.set(True)
                self._set_spin(self.spin_dlg_step, dlg_px)
                dlg_desc = f"{dlg_px}px"
            else:
                dlg_desc = f"0x{w_bd8:08X}"

            # Nameplate X-step
            if (w_38c & 0xFFFF0000) == 0x24020000:
                nm_px = (w_38c & 0xFFFF) >> 4
                if nm_px != 24:
                    self.var_name_step.set(True)
                    self._set_spin(self.spin_name_step, nm_px)
                    nm_desc = f"{nm_px}px"
                elif (w_d20 & 0xFFFF0000) == 0x24070000:
                    nm_px = (w_d20 & 0xFFFF) >> 4
                    self.var_name_step.set(True)
                    self._set_spin(self.spin_name_step, nm_px)
                    nm_desc = f"{nm_px}px"
                else:
                    self.var_name_step.set(False)
                    nm_desc = "24px"
            else:
                nm_desc = f"0x{w_38c:08X}"

            # Dialogue & Nameplate nudges
            dx = (imm_dx - 0x6F00) // 16
            dy = round((imm_dy - 0x0301) / 8)
            self._set_spin(self.spin_dx, dx)
            self._set_spin(self.spin_dy, dy)

            auto_c = (w_438 & 0xFFFF0000) == 0x24020000
            self.var_auto_center.set(auto_c)
            nx = (imm_nx - 0x6F00) // 16
            auto_y_gs = (24 - nm_sc) * 4 if auto_c else 0
            ny = round((imm_ny - 0x0191 - auto_y_gs) / 8)
            self._set_spin(self.spin_nx, nx)
            self._set_spin(self.spin_ny, ny)

            # Choice Menu UI sync
            self.var_ch_scale.set(ch_sc != 24)
            self._set_spin(self.spin_ch_scale, ch_sc)
            self.var_ch_step.set(ch_st != 24)
            self._set_spin(self.spin_ch_step, ch_st)
            self._set_spin(self.spin_ch_max, ch_max)

            ch_patched_center = (w_5e14 == 0x24020AAB)
            if ch_patched_center:
                half_st_read = self._read_u(data, segs, 0x001C5E30, 4) & 0xFFFF
                const_gs = self._read_u(data, segs, 0x001C5E38, 4) & 0xFFFF
                ch_auto_c = (half_st_read == ch_st * 8) and (ch_st != 24 or ch_sc != 24 or simm_cy != 20 or const_gs != 520 * 8)
                eff_sc = ch_sc if ch_auto_c else 24
                eff_st = ch_st if ch_auto_c else 24
                cx = round((const_gs / 8.0 - (520 - eff_sc + eff_st)) / 2.0)
                cy = simm_cy - 20 - ((24 - ch_sc) // 2 if ch_auto_c else 0)
            else:
                ch_auto_c = False
                cx = 0
                cy = simm_cy - 20

            self.var_ch_auto_center.set(ch_auto_c)
            self._set_spin(self.spin_cx, cx)
            self._set_spin(self.spin_cy, cy)

            # Album Menu UI sync
            self.var_alb_scale.set(alb_sc != 20)
            self._set_spin(self.spin_alb_scale, alb_sc)
            self.var_alb_step.set(alb_st != 20)
            self._set_spin(self.spin_alb_step, alb_st)
            self._set_spin(self.spin_alb_max, alb_max)
            alb_auto_c = (w_3300 == 0x02240018)
            self.var_alb_auto_center.set(alb_auto_c)

            atx = (imm_atx - 0x7780) // 16
            alb_auto_y_gs = (20 - alb_sc) * 4 if alb_auto_c else 0
            aty = round((imm_aty - 0x7C00 - alb_auto_y_gs) / 8)
            alx = (imm_alx - 0x0280) // 16
            self._set_spin(self.spin_atx, atx)
            self._set_spin(self.spin_aty, aty)
            self._set_spin(self.spin_alx, alx)

            self._update_controls()
            stub_warn = " [CHOICE STUBBED! Re-apply]" if w_4c0 != 0x3C020032 else ""
            self.lbl_status.config(
                text=(
                    f"SLPS state: Dlg {cols} chars ({atlas_w}x512) {scale_px}px/{dlg_desc} ({dx:+d},{dy:+d}) | "
                    f"Name {nm_sc_desc}/{nm_desc} | "
                    f"Choices max {ch_max} ({ch_atlas_w}x128 @ 0x{ch_tbp:04X}) {ch_sc}px/{ch_st}px | "
                    f"Album {alb_sc}px/{alb_st}px (title {alb_max} chars, Center {'ON' if alb_auto_c else 'OFF'}){stub_warn}"
                ),
                fg="firebrick" if stub_warn else "navy"
            )
        except Exception as e:
            messagebox.showerror("Inspect Error", str(e))

    def _patch_file(
        self,
        scale_px, name_scale_px, dlg_step_px, name_step_px,
        dlg_dx, dlg_dy, auto_center, nx_px, ny_px, cols,
        ch_scale_px, ch_step_px, ch_auto_center, ch_dx, ch_dy, ch_max,
        alb_scale_px, alb_step_px, alb_auto_center, alb_tx, alb_ty, alb_lx, alb_max
    ):
        path = self.ent_path.get().strip()
        if not path or not os.path.exists(path):
            messagebox.showerror("Error", "Select a valid SLPS_255.99 file first.")
            return
        try:
            with open(path, "rb") as f:
                data = bytearray(f.read())
            segs = parse_elf_load_segs(data)

            bak = path + ".bak"
            if not os.path.exists(bak):
                with open(bak, "wb") as bf:
                    bf.write(data)

            # 1. Dialogue line width constants (22..56)
            self._write_u(data, segs, 0x001C53B0, 4, 0x24050000 | cols)
            self._write_u(data, segs, 0x001C1CB8, 4, 0x24060000 | cols)
            self._write_u(data, segs, 0x001C57F0, 4, 0x24060000 | cols)
            self._write_u(data, segs, 0x001BC9EC, 4, 0x24060000 | cols)
            self._write_u(data, segs, 0x001C0C04, 4, 0x2A620000 | cols)

            if cols == 22:
                for va, word in STOCK_ROW_MUL22:
                    self._write_u(data, segs, va, 4, word)
            else:
                self._write_u(data, segs, 0x001B9940, 4, 0x24030000 | cols)
                self._write_u(data, segs, 0x001B9948, 4, 0x00830018)
                self._write_u(data, segs, 0x001B9950, 4, 0x00001812)
                self._write_u(data, segs, 0x001B9954, 4, 0x00000000)
                self._write_u(data, segs, 0x001B9958, 4, 0x00000000)

            # 2. Bulk VRAM upload strip counts & partial strip height
            total_tiles = cols * 3
            full_strips = (total_tiles - 1) // 21
            rem_px = (total_tiles - full_strips * 21) * 24

            self._write_u(data, segs, 0x001B93CC, 4, 0x2A430000 | full_strips)
            self._write_u(data, segs, 0x001B93D8, 4, 0x24030000 | rem_px)
            self._write_u(data, segs, 0x001B9778, 4, 0x2A430000 | full_strips)
            self._write_u(data, segs, 0x001B9784, 4, 0x24030000 | rem_px)
            self._write_u(data, segs, 0x001B98A4, 4, 0x2A020000 | full_strips)
            self._write_u(data, segs, 0x001B98D0, 4, 0x24020000 | rem_px)

            # 3. VRAM & RAM expansion for Dialogue (cols > 32) and Choices (ch_max > 20)
            expand_dlg = cols > 32
            expand_ch = ch_max > 20
            relocate_ch = expand_dlg or expand_ch

            for va, width, stock_val, exp_val in EXPAND_DLG_256_PATCHES:
                self._write_u(data, segs, va, width, exp_val if expand_dlg else stock_val)

            for va, width, stock_val, exp_val in EXPAND_CHOICE_1024_PATCHES:
                self._write_u(data, segs, va, width, exp_val if expand_ch else stock_val)

            ch_tbp = 0x3BC0 if relocate_ch else 0x1C80
            self._write_u(data, segs, 0x002286BC, 2, ch_tbp)
            self._write_u(data, segs, 0x0022892C, 2, ch_tbp)

            sz_ch = 0x10000 if expand_ch else 0x8000
            sz_win = 0xC000 if expand_dlg else 0x8000
            total_alloc = sz_ch + 2 * sz_win + 0x2000

            lui_tot = 0x3C020000 | ((total_alloc >> 16) & 0xFFFF)
            ori_tot = 0x34440000 | (total_alloc & 0xFFFF)
            insn_ch = 0x3C010001 if expand_ch else 0x34018000
            insn_win = 0x34010000 | sz_win

            for base_alloc in (0x001C7308, 0x001C76E8):
                self._write_u(data, segs, base_alloc + 0x00, 4, lui_tot)
                self._write_u(data, segs, base_alloc + 0x08, 4, ori_tot)
                self._write_u(data, segs, base_alloc + 0x24, 4, insn_ch)
                self._write_u(data, segs, base_alloc + 0x38, 4, insn_win)
                self._write_u(data, segs, base_alloc + 0x68, 4, insn_win)

            self._write_u(data, segs, 0x0022869C, 2, 0x1C00)
            self._write_u(data, segs, 0x0022888C, 2, 0x1C00)
            self._write_u(data, segs, 0x001B9670, 4, 0x24051C00)
            self._write_u(data, segs, 0x001B945C, 4, 0x0C068648)
            self._write_u(data, segs, 0x001B94C0, 4, 0x3C020032)
            self._write_u(data, segs, 0x001B94C4, 4, 0x3C040023)

            # 4. Nameplate VRAM cache position
            if cols > 32:
                np_u, np_v = 216, 0
            elif cols > 22:
                np_u, np_v = 96, 288
            else:
                np_u, np_v = 72, 72

            self._write_u(data, segs, 0x00228702, 2, np_u)
            self._write_u(data, segs, 0x00228704, 2, np_v)
            self._write_u(data, segs, 0x001C0C60, 4, 0x3C030000 | ((np_v << 4) & 0xFFFF))
            self._write_u(data, segs, 0x001C0C68, 4, 0x34650000 | ((np_u << 4) & 0xFFFF))

            # 5. Dialogue & Backlog GS Scale
            sc = scale_px if scale_px is not None else 24
            clamp_min = min(16, sc)
            self._write_u(data, segs, 0x001B9140, 4, 0x24040000 | sc)
            self._write_u(data, segs, 0x001B90F0, 4, 0x24030000 | sc)
            self._write_u(data, segs, 0x001B90F8, 4, 0x28A40000 | clamp_min)
            self._write_u(data, segs, 0x001B9114, 4, 0x28A40000 | clamp_min)
            if scale_px is not None:
                self._write_u(data, segs, 0x001C0B34, 4, 0x24060000 | sc)
                self._write_u(data, segs, 0x001C0B40, 4, 0x24050000 | sc)
            else:
                self._write_u(data, segs, 0x001C0B34, 4, 0x90A6006C)
                self._write_u(data, segs, 0x001C0B40, 4, 0x90A50070)

            # 6. Independent Nameplate Scale
            if name_scale_px is not None:
                nm_sc = name_scale_px
                np_w = (nm_sc << 4) & 0xFFFF
                np_h = (nm_sc << 3) & 0xFFFF
                self._write_u(data, segs, 0x001C0C94, 4, 0x846557DE)
                self._write_u(data, segs, 0x001C0C98, 4, 0x246450A8)
                self._write_u(data, segs, 0x001C0CB4, 4, 0x24700002)
                self._write_u(data, segs, 0x001C0CB8, 4, 0x3C030023)
                self._write_u(data, segs, 0x001C0CBC, 4, 0x3C040000 | np_h)
                self._write_u(data, segs, 0x001C0CC0, 4, 0x34840000 | np_w)
                self._write_u(data, segs, 0x001C0CC4, 4, 0xAC648A24)
                self._write_u(data, segs, 0x001C0CCC, 4, 0x00000000)
            else:
                nm_sc = sc
                for va, word in STOCK_NAMEPLATE_SETUP:
                    self._write_u(data, segs, va, 4, word)

            # 7. Dialogue X-Step & Box Margin Nudges
            if dlg_step_px is not None:
                self._write_u(data, segs, 0x001C0BD8, 4, 0x24050000 | (dlg_step_px << 4))
            else:
                self._write_u(data, segs, 0x001C0BD8, 4, 0x946501C4)

            imm_dx = (0x6F00 + dlg_dx * 16) & 0xFFFF
            imm_dy = (0x0301 + dlg_dy * 8) & 0xFFFF
            self._write_u(data, segs, 0x001C0A64, 4, 0x64620000 | imm_dx)
            self._write_u(data, segs, 0x001C0A7C, 4, 0x64420000 | imm_dy)

            # 8. Nameplate X-Step & Auto-Centering
            nm_step = name_step_px if name_step_px is not None else 24
            step_gs = nm_step << 4
            self._write_u(data, segs, 0x001C0D20, 4, 0x86070000)
            for va in (0x001A6368, 0x001A638C, 0x001A6394, 0x001A639C):
                self._write_u(data, segs, va, 4, 0x24020000 | step_gs)

            if auto_center:
                half_step_gs = 8 * nm_step
                const_gs = 8 * (192 - nm_sc + nm_step)
                self._write_u(data, segs, 0x001A6438, 4, 0x24020000 | (half_step_gs & 0xFFFF))
                self._write_u(data, segs, 0x001A643C, 4, 0x00A20018)
                self._write_u(data, segs, 0x001A6440, 4, 0x24030000 | (const_gs & 0xFFFF))
                self._write_u(data, segs, 0x001A6444, 4, 0x00001012)
                self._write_u(data, segs, 0x001A6448, 4, 0x00621023)
                self._write_u(data, segs, 0x001A644C, 4, 0x00000000)
                self._write_u(data, segs, 0x001A6450, 4, 0x00000000)
            else:
                for va, word in STOCK_NAMEPLATE_CENTER:
                    self._write_u(data, segs, va, 4, word)

            imm_nx = (0x6F00 + nx_px * 16) & 0xFFFF
            auto_y_gs = (24 - nm_sc) * 4 if auto_center else 0
            imm_ny = (0x0191 + auto_y_gs + ny_px * 8) & 0xFFFF
            self._write_u(data, segs, 0x001C0CA8, 4, 0x65080000 | imm_nx)
            self._write_u(data, segs, 0x001C0CE4, 4, 0x64840000 | imm_ny)

            # 9. Choice Menu: Scale, X-Step, Max Chars, Centering
            ch_sc = ch_scale_px if ch_scale_px is not None else 24
            ch_st = ch_step_px if ch_step_px is not None else 24

            self._write_u(data, segs, 0x00228A34, 2, (ch_sc << 4) & 0xFFFF)
            self._write_u(data, segs, 0x00228A36, 2, (ch_sc << 3) & 0xFFFF)
            self._write_u(data, segs, 0x001C5F74, 4, 0x64A50000 | ((ch_st << 4) & 0xFFFF))

            max_w24 = ch_max * 24
            self._write_u(data, segs, 0x001B92B4, 4, 0x2A420000 | ch_max)
            self._write_u(data, segs, 0x001C5DC8, 4, 0x28610000 | ((max_w24 + 1) & 0xFFFF))
            self._write_u(data, segs, 0x001C5E10, 4, 0x24030000 | (max_w24 & 0xFFFF))

            ch_auto_y = (24 - ch_sc) // 2 if ch_auto_center else 0
            imm_cy = (20 + ch_auto_y + ch_dy) & 0xFFFF
            self._write_u(data, segs, 0x001C5D5C, 4, 0x26820000 | imm_cy)

            if ch_auto_center or ch_dx != 0:
                eff_sc = ch_sc if ch_auto_center else 24
                eff_st = ch_st if ch_auto_center else 24
                ch_half_st = 8 * eff_st
                ch_const_gs = 8 * (520 - eff_sc + eff_st + 2 * ch_dx)
                patched_ch_center = [
                    (0x001C5E14, 0x24020AAB),
                    (0x001C5E18, 0x00620018),
                    (0x001C5E1C, 0x00111D38),
                    (0x001C5E20, 0x3C020023),
                    (0x001C5E24, 0xFC4389F0),
                    (0x001C5E28, 0x0000A812),
                    (0x001C5E2C, 0x0015AC02),
                    (0x001C5E30, 0x24020000 | (ch_half_st & 0xFFFF)),
                    (0x001C5E34, 0x02A20018),
                    (0x001C5E38, 0x24030000 | (ch_const_gs & 0xFFFF)),
                    (0x001C5E3C, 0x00000000),
                    (0x001C5E40, 0x00001012),
                    (0x001C5E44, 0x00622023),
                    (0x001C5E48, 0x00000000),
                    (0x001C5E4C, 0x00000000),
                    (0x001C5E50, 0x00000000),
                    (0x001C5E54, 0x00000000),
                    (0x001C5E58, 0x00000000),
                    (0x001C5EF8, 0x10000009),
                ]
                for va, word in patched_ch_center:
                    self._write_u(data, segs, va, 4, word)
            else:
                for va, word in STOCK_CHOICE_CENTER:
                    self._write_u(data, segs, va, 4, word)

            # 10. Album / Extra Menu (Sprites 202 & 203 + Blitter B Centering)
            alb_sc = alb_scale_px if alb_scale_px is not None else 20
            alb_st = alb_step_px if alb_step_px is not None else 20

            # Sprite 202 (0x0023D380) & Sprite 203 (0x0023D388) display width/height
            self._write_u(data, segs, 0x0023D384, 2, (alb_sc << 4) & 0xFFFF)
            self._write_u(data, segs, 0x0023D386, 2, (alb_sc << 3) & 0xFFFF)
            self._write_u(data, segs, 0x0023D38C, 2, (alb_sc << 4) & 0xFFFF)
            self._write_u(data, segs, 0x0023D38E, 2, (alb_sc << 3) & 0xFFFF)

            # Sprite 202 & Sprite 203 per-character horizontal X-step
            alb_st_gs = (alb_st << 4) & 0xFFFF
            self._write_u(data, segs, 0x001D2ED0, 4, 0x26220000 | alb_st_gs)  # addiu $v0, $s1, step_gs
            self._write_u(data, segs, 0x001D2158, 4, 0x26230000 | alb_st_gs)  # addiu $v1, $s1, step_gs

            # Sprite 202 title bar character cap (16..20) & X/Y position
            self._write_u(data, segs, 0x001D2E94, 4, 0x2A610000 | alb_max)
            self._write_u(data, segs, 0x001D2EE0, 4, 0x2A620000 | alb_max)
            imm_atx = (0x7780 + alb_tx * 16) & 0xFFFF
            alb_auto_y_gs = (20 - alb_sc) * 4 if alb_auto_center else 0
            imm_aty = (0x7C00 + alb_auto_y_gs + alb_ty * 8) & 0xFFFF
            self._write_u(data, segs, 0x001D2E90, 4, 0x24110000 | imm_atx)
            self._write_u(data, segs, 0x001D2EC0, 4, 0x24070000 | imm_aty)

            # Sprite 203 list X nudge
            imm_alx = (0x0280 + alb_lx * 16) & 0xFFFF
            self._write_u(data, segs, 0x001D2118, 4, 0x64840000 | imm_alx)

            # Blitter B centering offset (0x001D32FC..0x001D332C)
            if alb_auto_center and (alb_sc != 20 or alb_st != 20):
                alb_half_st = (8 * alb_st) & 0xFFFF
                alb_const_gs = (8 * (300 - alb_sc + alb_st)) & 0xFFFF
                patched_alb_center = [
                    (0x001D32FC, 0x24040000 | alb_half_st),  # addiu $a0, $zero, 8*step
                    (0x001D3300, 0x02240018),                # mult  $s1, $a0
                    (0x001D3304, 0x24040000 | alb_const_gs), # addiu $a0, $zero, const_gs
                    (0x001D3308, 0x0000982D),                # move  $s3, $zero
                    (0x001D330C, 0x26430001),                # addiu $v1, $s2, 1
                    (0x001D3310, 0x26940002),                # addiu $s4, $s4, 2
                    (0x001D3314, 0x3072FFFF),                # andi  $s2, $v1, 0xFFFF
                    (0x001D3318, 0x00001812),                # mflo  $v1
                    (0x001D331C, 0x00831823),                # subu  $v1, $a0, $v1
                    (0x001D3320, 0x26B51800),                # addiu $s5, $s5, 0x1800
                    (0x001D3324, 0x00000000),                # nop
                    (0x001D3328, 0x00000000),                # nop
                    (0x001D332C, 0x00000000),                # nop
                ]
                for va, word in patched_alb_center:
                    self._write_u(data, segs, va, 4, word)
            else:
                for va, word in STOCK_ALBUM_CENTER:
                    self._write_u(data, segs, va, 4, word)

            with open(path, "wb") as f:
                f.write(data)

            self.inspect_current()
            messagebox.showinfo(
                "Patched",
                f"Successfully updated:\n{path}\n\n"
                f"Dialogue/Backlog: {cols} chars/line | {sc}x{sc} px | Step: {f'{dlg_step_px} px' if dlg_step_px else f'Auto ({sc} px)'} | Nudge: ({dlg_dx:+d}, {dlg_dy:+d})\n"
                f"Nameplate: {nm_sc}x{nm_sc} px | Step: {nm_step} px | Auto-Center: {'ON' if auto_center else 'OFF'} | Nudge: ({nx_px:+d}, {ny_px:+d})\n"
                f"Choices: max {ch_max} chars | {ch_sc}x{ch_sc} px | Step: {ch_st} px | Auto-Center: {'ON' if ch_auto_center else 'OFF'} | Nudge: ({ch_dx:+d}, {ch_dy:+d})\n"
                f"Album/Extra: {alb_sc}x{alb_sc} px | Step: {alb_st} px | Title Max: {alb_max} chars | Nudges: Title({alb_tx:+d},{alb_ty:+d}), List({alb_lx:+d})"
            )
        except Exception as e:
            messagebox.showerror("Patch Error", str(e))

    def apply_patch(self):
        scale_px = None
        if self.var_scale.get():
            scale_px = self._safe_int(self.spin_scale, -1)
            if not (12 <= scale_px <= 24):
                messagebox.showerror("Invalid Scale", "Dialogue glyph scale must be between 12 and 24.")
                return

        name_scale_px = None
        if self.var_name_scale.get():
            name_scale_px = self._safe_int(self.spin_name_scale, -1)
            if not (12 <= name_scale_px <= 24):
                messagebox.showerror("Invalid Nameplate Scale", "Nameplate glyph scale must be between 12 and 24.")
                return

        dlg_step_px = None
        if self.var_dlg_step.get():
            dlg_step_px = self._safe_int(self.spin_dlg_step, -1)
            if not (10 <= dlg_step_px <= 24):
                messagebox.showerror("Invalid Dialogue Step", "Dialogue X-Step must be between 10 and 24.")
                return

        name_step_px = None
        if self.var_name_step.get():
            name_step_px = self._safe_int(self.spin_name_step, -1)
            if not (10 <= name_step_px <= 24):
                messagebox.showerror("Invalid Nameplate Step", "Nameplate X-Step must be between 10 and 24.")
                return

        dlg_dx = self._safe_int(self.spin_dx, 999)
        dlg_dy = self._safe_int(self.spin_dy, 999)
        nx_px = self._safe_int(self.spin_nx, 999)
        ny_px = self._safe_int(self.spin_ny, 999)
        if not (-40 <= dlg_dx <= 40 and -30 <= dlg_dy <= 30 and -40 <= nx_px <= 40 and -30 <= ny_px <= 30):
            messagebox.showerror("Invalid Nudge", "X nudges must be -40..+40 and Y nudges -30..+30.")
            return

        cols = self._safe_int(self.spin_cols, -1)
        if not (22 <= cols <= 56):
            messagebox.showerror("Invalid Line Width", "Dialogue characters per line must be between 22 and 56.")
            return

        ch_scale_px = None
        if self.var_ch_scale.get():
            ch_scale_px = self._safe_int(self.spin_ch_scale, -1)
            if not (12 <= ch_scale_px <= 24):
                messagebox.showerror("Invalid Choice Scale", "Choice glyph scale must be between 12 and 24.")
                return

        ch_step_px = None
        if self.var_ch_step.get():
            ch_step_px = self._safe_int(self.spin_ch_step, -1)
            if not (10 <= ch_step_px <= 24):
                messagebox.showerror("Invalid Choice Step", "Choice X-Step must be between 10 and 24.")
                return

        ch_dx = self._safe_int(self.spin_cx, 999)
        ch_dy = self._safe_int(self.spin_cy, 999)
        if not (-40 <= ch_dx <= 40 and -30 <= ch_dy <= 30):
            messagebox.showerror("Invalid Choice Nudge", "Choice X nudge must be -40..+40 and Y nudge -30..+30.")
            return

        ch_max = self._safe_int(self.spin_ch_max, -1)
        if not (20 <= ch_max <= 42):
            messagebox.showerror("Invalid Choice Limit", "Max characters per choice must be between 20 and 42.")
            return

        alb_scale_px = None
        if self.var_alb_scale.get():
            alb_scale_px = self._safe_int(self.spin_alb_scale, -1)
            if not (12 <= alb_scale_px <= 24):
                messagebox.showerror("Invalid Album Scale", "Album glyph scale must be between 12 and 24.")
                return

        alb_step_px = None
        if self.var_alb_step.get():
            alb_step_px = self._safe_int(self.spin_alb_step, -1)
            if not (10 <= alb_step_px <= 24):
                messagebox.showerror("Invalid Album Step", "Album X-Step must be between 10 and 24.")
                return

        alb_tx = self._safe_int(self.spin_atx, 999)
        alb_ty = self._safe_int(self.spin_aty, 999)
        alb_lx = self._safe_int(self.spin_alx, 999)
        if not (-40 <= alb_tx <= 40 and -30 <= alb_ty <= 30 and -40 <= alb_lx <= 40):
            messagebox.showerror("Invalid Album Nudge", "Album X nudges must be -40..+40 and Y nudge -30..+30.")
            return

        alb_max = self._safe_int(self.spin_alb_max, -1)
        if not (16 <= alb_max <= 20):
            messagebox.showerror("Invalid Album Title Limit", "Album title limit must be between 16 and 20.")
            return

        self._patch_file(
            scale_px, name_scale_px, dlg_step_px, name_step_px,
            dlg_dx, dlg_dy, self.var_auto_center.get(), nx_px, ny_px, cols,
            ch_scale_px, ch_step_px, self.var_ch_auto_center.get(), ch_dx, ch_dy, ch_max,
            alb_scale_px, alb_step_px, self.var_alb_auto_center.get(), alb_tx, alb_ty, alb_lx, alb_max
        )

    def restore_stock(self):
        self._patch_file(
            None, None, None, None, 0, 0, False, 0, 0, 22,
            None, None, False, 0, 0, 20,
            None, None, False, 0, 0, 0, 16
        )


if __name__ == "__main__":
    app = ShanaTextSpacingPatcher()
    app.mainloop()