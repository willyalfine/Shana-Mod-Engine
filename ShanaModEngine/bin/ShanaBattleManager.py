import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import struct
import os

# ==========================================
# SLPS_255.99 BATTLE TABLE RAM ADDRESSES
# ==========================================

ADDR_HP_METER  = 0x00242BE0  # 11 x <2H (Profile 0=Shana, 1..10=Enemies 0..9): (HP, Meter2)
ADDR_ENEMY_DMG = 0x00242C10  # 11 x <3H (Profile 0=fallback, 1..10=Enemies 0..9): (Type0, Type1, Type2)
ADDR_SHANA_DMG = 0x00242C60  # 10 x <3H (Battle 0..9): Shana (Type0, Type1, Type2)
ADDR_DMG_MULTS = 0x00242CA0  # 3 x <5f: Global affinity/state multipliers
ADDR_AI_MATRIX = 0x002440A0  # 11 x 40B (4 rows x 10 s8; active cols 0..2)
ADDR_MOVE_TABLE = 0x00242CE0  # 11 x 10 x 8B (u32 flag, u8 h0, u8 h1, u8 h2, u8 0xFF)
NUM_MOVES       = 10

NUM_BATTLES  = 10
NUM_PROFILES = 11  # 0 = Shana, 1..10 = Enemies 0..9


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


def elf_vaddr_to_file(vaddr: int, segs):
    for p_vaddr, p_off, p_filesz in segs:
        if p_vaddr <= vaddr < p_vaddr + p_filesz:
            return p_off + (vaddr - p_vaddr)
    return None


class ShanaBattleEditor(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Shana Battle Stat Editor")
        self.geometry("760x660")
        self.resizable(False, False)

        self.slps_path = ""
        self.slps_data = None
        self.segs = None
        self.current_battle = 0

        # In-memory working copies of the tables
        self.hp_meter = []     # list of [hp, meter2], len 11
        self.enemy_dmg = []    # list of [t0, t1, t2], len 11
        self.shana_dmg = []    # list of [t0, t1, t2], len 10
        self.dmg_mults = []    # 3 x 5 floats
        self.ai_matrix = []    # 11 x 4 x 3 ints (active cols 0..2)
        self.move_table = []           # 11 x 10 x [flag, h0, h1, h2]
        self.current_move_profile = 0  # 0=Shana, 1..10=Enemies 0..9

        self._build_ui()

    # ------------------------------------------
    # UI CONSTRUCTION
    # ------------------------------------------
    def _build_ui(self):
        # Top file bar
        f_top = tk.LabelFrame(self, text="Target Executable (SLPS_255.99)", padx=8, pady=6)
        f_top.pack(fill=tk.X, padx=10, pady=(8, 4))

        self.ent_slps = tk.Entry(f_top, width=62)
        self.ent_slps.pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(f_top, text="Browse...", command=self.browse_slps).pack(side=tk.LEFT, padx=2)
        tk.Button(f_top, text="Reload", command=self.reload_slps, bg="lightblue").pack(side=tk.LEFT, padx=2)
        tk.Button(
            f_top, text="Save All to SLPS", command=self.save_slps,
            bg="lightgreen", font=("Arial", 9, "bold")
        ).pack(side=tk.LEFT, padx=(6, 0))

        # Main notebook
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)

        self.tab_battle = ttk.Frame(self.nb)
        self.tab_global = ttk.Frame(self.nb)
        self.tab_overview = ttk.Frame(self.nb)

        self.nb.add(self.tab_battle, text="1. Battle & Enemy Editor")
        self.nb.add(self.tab_global, text="2. Global Damage Multipliers")
        self.nb.add(self.tab_overview, text="3. All Battles Overview")

        self._build_battle_tab()
        self._build_global_tab()
        self._build_overview_tab()

        self.tab_moves = ttk.Frame(self.nb)
        self.nb.add(self.tab_moves, text="4. Move Combos (0x242CE0)")
        self._build_moves_tab()

        self.lbl_status = tk.Label(self, text="Open SLPS_255.99 to begin.", fg="gray30", anchor="w")
        self.lbl_status.pack(fill=tk.X, padx=12, pady=(0, 8))

    def _build_battle_tab(self):
        # Battle selector bar
        f_sel = tk.Frame(self.tab_battle)
        f_sel.pack(fill=tk.X, padx=10, pady=(10, 6))

        tk.Label(f_sel, text="Select Battle / Enemy:", font=("Arial", 10, "bold")).pack(side=tk.LEFT)
        battle_labels = [f"Battle {i}  (Enemy {i} / Profile {i + 1})" for i in range(NUM_BATTLES)]
        self.cbo_battle = ttk.Combobox(f_sel, values=battle_labels, state="readonly", width=34)
        self.cbo_battle.current(0)
        self.cbo_battle.pack(side=tk.LEFT, padx=8)
        self.cbo_battle.bind("<<ComboboxSelected>>", self.on_battle_changed)

        tk.Button(f_sel, text="Apply Current Form", command=self.apply_current_ui_to_mem, bg="khaki").pack(side=tk.LEFT, padx=6)

        # Enemy Stats Frame
        f_en = tk.LabelFrame(self.tab_battle, text="Enemy Stats (Selected Battle)", padx=10, pady=8)
        f_en.pack(fill=tk.X, padx=10, pady=5)

        r0 = tk.Frame(f_en)
        r0.pack(fill=tk.X, pady=3)
        tk.Label(r0, text="Starting / Max HP (1-32767):").pack(side=tk.LEFT)
        self.ent_en_hp = tk.Entry(r0, width=9, justify="center")
        self.ent_en_hp.pack(side=tk.LEFT, padx=(6, 20))

        tk.Label(r0, text="Starting / Max Meter (0-32767):").pack(side=tk.LEFT)
        self.ent_en_m2 = tk.Entry(r0, width=9, justify="center")
        self.ent_en_m2.pack(side=tk.LEFT, padx=6)

        r1 = tk.Frame(f_en)
        r1.pack(fill=tk.X, pady=(6, 2))
        tk.Label(r1, text="Enemy Attack Base Damages (0x00242C10):", font=("Arial", 9, "bold")).pack(anchor="w")

        r2 = tk.Frame(f_en)
        r2.pack(fill=tk.X, pady=3)
        self.ent_en_dmg = []
        for idx, lbl in enumerate(["Attack Type 0:", "Attack Type 1:", "Attack Type 2:"]):
            tk.Label(r2, text=lbl).pack(side=tk.LEFT, padx=(0 if idx == 0 else 16, 4))
            e = tk.Entry(r2, width=8, justify="center")
            e.pack(side=tk.LEFT)
            self.ent_en_dmg.append(e)

        # Shana Stats Frame
        f_sh = tk.LabelFrame(self.tab_battle, text="Shana (Player) Stats", padx=10, pady=8)
        f_sh.pack(fill=tk.X, padx=10, pady=5)

        sr0 = tk.Frame(f_sh)
        sr0.pack(fill=tk.X, pady=3)
        tk.Label(sr0, text="Shana Max HP (Global, all battles):").pack(side=tk.LEFT)
        self.ent_sh_hp = tk.Entry(sr0, width=9, justify="center")
        self.ent_sh_hp.pack(side=tk.LEFT, padx=(6, 20))

        tk.Label(sr0, text="Shana Max Meter (Global):").pack(side=tk.LEFT)
        self.ent_sh_m2 = tk.Entry(sr0, width=9, justify="center")
        self.ent_sh_m2.pack(side=tk.LEFT, padx=6)

        sr1 = tk.Frame(f_sh)
        sr1.pack(fill=tk.X, pady=(6, 2))
        tk.Label(
            sr1, text="Shana Attack Base Damages for THIS Battle (0x00242C60):",
            font=("Arial", 9, "bold")
        ).pack(anchor="w")

        sr2 = tk.Frame(f_sh)
        sr2.pack(fill=tk.X, pady=3)
        self.ent_sh_dmg = []
        for idx, lbl in enumerate(["Attack Type 0:", "Attack Type 1:", "Attack Type 2:"]):
            tk.Label(sr2, text=lbl).pack(side=tk.LEFT, padx=(0 if idx == 0 else 16, 4))
            e = tk.Entry(sr2, width=8, justify="center")
            e.pack(side=tk.LEFT)
            self.ent_sh_dmg.append(e)

        # Enemy AI Matrix Frame
        f_ai = tk.LabelFrame(
            self.tab_battle,
            text="Enemy AI Trigger Weights (0x002440A0, signed 0-127; higher = more frequent)",
            padx=10, pady=8
        )
        f_ai.pack(fill=tk.X, padx=10, pady=5)

        grid = tk.Frame(f_ai)
        grid.pack(anchor="w")
        for c, hdr in enumerate(["AI State Row", "Action Col 0", "Action Col 1", "Action Col 2"]):
            tk.Label(grid, text=hdr, font=("Arial", 9, "bold")).grid(row=0, column=c, padx=10, pady=(0, 4))

        self.ent_ai = []
        for r in range(4):
            tk.Label(grid, text=f"Row {r}:").grid(row=r + 1, column=0, padx=10, pady=2, sticky="e")
            row_ents = []
            for c in range(3):
                e = tk.Entry(grid, width=8, justify="center")
                e.grid(row=r + 1, column=c + 1, padx=10, pady=2)
                row_ents.append(e)
            self.ent_ai.append(row_ents)

        tk.Label(
            f_ai,
            text="Note: Final hit damage = BaseDamage[Type] * GlobalMultiplier[Type][TargetState]. "
                 "Switching battles keeps your edits in memory until you click 'Save All to SLPS'.",
            fg="gray35", font=("Arial", 8), wraplength=690, justify="left"
        ).pack(anchor="w", pady=(8, 0))

    def _build_global_tab(self):
        f_m = tk.LabelFrame(
            self.tab_global,
            text="Global Damage Affinity Multipliers @ 0x00242CA0 (3 Attack Types x 5 Target States)",
            padx=12, pady=12
        )
        f_m.pack(fill=tk.X, padx=10, pady=10)

        grid = tk.Frame(f_m)
        grid.pack(anchor="w")

        col_headers = ["Attack Type", "State 0 (Neutral)", "State 1", "State 2", "State 3", "State 4"]
        for c, h in enumerate(col_headers):
            tk.Label(grid, text=h, font=("Arial", 9, "bold")).grid(row=0, column=c, padx=8, pady=(0, 6))

        self.ent_mults = []
        for r in range(3):
            tk.Label(grid, text=f"Attack Type {r}:").grid(row=r + 1, column=0, padx=8, pady=4, sticky="e")
            row_ents = []
            for c in range(5):
                e = tk.Entry(grid, width=9, justify="center")
                e.grid(row=r + 1, column=c + 1, padx=8, pady=4)
                row_ents.append(e)
            self.ent_mults.append(row_ents)

        tk.Label(
            f_m,
            text="These floats multiply BOTH Shana's and Enemy base damages for every hit in a combo.\n"
                 "Stock defaults: Type 0 = [1.0, 0.5, 1.0, 2.0, 0.5], "
                 "Type 1 = [1.0, 2.0, 1.5, 1.0, 0.5], Type 2 = [1.0, 0.5, 1.0, 1.5, 2.0].",
            fg="gray35", justify="left"
        ).pack(anchor="w", pady=(10, 0))

    def _build_overview_tab(self):
        cols = ("battle", "en_hp", "en_m2", "en_dmg", "sh_dmg")
        self.tree = ttk.Treeview(self.tab_overview, columns=cols, show="headings", height=14)
        self.tree.heading("battle", text="Battle / Enemy")
        self.tree.heading("en_hp",  text="Enemy HP")
        self.tree.heading("en_m2",  text="Enemy Meter")
        self.tree.heading("en_dmg", text="Enemy Dmg (T0 / T1 / T2)")
        self.tree.heading("sh_dmg", text="Shana Dmg (T0 / T1 / T2)")

        self.tree.column("battle", width=165, anchor="w")
        self.tree.column("en_hp",  width=95,  anchor="center")
        self.tree.column("en_m2",  width=95,  anchor="center")
        self.tree.column("en_dmg", width=180, anchor="center")
        self.tree.column("sh_dmg", width=180, anchor="center")

        self.tree.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        self.tree.bind("<Double-1>", self.on_overview_double_click)

        tk.Label(
            self.tab_overview,
            text="Tip: Double-click any battle row to jump straight to it in the editor tab.",
            fg="gray35"
        ).pack(anchor="w", padx=12, pady=(0, 8))

    def _build_moves_tab(self):
        f_top = tk.Frame(self.tab_moves)
        f_top.pack(fill=tk.X, padx=10, pady=(10, 6))

        tk.Label(f_top, text="Fighter Profile:", font=("Arial", 10, "bold")).pack(side=tk.LEFT)
        prof_labels = ["Profile 0 (Shana)"] + [
            f"Profile {i} (Enemy {i - 1} / Battle {i - 1})" for i in range(1, NUM_PROFILES)
        ]
        self.cbo_move_prof = ttk.Combobox(f_top, values=prof_labels, state="readonly", width=34)
        self.cbo_move_prof.current(0)
        self.cbo_move_prof.pack(side=tk.LEFT, padx=8)
        self.cbo_move_prof.bind("<<ComboboxSelected>>", self.on_move_profile_changed)

        tk.Button(f_top, text="Apply Moves", command=self.apply_moves_ui_to_mem, bg="khaki").pack(side=tk.LEFT, padx=6)

        f_grid = tk.LabelFrame(
            self.tab_moves,
            text="10 Combo Slots (8B each @ 0x00242CE0) - Active Flag & 3-Hit Attack Types (0/1/2)",
            padx=10, pady=8
        )
        f_grid.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        headers = ["Move Slot", "Active (Flag)", "Hit 1 Type", "Hit 2 Type", "Hit 3 Type", "Neutral 3-Hit Dmg"]
        for c, h in enumerate(headers):
            tk.Label(f_grid, text=h, font=("Arial", 9, "bold")).grid(row=0, column=c, padx=10, pady=(0, 6))

        self.move_rows = []
        for m in range(NUM_MOVES):
            tk.Label(f_grid, text=f"Move {m}").grid(row=m + 1, column=0, padx=10, pady=3)
            var_flag = tk.BooleanVar(value=False)
            chk = tk.Checkbutton(f_grid, variable=var_flag)
            chk.grid(row=m + 1, column=1, padx=10, pady=3)

            cbos = []
            for h_idx in range(3):
                cb = ttk.Combobox(f_grid, values=["0", "1", "2"], state="readonly", width=5, justify="center")
                cb.current(0)
                cb.grid(row=m + 1, column=2 + h_idx, padx=8, pady=3)
                cb.bind("<<ComboboxSelected>>", lambda e, row=m: self._update_move_row_preview(row))
                cbos.append(cb)

            lbl_dmg = tk.Label(f_grid, text="-", width=16, fg="navy")
            lbl_dmg.grid(row=m + 1, column=5, padx=10, pady=3)
            self.move_rows.append((var_flag, cbos, lbl_dmg))

        tk.Label(
            f_grid,
            text="Note: Stock fighters enable 4 moves (Flag=1). Neutral damage sums BaseDamage[Hit1+Hit2+Hit3] at 1.0x.\n"
                 "For Profile 0 (Shana), the preview uses the Battle currently selected on Tab 1.",
            fg="gray35", font=("Arial", 8), justify="left"
        ).grid(row=NUM_MOVES + 1, column=0, columnspan=6, sticky="w", padx=8, pady=(10, 0))

    def _get_base_dmg_for_profile(self, pid: int):
        if pid == 0:
            return self.shana_dmg[self.current_battle]
        return self.enemy_dmg[pid]

    def _update_move_row_preview(self, m: int):
        if self.slps_data is None:
            return
        pid = self.current_move_profile
        base = self._get_base_dmg_for_profile(pid)
        _, cbos, lbl_dmg = self.move_rows[m]
        hits = [int(cb.get()) for cb in cbos]
        total = base[hits[0]] + base[hits[1]] + base[hits[2]]
        lbl_dmg.config(text=f"{total}  ({base[hits[0]]}+{base[hits[1]]}+{base[hits[2]]})")

    def _populate_moves_ui(self, pid: int):
        for m in range(NUM_MOVES):
            flag, h0, h1, h2 = self.move_table[pid][m]
            var_flag, cbos, _ = self.move_rows[m]
            var_flag.set(bool(flag))
            for cb, hv in zip(cbos, (h0, h1, h2)):
                cb.set(str(hv if hv in (0, 1, 2) else 0))
            self._update_move_row_preview(m)

    def apply_moves_ui_to_mem(self, quiet: bool = False) -> bool:
        if self.slps_data is None:
            return False
        pid = self.current_move_profile
        for m in range(NUM_MOVES):
            var_flag, cbos, _ = self.move_rows[m]
            flag = 1 if var_flag.get() else 0
            hits = [int(cb.get()) for cb in cbos]
            self.move_table[pid][m] = [flag, hits[0], hits[1], hits[2]]
            self._update_move_row_preview(m)
        if not quiet:
            self.lbl_status.config(
                text=f"Applied Profile {pid} moves in memory (click 'Save All to SLPS' to write to disk).",
                fg="blue"
            )
        return True

    def on_move_profile_changed(self, event=None):
        if self.slps_data is None:
            return
        new_pid = self.cbo_move_prof.current()
        if new_pid == self.current_move_profile:
            return
        self.apply_moves_ui_to_mem(quiet=True)
        self.current_move_profile = new_pid
        self._populate_moves_ui(new_pid)

    # ------------------------------------------
    # LOAD & PARSE SLPS
    # ------------------------------------------
    def browse_slps(self):
        p = filedialog.askopenfilename(filetypes=[("PS2 Executable", "SLPS_*.* *.*")])
        if not p:
            return
        self.slps_path = p
        self.ent_slps.delete(0, tk.END)
        self.ent_slps.insert(0, p)
        self.reload_slps()

    def reload_slps(self):
        path = self.ent_slps.get().strip()
        if not path or not os.path.exists(path):
            messagebox.showerror("Error", "Select a valid SLPS_255.99 file first.")
            return
        try:
            with open(path, "rb") as f:
                data = bytearray(f.read())
            segs = parse_elf_load_segs(data)

            # Verify every table address resolves
            for name, addr in [
                ("HP/Meter", ADDR_HP_METER),
                ("Enemy Damage", ADDR_ENEMY_DMG),
                ("Shana Damage", ADDR_SHANA_DMG),
                ("Multipliers", ADDR_DMG_MULTS),
                ("AI Matrix", ADDR_AI_MATRIX),
                ("Move Table", ADDR_MOVE_TABLE),
            ]:
                if elf_vaddr_to_file(addr, segs) is None:
                    raise ValueError(f"Could not resolve {name} table at RAM 0x{addr:08X}.")

            self.slps_path = path
            self.slps_data = data
            self.segs = segs

            # Unpack all tables into memory
            foff = elf_vaddr_to_file(ADDR_HP_METER, segs)
            self.hp_meter = [
                list(struct.unpack_from("<2H", data, foff + i * 4))
                for i in range(NUM_PROFILES)
            ]

            foff = elf_vaddr_to_file(ADDR_ENEMY_DMG, segs)
            self.enemy_dmg = [
                list(struct.unpack_from("<3H", data, foff + i * 6))
                for i in range(NUM_PROFILES)
            ]

            foff = elf_vaddr_to_file(ADDR_SHANA_DMG, segs)
            self.shana_dmg = [
                list(struct.unpack_from("<3H", data, foff + i * 6))
                for i in range(NUM_BATTLES)
            ]

            foff = elf_vaddr_to_file(ADDR_DMG_MULTS, segs)
            self.dmg_mults = [
                list(struct.unpack_from("<5f", data, foff + r * 20))
                for r in range(3)
            ]

            foff = elf_vaddr_to_file(ADDR_AI_MATRIX, segs)
            self.ai_matrix = []
            for pid in range(NUM_PROFILES):
                rows = []
                for r in range(4):
                    vals = list(struct.unpack_from("<3b", data, foff + pid * 40 + r * 10))
                    rows.append(vals)
                self.ai_matrix.append(rows)

            foff = elf_vaddr_to_file(ADDR_MOVE_TABLE, segs)
            self.move_table = []
            for pid in range(NUM_PROFILES):
                moves = []
                for m in range(NUM_MOVES):
                    flag, h0, h1, h2, _ = struct.unpack_from("<I4B", data, foff + pid * 80 + m * 8)
                    moves.append([flag, h0, h1, h2])
                self.move_table.append(moves)

            self.current_battle = self.cbo_battle.current()
            self._populate_battle_ui(self.current_battle)
            self._populate_global_ui()
            self.current_move_profile = self.cbo_move_prof.current()
            self._populate_moves_ui(self.current_move_profile)
            self._refresh_overview()
            self.lbl_status.config(
                text=f"Loaded {os.path.basename(path)} ({len(data):,} bytes, {len(segs)} PT_LOAD segs).",
                fg="darkgreen"
            )
        except Exception as e:
            messagebox.showerror("Load Error", str(e))

    # ------------------------------------------
    # UI <-> MEMORY SYNC
    # ------------------------------------------
    def _set_entry(self, ent, val):
        ent.delete(0, tk.END)
        ent.insert(0, str(val))

    def _populate_battle_ui(self, bid: int):
        pid = bid + 1  # Enemy profile ID (1..10)

        self._set_entry(self.ent_en_hp, self.hp_meter[pid][0])
        self._set_entry(self.ent_en_m2, self.hp_meter[pid][1])
        for i in range(3):
            self._set_entry(self.ent_en_dmg[i], self.enemy_dmg[pid][i])

        self._set_entry(self.ent_sh_hp, self.hp_meter[0][0])
        self._set_entry(self.ent_sh_m2, self.hp_meter[0][1])
        for i in range(3):
            self._set_entry(self.ent_sh_dmg[i], self.shana_dmg[bid][i])

        for r in range(4):
            for c in range(3):
                self._set_entry(self.ent_ai[r][c], self.ai_matrix[pid][r][c])

    def _populate_global_ui(self):
        for r in range(3):
            for c in range(5):
                self._set_entry(self.ent_mults[r][c], f"{self.dmg_mults[r][c]:.3f}")

    def _parse_int(self, ent, label, lo, hi):
        try:
            val = int(ent.get().strip(), 0)
        except ValueError:
            raise ValueError(f"{label} must be an integer.")
        if not (lo <= val <= hi):
            raise ValueError(f"{label} must be between {lo} and {hi}.")
        return val

    def apply_current_ui_to_mem(self, quiet: bool = False) -> bool:
        if self.slps_data is None:
            return False
        try:
            bid = self.current_battle
            pid = bid + 1

            en_hp = self._parse_int(self.ent_en_hp, "Enemy HP", 1, 32767)
            en_m2 = self._parse_int(self.ent_en_m2, "Enemy Meter", 0, 32767)
            en_dmg = [
                self._parse_int(self.ent_en_dmg[i], f"Enemy Attack Type {i}", 0, 32767)
                for i in range(3)
            ]

            sh_hp = self._parse_int(self.ent_sh_hp, "Shana HP", 1, 32767)
            sh_m2 = self._parse_int(self.ent_sh_m2, "Shana Meter", 0, 32767)
            sh_dmg = [
                self._parse_int(self.ent_sh_dmg[i], f"Shana Attack Type {i}", 0, 32767)
                for i in range(3)
            ]

            ai_rows = []
            for r in range(4):
                row_vals = [
                    self._parse_int(self.ent_ai[r][c], f"AI Row {r} Col {c}", 0, 127)
                    for c in range(3)
                ]
                ai_rows.append(row_vals)

            mults = []
            for r in range(3):
                row_f = []
                for c in range(5):
                    try:
                        fv = float(self.ent_mults[r][c].get().strip())
                    except ValueError:
                        raise ValueError(f"Multiplier Row {r} State {c} must be a number.")
                    if fv < 0.0 or fv > 100.0:
                        raise ValueError(f"Multiplier Row {r} State {c} must be between 0.0 and 100.0.")
                    row_f.append(fv)
                mults.append(row_f)

            self.hp_meter[pid] = [en_hp, en_m2]
            self.enemy_dmg[pid] = en_dmg
            self.hp_meter[0] = [sh_hp, sh_m2]
            self.shana_dmg[bid] = sh_dmg
            self.ai_matrix[pid] = ai_rows
            self.dmg_mults = mults

            self._refresh_overview()
            self.apply_moves_ui_to_mem(quiet=True)
            for m in range(NUM_MOVES):
                self._update_move_row_preview(m)
            if not quiet:
                self.lbl_status.config(
                    text=f"Applied Battle {bid} changes in memory (click 'Save All to SLPS' to write to disk).",
                    fg="blue"
                )
            return True
        except ValueError as e:
            messagebox.showerror("Invalid Value", str(e))
            return False

    def on_battle_changed(self, event=None):
        if self.slps_data is None:
            return
        new_bid = self.cbo_battle.current()
        if new_bid == self.current_battle:
            return
        if not self.apply_current_ui_to_mem(quiet=True):
            self.cbo_battle.current(self.current_battle)
            return
        self.current_battle = new_bid
        self._populate_battle_ui(new_bid)
        self.lbl_status.config(text=f"Viewing Battle {new_bid} (Enemy {new_bid} / Profile {new_bid + 1}).", fg="gray30")

    def on_overview_double_click(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = self.tree.index(sel[0])
        if 0 <= idx < NUM_BATTLES:
            self.cbo_battle.current(idx)
            self.on_battle_changed()
            self.nb.select(self.tab_battle)

    def _refresh_overview(self):
        self.tree.delete(*self.tree.get_children())
        for bid in range(NUM_BATTLES):
            pid = bid + 1
            hp, m2 = self.hp_meter[pid]
            ed = self.enemy_dmg[pid]
            sd = self.shana_dmg[bid]
            self.tree.insert(
                "", tk.END,
                values=(
                    f"Battle {bid} (Profile {pid})",
                    hp, m2,
                    f"{ed[0]} / {ed[1]} / {ed[2]}",
                    f"{sd[0]} / {sd[1]} / {sd[2]}",
                )
            )

    # ------------------------------------------
    # WRITE BACK TO SLPS_255.99
    # ------------------------------------------
    def save_slps(self):
        if self.slps_data is None:
            messagebox.showerror("Error", "Load SLPS_255.99 first.")
            return
        if not self.apply_current_ui_to_mem(quiet=True):
            return

        try:
            # Re-read current file bytes so we never clobber edits made by Texture/ISO Studio
            with open(self.slps_path, "rb") as f:
                disk_data = bytearray(f.read())
            segs = parse_elf_load_segs(disk_data)

            bak_path = self.slps_path + ".bak"
            if not os.path.exists(bak_path):
                with open(bak_path, "wb") as bf:
                    bf.write(disk_data)

            foff = elf_vaddr_to_file(ADDR_HP_METER, segs)
            for pid in range(NUM_PROFILES):
                struct.pack_into("<2H", disk_data, foff + pid * 4, self.hp_meter[pid][0], self.hp_meter[pid][1])

            foff = elf_vaddr_to_file(ADDR_ENEMY_DMG, segs)
            for pid in range(NUM_PROFILES):
                struct.pack_into("<3H", disk_data, foff + pid * 6, *self.enemy_dmg[pid])

            foff = elf_vaddr_to_file(ADDR_SHANA_DMG, segs)
            for bid in range(NUM_BATTLES):
                struct.pack_into("<3H", disk_data, foff + bid * 6, *self.shana_dmg[bid])

            foff = elf_vaddr_to_file(ADDR_DMG_MULTS, segs)
            for r in range(3):
                struct.pack_into("<5f", disk_data, foff + r * 20, *self.dmg_mults[r])

            foff = elf_vaddr_to_file(ADDR_AI_MATRIX, segs)
            for pid in range(NUM_PROFILES):
                for r in range(4):
                    struct.pack_into("<3b", disk_data, foff + pid * 40 + r * 10, *self.ai_matrix[pid][r])

            foff = elf_vaddr_to_file(ADDR_MOVE_TABLE, segs)
            for pid in range(NUM_PROFILES):
                for m in range(NUM_MOVES):
                    flag, h0, h1, h2 = self.move_table[pid][m]
                    struct.pack_into(
                        "<I4B", disk_data, foff + pid * 80 + m * 8,
                        flag, h0, h1, h2, 0xFF
                    )

            with open(self.slps_path, "wb") as f:
                f.write(disk_data)

            self.slps_data = disk_data
            self.segs = segs
            self.lbl_status.config(text=f"Saved all battle stats to {os.path.basename(self.slps_path)}.", fg="darkgreen")
            messagebox.showinfo("Saved", f"Battle stats successfully patched into:\n{self.slps_path}")
        except Exception as e:
            messagebox.showerror("Save Error", str(e))


if __name__ == "__main__":
    app = ShanaBattleEditor()
    app.mainloop()