"""音の鳴らない自作ポップアップ。親ウィンドウの中央に表示する。
tkinter.messagebox と同じ呼び方 (showinfo / showerror / askyesno) で使える。"""
import tkinter as tk
from tkinter import ttk

ICONS = {"info": ("ℹ", "#2e7dd7"), "error": ("✖", "#d9534f"), "warning": ("⚠", "#e0a800")}


def _dialog(title, message, kind, buttons, parent=None, default=0, entry=False):
    """buttons: [(表示, 値)]。default: Enter で押されるボタンの番号。最後のボタンが Esc / × の扱い。
    entry=True なら入力欄を出し、最初のボタンでは入力した文字列を返す。"""
    parent = parent or tk._default_root
    top = tk.Toplevel(parent)
    top.withdraw()
    top.title(title)
    top.resizable(False, False)
    visible = bool(parent.winfo_viewable())
    if visible:
        top.transient(parent)  # 親が隠れている(トレイ常駐中)ときに付けると、ポップアップも表示されない
    else:
        top.attributes("-topmost", True)
    result = {"value": buttons[-1][1]}
    scale = max(1.0, top.winfo_fpixels("1i") / 96)

    body = ttk.Frame(top, padding=(20, 16))
    body.pack(fill="both", expand=True)
    sym, color = ICONS[kind]
    tk.Label(body, text=sym, fg=color, font=("", 22, "bold")).pack(side="left", padx=(0, 14), anchor="n")
    text = ttk.Frame(body)
    text.pack(side="left", anchor="w", fill="x", expand=True)
    ttk.Label(text, text=message, justify="left", wraplength=round(380 * scale)).pack(anchor="w")
    field = None
    if entry:
        field = ttk.Entry(text, width=46)
        field.pack(fill="x", pady=(10, 0))

    bar = ttk.Frame(top, padding=(12, 0, 12, 12))
    bar.pack(fill="x")

    def close(index):
        value = buttons[index][1]
        result["value"] = field.get() if field is not None and index == 0 else value
        try:
            top.grab_release()
        except tk.TclError:
            pass
        top.destroy()

    widgets = {}
    for index in reversed(range(len(buttons))):
        b = ttk.Button(bar, text=buttons[index][0], width=10, command=lambda i=index: close(i))
        b.pack(side="right", padx=4)
        b.bind("<Return>", lambda e, i=index: close(i))  # フォーカスのあるボタンを Enter で押せる
        widgets[index] = b
    top.bind("<Return>", lambda e: close(default))
    top.bind("<Escape>", lambda e: close(len(buttons) - 1))
    top.protocol("WM_DELETE_WINDOW", lambda: close(len(buttons) - 1))

    # 親ウィンドウ(隠れていれば画面)の中央に配置
    top.update_idletasks()
    w, h = top.winfo_reqwidth(), top.winfo_reqheight()
    if visible:
        cx = parent.winfo_rootx() + parent.winfo_width() // 2
        cy = parent.winfo_rooty() + parent.winfo_height() // 2
    else:
        cx, cy = top.winfo_screenwidth() // 2, top.winfo_screenheight() // 2
    x = min(max(cx - w // 2, 0), max(top.winfo_screenwidth() - w, 0))
    y = min(max(cy - h // 2, 0), max(top.winfo_screenheight() - h, 0))
    top.geometry(f"+{x}+{y}")
    top.deiconify()
    top.lift()
    try:
        top.grab_set()
    except tk.TclError:
        pass  # 他のウィンドウが入力を占有中でも、ポップアップ自体は出す
    (field or widgets[default]).focus_set()
    top.wait_window()
    return result["value"]


def showinfo(title, message, **kw):
    _dialog(title, message, "info", [("OK", True)], kw.get("parent"))


def showerror(title, message, **kw):
    _dialog(title, message, "error", [("OK", True)], kw.get("parent"))


def askyesno(title, message, icon="info", **kw):
    kind = icon if icon in ICONS else "info"
    # 削除などの警告つきの確認は、Enter を押しただけでは実行されないよう「いいえ」を既定にする
    return _dialog(title, message, kind, [("はい", True), ("いいえ", False)], kw.get("parent"),
                   default=1 if kind == "warning" else 0)


def askstring(title, message, **kw):
    """文字列を入力させる。キャンセルなら None。"""
    return _dialog(title, message, "info", [("OK", ""), ("キャンセル", None)], kw.get("parent"), entry=True)
