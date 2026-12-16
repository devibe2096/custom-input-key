"""Custom Input Key - キーリマップ & マクロ設定GUI"""
import copy
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import autostart
import version
import popup as messagebox  # 音なし・ウィンドウ中央のポップアップ

import pystray
from PIL import Image, ImageTk
from pynput import keyboard

from engine import NAMES, Engine
from functions import CHOICE_OF, CHOICES, FUNCTIONS
from keytables import ALL_KEYS, MOD_ALIASES, parse_combo

CONFIG_PATH = Path(__file__).with_name("config.json")
ICON_PATH = Path(__file__).with_name("app_icon.ico")
DEFAULT = {
    "remaps": {
        "caps_lock": "ctrl_l",
        "win+alt+tab": "func:next_tab",
    },
    "macros": [
        {"hotkey": "ctrl+alt+m", "actions": [
            {"type": "text", "value": "よろしくお願いします。"},
            {"type": "key", "value": "enter"}]},
    ],
}
HELP = ("1行に1アクション:\n  text: 入力する文字    key: enter    combo: ctrl+c\n"
        "  wait: 0.5 (秒)    func: 機能 (下で選んで挿入)\n"
        "  app: 呼び出すアプリ    terminal: ターミナルで実行するコマンド")


ACTION_KINDS = ("text", "key", "combo", "wait", "func", "open", "app", "terminal")
MAX_WAIT = 60.0
MAX_LOG_LINES = 300


def check_wait(value):
    try:
        sec = float(value)
    except ValueError:
        raise ValueError(f"wait は秒数で指定してください: {value}") from None
    if not 0 <= sec <= MAX_WAIT:
        raise ValueError(f"wait は 0〜{MAX_WAIT:g} 秒で指定してください: {value}")


def load_config():
    """(設定, 警告メッセージ)。壊れた設定ファイルは退避して初期設定で起動する。"""
    if not CONFIG_PATH.exists():
        return copy.deepcopy(DEFAULT), ""
    try:
        return validate_config(json.loads(CONFIG_PATH.read_text(encoding="utf-8"))), ""
    except (OSError, ValueError, TypeError, AttributeError) as e:
        backup = CONFIG_PATH.with_name("config.broken.json")
        try:
            os.replace(CONFIG_PATH, backup)
            moved = f"元のファイルは {backup.name} に退避しました。"
        except OSError:
            moved = ""
        return copy.deepcopy(DEFAULT), f"[警告] 設定ファイルを読み込めないため初期設定で起動しました。{moved} ({e})"


def write_config(data):
    """書きかけで壊れないよう、別名で書いてから置き換える。"""
    tmp = CONFIG_PATH.with_name("config.json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def combo_key(text):
    """表記違い(大文字小文字、win/cmd、ctrl_l/ctrl)を同じものとして比べるためのキー"""
    return parse_combo(text)


def actions_to_text(actions):
    return "\n".join(
        f"{a['type']}: {display_combo(a.get('value', '')) if a['type'] in ('key', 'combo') else a.get('value', '')}"
        for a in actions
    )


def display_combo(combo):
    """内部名 cmd を、Windows上では一般的な win 表記で表示する。"""
    if sys.platform != "win32" or not isinstance(combo, str):
        return combo
    return "+".join("win" if p.strip().lower() == "cmd" else p for p in combo.split("+"))


def text_to_actions(text):
    acts = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        kind, sep, val = line.partition(":")
        kind = kind.strip().lower()
        if not sep or kind not in ACTION_KINDS:
            raise ValueError(f"{n}行目の形式が不正です: {line}\n"
                             f"「種類: 内容」の形で書いてください (種類: {', '.join(ACTION_KINDS)})")
        val = val[1:] if val.startswith(" ") else val
        try:
            if kind in ("key", "combo"):
                parse_combo(val)
            elif kind == "wait":
                check_wait(val)
        except ValueError as e:
            raise ValueError(f"{n}行目: {e}") from None
        if kind == "func":
            val = val.strip()
            if val not in FUNCTIONS:
                raise ValueError(f"{n}行目: 不明な機能 {val}")
        elif kind in ("open", "app") and not val.strip():
            raise ValueError(f"{n}行目: {kind} の内容が空です")
        acts.append({"type": kind, "value": val})
    return acts


def validate_config(data):
    """読み込んだ設定データの形式とキー／アクションを検証する。"""
    if not isinstance(data, dict):
        raise ValueError("設定データのルートはオブジェクトである必要があります")
    remaps = data.get("remaps", {})
    macros = data.get("macros", [])
    if not isinstance(remaps, dict) or not isinstance(macros, list):
        raise ValueError("remaps はオブジェクト、macros は配列である必要があります")
    for src, dst in remaps.items():
        if not isinstance(src, str) or not isinstance(dst, str):
            raise ValueError("キー変更のキーと値は文字列である必要があります")
        parse_combo(src)
        if dst.startswith("func:"):
            if dst[5:] not in FUNCTIONS:
                raise ValueError(f"不明な機能: {dst[5:]}")
        else:
            parse_combo(dst)
    for index, macro in enumerate(macros, 1):
        if not isinstance(macro, dict) or not isinstance(macro.get("actions"), list):
            raise ValueError(f"マクロ {index} の形式が不正です")
        parse_combo(str(macro.get("hotkey", "")))
        for action in macro["actions"]:
            if not isinstance(action, dict) or "type" not in action:
                raise ValueError(f"マクロ {index} のアクション形式が不正です")
            kind = str(action["type"]).lower()
            value = str(action.get("value", ""))
            if kind not in ACTION_KINDS:
                raise ValueError(f"マクロ {index}: 不明なアクション {kind}")
            if kind in ("key", "combo"):
                parse_combo(value)
            elif kind == "wait":
                check_wait(value)
            elif kind == "func" and value.strip() not in FUNCTIONS:
                raise ValueError(f"マクロ {index}: 不明な機能 {value}")
    return {"remaps": remaps, "macros": macros}


def key_name(key):
    """pynputのキー -> keytablesのキー名"""
    vk = getattr(getattr(key, "value", key), "vk", None)
    name = NAMES.get(vk)
    if name:
        return name
    ch = getattr(key, "char", None)
    return ch.lower() if ch else None


class KeyCapture:
    """実際にキーを押させて判定する。最初のキーが離された時点で確定。
    on_done(押した順のキー名リスト) を呼ぶ(タイムアウト時は空リスト)。"""

    def __init__(self, on_done, timeout=5.0):
        self.keys, self.on_done, self.done = [], on_done, False
        self.lock = threading.Lock()
        self.listener = keyboard.Listener(on_press=self._press, on_release=self._release, suppress=True)
        self.listener.start()
        self.timer = threading.Timer(timeout, self._finish)
        self.timer.daemon = True  # アプリ終了を待たせない
        self.timer.start()

    def cancel(self):
        """結果を返さずに終了する(アプリ終了時)"""
        self.on_done = lambda keys: None
        self._finish()

    def _press(self, key):
        name = key_name(key)
        if name and name not in self.keys:
            self.keys.append(name)

    def _release(self, key):
        if self.keys:
            self._finish()

    def _finish(self):
        with self.lock:  # キーの離しとタイムアウトが同時に来ても1回だけ
            if self.done:
                return
            self.done = True
        self.timer.cancel()
        self.listener.stop()
        self.on_done(list(self.keys))


def keys_to_hotkey(keys):
    """押した順のキー -> 'ctrl+space+j' 形式(修飾キーを先頭に)"""
    if not keys:
        return ""
    *pre, last = keys
    mods = [MOD_ALIASES[k] for k in pre if k in MOD_ALIASES]
    others = [k for k in pre if k not in MOD_ALIASES]
    return display_combo("+".join(dict.fromkeys(mods + others + [MOD_ALIASES.get(last, last)])))


class Table(ttk.Frame):
    """全セルに区切り線のある表。クリックで行を選択。"""
    LINE, SEL = "#b0b0b0", "#cce4ff"

    def __init__(self, parent, headings):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, bg="white", highlightthickness=1, highlightbackground=self.LINE)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=self.LINE)  # 背景色が線として見える
        win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self._update_scroll())
        self.canvas.bind("<Configure>", lambda e: (self.canvas.itemconfigure(win, width=e.width),
                                                   self._update_scroll()))
        for w in (self.canvas, self.inner):
            w.bind("<MouseWheel>", self._wheel)
        for c in range(len(headings)):
            self.inner.columnconfigure(c, weight=1, uniform="col")
        for c, h in enumerate(headings):
            tk.Label(self.inner, text=h, bg="#e8e8e8", anchor="center", pady=3
                     ).grid(row=0, column=c, sticky="nsew", padx=(1, 1), pady=(1, 1))
        self.rows, self.selected = [], None
        self.on_select = None
        self.on_add = None
        self.ncols = len(headings)
        self.plus = tk.Label(self.inner, text="＋", bg="white", fg="#2e7dd7",
                             font=("", 12, "bold"), cursor="hand2", pady=1)
        self.plus.bind("<Button-1>", lambda e: self.on_add and self.on_add())
        self.plus.bind("<Enter>", lambda e: self.plus.config(bg="#eef5ff"))
        self.plus.bind("<Leave>", lambda e: self.plus.config(bg="white"))
        self.plus.bind("<MouseWheel>", self._wheel)

    def insert(self, values):
        cells = []
        for c, v in enumerate(values):
            lb = tk.Label(self.inner, text=v, bg="white", anchor="w", padx=6, pady=3)
            lb.bind("<Button-1>", lambda e, r=len(self.rows): self.select(r))
            cells.append(lb)
        self.rows.append([list(values), cells])
        self._layout()

    def _update_scroll(self):
        h = max(self.inner.winfo_reqheight(), self.canvas.winfo_height())
        self.canvas.configure(scrollregion=(0, 0, self.canvas.winfo_width(), h))
        if self.inner.winfo_reqheight() <= self.canvas.winfo_height():
            self.canvas.yview_moveto(0)  # 全部見えているときは常に先頭から表示

    def _wheel(self, e):
        if self.inner.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def _layout(self):
        for r, (_, cells) in enumerate(self.rows, 1):
            for c, lb in enumerate(cells):
                lb.grid(row=r, column=c, sticky="nsew", padx=(1, 1), pady=(0, 1))
                lb.bind("<Button-1>", lambda e, i=r - 1: self.select(i))
                lb.bind("<MouseWheel>", self._wheel)
                lb.config(bg=self.SEL if r - 1 == self.selected else "white")
        self.plus.grid(row=len(self.rows) + 1, column=0, columnspan=self.ncols,
                       sticky="nsew", padx=(1, 1), pady=(0, 1))

    def select(self, i):
        self.selected = i
        self._layout()
        if self.on_select:
            self.on_select(i, self.rows[i][0])
        self.update_idletasks()
        self._see(i)

    def _see(self, i):
        """選んだ行が見える位置までスクロールする"""
        total = self.inner.winfo_reqheight()
        view = self.canvas.winfo_height()
        if total <= view or not self.rows[i][1]:
            return
        cell = self.rows[i][1][0]
        top, bottom = cell.winfo_y(), cell.winfo_y() + cell.winfo_height()
        first = self.canvas.canvasy(0)
        if top < first:
            self.canvas.yview_moveto(top / total)
        elif bottom > first + view:
            self.canvas.yview_moveto((bottom - view) / total)

    def move_selection(self, step):
        if not self.rows:
            return
        i = 0 if self.selected is None else min(max(self.selected + step, 0), len(self.rows) - 1)
        self.select(i)

    def clear(self):
        for _, cells in self.rows:
            for lb in cells:
                lb.destroy()
        self.rows, self.selected = [], None
        self._layout()

    def update_row(self, i, values):
        self.rows[i][0] = list(values)
        for lb, v in zip(self.rows[i][1], values):
            lb.config(text=v)

    def values(self):
        return [v for v, _ in self.rows]

    def delete(self, i):
        for lb in self.rows.pop(i)[1]:
            lb.destroy()
        self.selected = None
        self._layout()

    def delete_selected(self):
        if self.selected is not None:
            self.delete(self.selected)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.updated, self.commit = version.last_updated()
        self.title(f"Custom Input Key  v{version.VERSION}")
        # 高DPIでは文字が大きくなるので、ウィンドウの大きさも同じ倍率にする
        self.ui_scale = max(1.0, self.winfo_fpixels("1i") / 96)
        self.geometry(f"{self.px(660)}x{self.px(580)}")
        self.minsize(self.px(600), self.px(480))
        self._ui_queue = queue.SimpleQueue()  # 別スレッドから画面を触るための受け渡し
        self._pending_logs = []
        self._capture = None
        self._closing = False
        self.icon_image = Image.open(ICON_PATH)
        self._tk_icon = ImageTk.PhotoImage(self.icon_image.resize((64, 64)))
        self.iconphoto(True, self._tk_icon)
        if sys.platform == "win32":
            self.iconbitmap(default=str(ICON_PATH))
        self.config_data, config_warning = load_config()
        self.engine = Engine(self.config_data, log=self.log)

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        self.run_btn = tk.Button(top, width=6, relief="flat", font=("", 10, "bold"),
                                 fg="white", command=self.toggle)
        self.run_btn.pack(side="left")
        self._show_switch(False)
        self.save_btn = ttk.Button(top, text="保存して反映", command=self.save)
        self.save_btn.pack(side="left", padx=6)
        data_button = ttk.Menubutton(top, text="設定データ")
        data_menu = tk.Menu(data_button, tearoff=False)
        data_menu.add_command(label="ファイルへ書き出す", command=self.export_config)
        data_menu.add_command(label="ファイルから読み込む", command=self.import_config)
        data_button.configure(menu=data_menu)
        data_button.pack(side="left")
        self.autostart_var = tk.BooleanVar(value=autostart.is_enabled())
        ttk.Checkbutton(top, text="PC起動時に自動起動", variable=self.autostart_var,
                        command=self.toggle_autostart).pack(side="right")
        ver = ttk.Label(top, text=f"v{version.VERSION}  (更新 {self.updated})",
                        foreground="gray", cursor="hand2")
        ver.pack(side="right", padx=10)
        ver.bind("<Button-1>", lambda e: self.show_about())

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=8)
        nb.add(self._remap_tab(nb), text="キー変更")
        nb.add(self._macro_tab(nb), text="マクロ")

        self.status_var = tk.StringVar()
        self.status = ttk.Label(self, textvariable=self.status_var, anchor="w")
        self.status.pack(fill="x", padx=10, pady=(6, 0))
        log_frame = ttk.Frame(self)
        log_frame.pack(fill="x", padx=8, pady=(4, 8))
        self.logbox = tk.Text(log_frame, height=5, state="disabled", wrap="word")
        log_bar = ttk.Scrollbar(log_frame, orient="vertical", command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=log_bar.set)
        log_bar.pack(side="right", fill="y")
        self.logbox.pack(side="left", fill="x", expand=True)
        self.logbox.tag_configure("warn", foreground="#b3261e")
        self.logbox.tag_configure("time", foreground="#808080")
        self.protocol("WM_DELETE_WINDOW", self.hide)  # ×ボタンではトレイに隠れるだけ
        self.bind_all("<Control-s>", lambda e: self.save())
        self._set_dirty(False)
        self._sync_remap_inputs()
        self.after(50, self._poll_ui)
        if config_warning:
            self.log(config_warning)
        if sys.platform == "darwin":
            self.log("macOS: システム設定 > プライバシーとセキュリティ > アクセシビリティ と 入力監視 でこのアプリ(ターミナル/Python)を許可してください")

    # ---------- キー変更タブ ----------
    def _remap_tab(self, parent):
        f = ttk.Frame(parent, padding=8)
        self.remap_tree = Table(f, ["押したキー", "→ 置き換え後"])
        self.remap_tree.pack(fill="both", expand=True)
        for s, d in self.config_data.get("remaps", {}).items():
            self.remap_tree.insert((display_combo(s), CHOICE_OF.get(d, display_combo(d))))
        row = ttk.Frame(f)
        row.pack(fill="x", pady=6)
        self.src_var, self.dst_var = tk.StringVar(), tk.StringVar()
        self.src_cb = ttk.Combobox(row, values=ALL_KEYS, width=14, textvariable=self.src_var)
        self.dst_cb = ttk.Combobox(row, values=list(CHOICES) + ALL_KEYS, width=24, textvariable=self.dst_var)
        self._loading = False
        for v in (self.src_var, self.dst_var):
            v.trace_add("write", lambda *_: self._edit_selected())
        self.src_cb.pack(side="left")
        self.src_cap = ttk.Button(row, text="⌨", width=3,
                                  command=lambda: self.capture_combo(self.src_cb.set))
        self.src_cap.pack(side="left")
        ttk.Label(row, text="→").pack(side="left", padx=4)
        self.dst_cb.pack(side="left")
        self.dst_cap = ttk.Button(row, text="⌨", width=3,
                                  command=lambda: self.capture_combo(self.dst_cb.set))
        self.dst_cap.pack(side="left")
        self.remap_del = ttk.Button(row, text="選択を削除", command=self.del_remap)
        self.remap_del.pack(side="left", padx=(6, 0))
        ttk.Button(row, text="行を追加", command=self._add_empty_row).pack(side="right")
        self.remap_tree.on_select = self._load_remap  # 行クリックで入力欄に読み込み
        self.remap_tree.on_add = self._add_empty_row
        self.remap_hint = ttk.Label(f, foreground="gray")
        self.remap_hint.pack(anchor="w")
        for w in (self.src_cb, self.dst_cb):
            w.bind("<Up>", lambda e: self._move_remap(-1))
            w.bind("<Down>", lambda e: self._move_remap(1))
        return f

    def _move_remap(self, step):
        self.remap_tree.move_selection(step)
        return "break"  # コンボボックスの値が矢印キーで変わらないように

    def _sync_remap_inputs(self):
        """行を選んでいない間は入力欄を使えなくして、何をすればよいかを示す"""
        on = self.remap_tree.selected is not None
        for w in (self.src_cb, self.dst_cb):
            w.config(state="normal" if on else "disabled")
        for w in (self.src_cap, self.dst_cap, self.remap_del):
            w.config(state="normal" if on else "disabled")
        if on:
            hint = "下の欄で編集すると行にそのまま反映されます。終わったら「保存して反映」 (Ctrl+S)"
        elif self.remap_tree.rows:
            hint = "編集する行をクリックして選ぶか、「行を追加」で新しい行を作ってください"
        else:
            hint = "まだキー変更がありません。「行を追加」で作成してください"
        self.remap_hint.config(text=hint)

    def _load_remap(self, i, values):
        self._loading = True
        self.src_var.set(values[0])
        self.dst_var.set(values[1])
        self._loading = False
        self._sync_remap_inputs()

    def _edit_selected(self):
        i = self.remap_tree.selected
        if not self._loading and i is not None:
            new = [self.src_var.get().strip(), self.dst_var.get().strip()]
            if new != self.remap_tree.rows[i][0]:
                self.remap_tree.update_row(i, new)
                self._set_dirty(True)

    def del_remap(self):
        i = self.remap_tree.selected
        if i is None:
            messagebox.showinfo("削除", "削除する行をクリックして選んでください")
            return
        src, dst = self.remap_tree.values()[i]
        if messagebox.askyesno("削除の確認", f"この行を削除しますか？\n\n{src or '(空)'} → {dst or '(空)'}",
                               icon="warning"):
            self.remap_tree.delete(i)
            self._clear_remap_inputs()
            self._set_dirty(True)

    def _clear_remap_inputs(self):
        self._loading = True
        self.src_var.set("")
        self.dst_var.set("")
        self._loading = False
        self._sync_remap_inputs()

    def _add_empty_row(self):
        for i, (src, dst) in enumerate(self.remap_tree.values()):
            if not src and not dst:
                break  # 空の行がすでにあれば、増やさずそこを使う
        else:
            self.remap_tree.insert(("", ""))
            i = len(self.remap_tree.rows) - 1
        self.remap_tree.select(i)
        self.src_cb.focus_set()

    # ---------- マクロタブ ----------
    def _macro_tab(self, parent):
        f = ttk.Frame(parent, padding=8)
        left = ttk.Frame(f)
        left.pack(side="left", fill="y")
        list_frame = ttk.Frame(left)
        list_frame.pack(fill="y", expand=True)
        self.macro_list = tk.Listbox(list_frame, width=26, exportselection=False, activestyle="none")
        list_bar = ttk.Scrollbar(list_frame, orient="vertical", command=self.macro_list.yview)
        self.macro_list.configure(yscrollcommand=list_bar.set)
        list_bar.pack(side="right", fill="y")
        self.macro_list.pack(side="left", fill="y", expand=True)
        self.macro_list.bind("<<ListboxSelect>>", self.show_macro)
        self.macro_list.bind("<Delete>", lambda e: self.del_macro())
        ttk.Button(left, text="新規", command=self.new_macro).pack(fill="x", pady=(4, 0))
        ttk.Button(left, text="削除", command=self.del_macro).pack(fill="x")

        right = ttk.Frame(f)
        right.pack(side="left", fill="both", expand=True, padx=8)
        ttk.Label(right, text="ホットキー (例: ctrl+alt+m / space+j = スペース押しながらJ)").pack(anchor="w")
        hk_row = ttk.Frame(right)
        hk_row.pack(fill="x")
        self.hotkey_entry = ttk.Entry(hk_row)
        self.hotkey_entry.pack(side="left", fill="x", expand=True)
        ttk.Button(hk_row, text="⌨ キーを押して設定", command=self.capture_hotkey).pack(side="left", padx=4)
        ttk.Label(right, text=HELP, foreground="gray").pack(anchor="w", pady=4)
        self.actions_text = tk.Text(right, height=8, undo=True)
        self.actions_text.pack(fill="both", expand=True)
        self.actions_text.bind("<<Modified>>", self._on_macro_text)
        self.hotkey_entry.bind("<KeyRelease>", lambda e: self._check_macro_edit())
        self.hotkey_entry.bind("<Return>", lambda e: self.commit_macro())
        self._macro_shown = ("", "")  # 欄に読み込んだ時点の内容(編集したかどうかの判定用)
        ins = ttk.Frame(right)
        ins.pack(fill="x", pady=(4, 0))
        self.func_cb = ttk.Combobox(ins, values=list(CHOICES), state="readonly", width=28)
        self.func_cb.pack(side="left")
        ttk.Button(ins, text="機能を挿入", command=self.insert_func).pack(side="left", padx=4)
        ins_tools = ttk.Frame(right)
        ins_tools.pack(fill="x", pady=(4, 0))
        ttk.Button(ins_tools, text="⌨ キーを挿入", command=lambda: self.capture_combo(
            lambda c: self._insert_line(f"combo: {c}"))).pack(side="left")
        ttk.Button(ins_tools, text="アプリを選択", command=self.insert_app).pack(side="left", padx=4)
        ttk.Button(ins_tools, text="ターミナル", command=self.insert_terminal).pack(side="left")
        bottom = ttk.Frame(right)
        bottom.pack(fill="x", pady=4)
        ttk.Button(bottom, text="このマクロを確定", command=self.commit_macro).pack(side="right")
        ttk.Label(bottom, text="「保存して反映」でも編集中の内容は確定されます",
                  foreground="gray").pack(side="left")

        self.macros = list(self.config_data.get("macros", []))
        self.macro_index = None  # 欄に表示しているマクロ(新規作成中は None)
        self.refresh_macros()
        return f

    @staticmethod
    def _macro_label(m):
        """一覧の表示: ホットキー + 最初のアクション"""
        first = next((str(a.get("value", "")) for a in m.get("actions", [])), "")
        first = " ".join(first.split())
        if len(first) > 14:
            first = first[:13] + "…"
        return display_combo(m["hotkey"]) + (f"   {first}" if first else "")

    def refresh_macros(self, select=None):
        self.macro_list.delete(0, "end")
        for m in self.macros:
            self.macro_list.insert("end", self._macro_label(m))
        if select is not None and 0 <= select < len(self.macros):
            self.macro_list.selection_set(select)
            self.macro_list.see(select)

    def _macro_edit(self):
        return self.hotkey_entry.get().strip(), self.actions_text.get("1.0", "end").rstrip()

    def _macro_edited(self):
        return self._macro_edit() != self._macro_shown

    def _on_macro_text(self, _=None):
        self.actions_text.edit_modified(False)
        self._check_macro_edit()

    def _check_macro_edit(self):
        if self._macro_edited():
            self._set_dirty(True)

    def _fill_macro(self, hotkey, actions):
        self.hotkey_entry.delete(0, "end")
        self.hotkey_entry.insert(0, hotkey)
        self.actions_text.delete("1.0", "end")
        self.actions_text.insert("1.0", actions)
        self.actions_text.edit_reset()  # 元に戻す(Ctrl+Z)で別のマクロの内容に戻らないように
        self._macro_shown = self._macro_edit()

    def _keep_macro_edit(self):
        """別のマクロへ移る前に、編集中の内容をどうするか確かめる。False なら移動を取りやめる。"""
        if not self._macro_edited():
            return True
        if messagebox.askyesno("編集中のマクロ", "編集中の内容を確定しますか？\n\n「いいえ」を選ぶと編集内容は破棄されます。"):
            return self.commit_macro()
        return True

    def show_macro(self, _=None):
        sel = self.macro_list.curselection()
        if not sel or sel[0] == self.macro_index:
            return
        target = sel[0]
        if not self._keep_macro_edit():
            self.refresh_macros(select=self.macro_index)  # 元の選択に戻す
            return
        self.macro_index = target
        self.refresh_macros(select=target)
        m = self.macros[target]
        self._fill_macro(display_combo(m["hotkey"]), actions_to_text(m["actions"]))

    def new_macro(self, ask=True):
        if ask and not self._keep_macro_edit():
            return
        self.macro_index = None
        self.refresh_macros()
        self._fill_macro("", "")
        self.hotkey_entry.focus_set()

    def del_macro(self):
        sel = self.macro_list.curselection()
        if not sel:
            messagebox.showinfo("削除", "削除するマクロを一覧から選んでください")
            return
        if messagebox.askyesno("削除の確認", f"マクロ「{self.macros[sel[0]]['hotkey']}」を削除しますか？",
                               icon="warning"):
            del self.macros[sel[0]]
            self.new_macro(ask=False)
            self._set_dirty(True)

    def commit_macro(self):
        """入力欄の内容を一覧へ反映する。成功したら True。"""
        try:
            hk = self.hotkey_entry.get().strip()
            if not hk:
                raise ValueError("ホットキーを入力してください")
            key = combo_key(hk)
            acts = text_to_actions(self.actions_text.get("1.0", "end"))
            if not acts:
                raise ValueError("アクションを1行以上入力してください")
            for i, other in enumerate(self.macros):
                if i != self.macro_index and combo_key(other["hotkey"]) == key:
                    raise ValueError(f"ホットキー {hk} は別のマクロですでに使われています")
        except ValueError as e:
            messagebox.showerror("エラー", str(e))
            return False
        m = {"hotkey": hk, "actions": acts}
        if self.macro_index is not None:
            self.macros[self.macro_index] = m
        else:
            self.macros.append(m)
            self.macro_index = len(self.macros) - 1
        self.refresh_macros(select=self.macro_index)
        self._fill_macro(display_combo(hk), actions_to_text(acts))
        self._set_dirty(True)
        self.log(f"マクロ確定: {hk} (「保存して反映」で有効になります)")
        return True

    # ---------- キー入力で判定 ----------
    CAPTURE_SECONDS = 5

    def _start_capture(self, apply):
        if self._capture:
            return  # 判定中にもう一度押されても二重に始めない
        was_running = bool(self.engine.listener)
        self.engine.stop()  # 設定中はリマップ/マクロを止める
        deadline = time.monotonic() + self.CAPTURE_SECONDS

        def tick():
            if not self._capture:
                return
            left = max(0, round(deadline - time.monotonic()))
            self._set_status(f"キーを押してください… あと {left} 秒 (この間キー入力は他のアプリに届きません)", "#b3261e")
            self.after(250, tick)

        def done(keys):
            def ui():
                self._capture = None
                try:
                    if keys:
                        apply(keys)
                        self._set_status(f"判定: {' + '.join(keys)}")
                        self._set_dirty(True)
                    else:
                        self._set_status("キー入力がありませんでした")
                finally:
                    if was_running and not self._closing:
                        self.engine.start()
            self.call_ui(ui)

        self._capture = KeyCapture(done, timeout=self.CAPTURE_SECONDS)
        tick()

    def capture_combo(self, setter):
        self._start_capture(lambda keys: setter(keys_to_hotkey(keys)))

    def _insert_line(self, line):
        body = self.actions_text.get("1.0", "end").rstrip()
        self.actions_text.delete("1.0", "end")
        self.actions_text.insert("1.0", (body + "\n" if body else "") + line)
        self.actions_text.see("end")

    def insert_func(self):
        choice = self.func_cb.get()
        if choice:
            self._insert_line(f"func: {CHOICES[choice][5:]}")

    def insert_app(self):
        path = filedialog.askopenfilename(
            parent=self,
            title="切り替えるアプリを選択",
            filetypes=[("アプリケーション", "*.exe"), ("すべてのファイル", "*.*")],
        )
        if path:
            self._insert_line(f"app: {path}")

    def insert_terminal(self):
        command = messagebox.askstring(
            "ターミナル", "実行するコマンドを入力してください。\n空欄ならターミナルだけを開きます。",
            parent=self,
        )
        if command is not None:
            self._insert_line(f"terminal: {command}")

    def capture_hotkey(self):
        def apply(keys):
            self.hotkey_entry.delete(0, "end")
            self.hotkey_entry.insert(0, keys_to_hotkey(keys))
        self._start_capture(apply)

    # ---------- 共通 ----------
    def _config_from_ui(self):
        remaps = {}
        used = {combo_key(m["hotkey"]): f"マクロ {m['hotkey']}" for m in self.macros}
        for n, (src, dst) in enumerate(self.remap_tree.values(), 1):
            src, dst = str(src).strip(), CHOICES.get(str(dst), str(dst).strip())
            if not src and not dst:
                continue  # 空行は無視
            try:
                if not src:
                    raise ValueError("押したキーが空です")
                if not dst:
                    raise ValueError("置き換え後が空です")
                key = combo_key(src)
                if dst.startswith("func:"):
                    if dst[5:] not in FUNCTIONS:
                        raise ValueError(f"不明な機能: {dst[5:]}")
                else:
                    parse_combo(dst)
                if key in used:
                    raise ValueError(f"{src} は {used[key]} と重複しています")
            except ValueError as e:
                raise ValueError(f"キー変更 {n}行目: {e}") from e
            used[key] = f"キー変更 {n}行目"
            remaps[src] = dst
        return validate_config({"remaps": remaps, "macros": self.macros})

    def save(self):
        # マクロ欄に編集中の内容があれば、先に一覧へ確定する(確定し忘れで消えないように)
        if self._macro_edited() and not self.commit_macro():
            return
        try:
            data = self._config_from_ui()
            write_config(data)
        except ValueError as e:
            messagebox.showerror("エラー", str(e))
            return
        except OSError as e:
            messagebox.showerror("保存エラー", f"設定ファイルを保存できませんでした。\n\n{e}")
            return
        self.config_data = data
        self.engine.load(data)
        self._set_dirty(False)
        self.log("保存・反映しました")

    def _set_dirty(self, dirty):
        """未保存の変更があることをタイトルとボタンで示す"""
        self.dirty = dirty
        self.title(f"{'* ' if dirty else ''}Custom Input Key  v{version.VERSION}")
        self.save_btn.config(text="保存して反映 *" if dirty else "保存して反映")

    def _set_status(self, text, color=""):
        self.status_var.set(text)
        self.status.config(foreground=color)

    def export_config(self):
        try:
            data = self._config_from_ui()
        except ValueError as e:
            messagebox.showerror("書き出しエラー", str(e))
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="設定データを書き出す", defaultextension=".json",
            filetypes=[("JSON設定ファイル", "*.json"), ("すべてのファイル", "*.*")],
            initialfile="custom-input-key-settings.json",
        )
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            messagebox.showerror("書き出しエラー", str(e))
            return
        self.log(f"設定データを書き出しました: {path}")

    def import_config(self):
        path = filedialog.askopenfilename(
            parent=self, title="設定データを読み込む",
            filetypes=[("JSON設定ファイル", "*.json"), ("すべてのファイル", "*.*")],
        )
        if not path:
            return
        try:
            data = validate_config(json.loads(Path(path).read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, ValueError, TypeError, KeyError) as e:
            messagebox.showerror("読み込みエラー", f"設定ファイルを読み込めませんでした。\n\n{e}")
            return
        if not messagebox.askyesno("設定データの読み込み",
                                   "現在の設定を読み込んだ内容で置き換えますか？\n\n"
                                   "いまの設定は config.backup.json に残します。", icon="warning"):
            return
        try:
            if CONFIG_PATH.exists():
                CONFIG_PATH.with_name("config.backup.json").write_bytes(CONFIG_PATH.read_bytes())
            write_config(data)
        except OSError as e:
            messagebox.showerror("読み込みエラー", f"設定ファイルを保存できませんでした。\n\n{e}")
            return
        self.remap_tree.clear()
        for src, dst in data["remaps"].items():
            self.remap_tree.insert((display_combo(src), CHOICE_OF.get(dst, display_combo(dst))))
        self._clear_remap_inputs()
        self.macros = list(data["macros"])
        self.new_macro(ask=False)
        self.config_data = data
        self.engine.load(data)
        self._set_dirty(False)
        self.log(f"設定データを読み込み、反映しました: {path}")

    def toggle_autostart(self):
        on = self.autostart_var.get()
        try:
            autostart.set_enabled(on)
            self.log("PC起動時の自動起動: " + ("ON" if on else "OFF"))
        except OSError as e:
            self.autostart_var.set(autostart.is_enabled())
            messagebox.showerror("エラー", f"自動起動の設定に失敗しました: {e}")

    def _show_switch(self, on):
        color = "#2e9e4f" if on else "#9a9a9a"
        self.run_btn.config(text="ON" if on else "OFF", bg=color, activebackground=color,
                            activeforeground="white")

    def toggle(self):
        if self.engine.listener:
            self.engine.stop()
            self.log("停止中")
        else:
            self.engine.start()
            self.log("動作中")
        self._show_switch(bool(self.engine.listener))
        if getattr(self, "tray", None):
            self.tray.update_menu()

    def toggle_mic(self):
        """トレイからマイクへのアクセスを切り替える(キー割り当ては engine 側がログを出す)"""
        try:
            muted = self.engine.toggle_mic_access()
        except Exception as e:
            self.log(f"[エラー] マイクへのアクセス: {e}")
            return
        self.log("マイクへのアクセス: " + ("OFF (マイク停止中)" if muted else "ON (マイク有効)"))
        if getattr(self, "tray", None):
            self.tray.update_menu()

    def call_ui(self, fn):
        """どのスレッドからでも呼べる。fn は画面のスレッドで実行される。"""
        self._ui_queue.put(fn)

    def _poll_ui(self):
        if self._closing:
            return
        try:
            while True:
                fn = self._ui_queue.get_nowait()
                try:
                    fn()
                except Exception as e:  # 1つの失敗で以後の処理を止めない
                    self._write_log(f"[エラー] {e}")
        except queue.Empty:
            pass
        self.after(50, self._poll_ui)

    def log(self, msg):
        self.call_ui(lambda: self._write_log(msg))

    def _write_log(self, msg):
        msg = str(msg)
        self.logbox.config(state="normal")
        self.logbox.insert("end", time.strftime("%H:%M:%S  "), "time")
        self.logbox.insert("end", msg + "\n", "warn" if msg.startswith(("[警告]", "[エラー]")) else "")
        extra = int(self.logbox.index("end-1c").split(".")[0]) - 1 - MAX_LOG_LINES
        if extra > 0:
            self.logbox.delete("1.0", f"{extra + 1}.0")
        self.logbox.see("end")
        self.logbox.config(state="disabled")

    def px(self, n):
        return round(n * self.ui_scale)

    # ---------- タスクトレイ常駐 ----------
    def start_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem("設定を開く", lambda: self.call_ui(self.show), default=True),
            pystray.MenuItem("有効 (ON/OFF)", lambda: self.call_ui(self.toggle),
                             checked=lambda _: bool(self.engine.listener)),
            pystray.MenuItem("マイクへのアクセス", lambda: self.toggle_mic(),
                             checked=lambda _: not self.engine.is_mic_muted()),
            pystray.MenuItem("バージョン情報", lambda: self.call_ui(self.show_about)),
            pystray.MenuItem("終了", lambda: self.call_ui(self.quit_app)),
        )
        self.tray = pystray.Icon("CustomInputKey", self.icon_image, "Custom Input Key", menu)
        self.tray.run_detached()

    def show_about(self):
        lines = ["Custom Input Key", "", f"バージョン: {version.VERSION}", f"最終更新: {self.updated}"]
        if self.commit:
            lines.append(f"コミット: {self.commit}")
        messagebox.showinfo("バージョン情報", "\n".join(lines))

    def show(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def hide(self):
        if self.dirty or self._macro_edited():
            self.log("保存していない変更があります (「保存して反映」で有効になります)")
        self.withdraw()

    def quit_app(self):
        if self._closing:
            return
        if (self.dirty or self._macro_edited()) and not messagebox.askyesno(
                "終了の確認", "保存していない変更があります。保存せずに終了しますか？", icon="warning"):
            return
        self._closing = True
        if self._capture:
            self._capture.cancel()
        self.engine.stop()
        if getattr(self, "tray", None):
            self.tray.stop()
        self.destroy()


def main():
    if sys.platform == "win32":
        import ctypes
        # 二重起動するとキーフックも二重になり、置き換えやマクロが2回効いてしまう
        global _instance_mutex
        _instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "CustomInputKey.SingleInstance")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            ctypes.windll.user32.MessageBoxW(
                None, "Custom Input Key はすでに起動しています。\nタスクトレイのアイコンから設定を開けます。",
                "Custom Input Key", 0x40)
            return
        # タスクバーで Python ではなく本アプリのアイコンとして扱わせる
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CustomInputKey")
        try:  # 高DPIの画面で文字がぼやけないようにする
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    app = App()
    app.withdraw()   # 画面は出さずに裏で動作(トレイアイコンから開ける)
    app.start_tray()
    app.toggle()     # 起動時からON
    app.mainloop()


if __name__ == "__main__":
    main()
