"""キーフック本体。キーの置き換え(リマップ)とマクロ実行を行う。"""
import os
import shutil
import subprocess
import sys
import threading
import time

from pynput import keyboard
from pynput.keyboard import Controller, Key, KeyCode

from functions import combo_for, is_system_action
from keytables import MAC_KC, MOD_ALIASES, MODIFIERS, WIN_VK, normalize, parse_combo

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
CODES = MAC_KC if IS_MAC else WIN_VK
NAMES = {v: k for k, v in CODES.items()}

PYNPUT_MOD = {"ctrl": Key.ctrl, "shift": Key.shift, "alt": Key.alt, "cmd": Key.cmd}
PYNPUT_SPECIAL = {
    "enter": Key.enter, "tab": Key.tab, "space": Key.space, "backspace": Key.backspace,
    "esc": Key.esc, "delete": Key.delete, "home": Key.home, "end": Key.end,
    "page_up": Key.page_up, "page_down": Key.page_down, "left": Key.left,
    "right": Key.right, "up": Key.up, "down": Key.down, "caps_lock": Key.caps_lock,
    **{f"f{i}": getattr(Key, f"f{i}") for i in range(1, 13)},
}


def to_pynput(name):
    if name.startswith("@"):  # pynput の Key 名 (例: @media_volume_up)
        return getattr(Key, name[1:])
    if name in PYNPUT_MOD:
        return PYNPUT_MOD[name]
    if name in PYNPUT_SPECIAL:
        return PYNPUT_SPECIAL[name]
    if name in CODES:
        return KeyCode.from_vk(CODES[name])
    if len(name) == 1:
        return KeyCode.from_char(name)
    raise ValueError(f"不明なキー: {name}")


def output_action(dst):
    """キー変更の置き換え先 -> マクロのアクション"""
    if dst.startswith("func:"):
        return {"type": "func", "value": dst[5:]}
    return {"type": "combo", "value": dst}


# 前置キー(space+s の space 等)を「押しながら」と見なす最短の押下時間。
# これより早く次のキーを押したら、速いタイピングの重なりとして通常入力にする。
PREFIX_HOLD = 0.2
# 前置キーのキーリピートがこの秒数届かなければ、離されたのを取りこぼしたと見なす。
PREFIX_STALE = 1.5
# 前置キーを押したまま別のキーを押すと、前置キーのキーリピートは止まる(OSの仕様)。
# その後は届かないのが普通なので、取りこぼしの判定はこの秒数まで待つ。
PREFIX_STALE_COMBO = 10.0


class Engine:
    def __init__(self, config, log=print):
        self.log = log
        self.ctrl = Controller()
        self.listener = None
        self.held = set()          # 押下中の修飾キー(共通名: ctrl等)
        self.held_raw = set()      # 押下中の修飾キー(左右区別: ctrl_l等)
        self.busy = False
        self.swallow_up = set()    # 発動で握りつぶしたキー(離した時も握りつぶす)
        self.held_prefix = {}      # 押下中の前置キー -> {"t": 押した時刻, "last": 最後に届いた時刻, "used": 使用済みか}
        self.now = time.monotonic
        self.pending = None        # 判定待ちの (キー, マクロ): 先に離された方で発火/通常入力を決める
        self.pass_mac = {}         # macOS: 自分で送り直すキーを素通しする回数
        self.remap_down = {}       # Windows: 置き換えて押下中のキー(元コード -> 送ったコード)
        self.char_names = {}       # Windows: 表に無いキーの名前(現在の配列での文字)
        self.macro_lock = threading.Lock()  # マクロの出力が混ざらないよう1つずつ実行
        self.load(config)

    # ---------- 設定 ----------
    def load(self, config):
        # 組み立ててから差し替える(フックのスレッドが作りかけの表を見ないように)
        remaps, macros = {}, {}

        def add_macro(hotkey, macro):
            mods, key = parse_combo(hotkey)
            if key in MODIFIERS or key in MOD_ALIASES:
                self.log(f"[警告] {hotkey}: 修飾キーだけでは発動できません")
            elif key not in CODES and len(key) != 1:
                self.log(f"[警告] {hotkey}: このOSでは {key} を検出できません")
            for m in mods:
                if m not in MODIFIERS and m not in CODES:
                    self.log(f"[警告] {hotkey}: {m} は「押しながら」のキーに使えません")
            macros[(mods, key)] = macro

        for src, dst in (config.get("remaps") or {}).items():
            try:
                s, d = normalize(src), normalize(dst)
                if s in CODES and d in CODES:
                    remaps[CODES[s]] = CODES[d]  # 単キー→単キーは押しっぱなしも効く置き換え
                else:
                    if not dst.startswith("func:"):
                        parse_combo(dst)  # 置き換え先が不明なキーなら、ここで警告にする
                    add_macro(src, {"hotkey": src, "actions": [output_action(dst)]})
            except (ValueError, AttributeError, TypeError) as e:
                self.log(f"[警告] キー変更 {src}: {e}")
        for m in config.get("macros") or []:
            try:
                add_macro(m["hotkey"], m)
            except (ValueError, KeyError, AttributeError, TypeError) as e:
                self.log(f"[警告] マクロを読み込めません: {e}")
        self.remaps, self.macros = remaps, macros
        # 'space+j' の space のような、修飾キー以外の前置キー
        self.prefix_keys = {CODES[k] for mods, _ in macros for k in mods
                            if k not in MODIFIERS and k in CODES}

    # ---------- 開始/停止 ----------
    def start(self):
        if self.listener:
            return
        kw = {"darwin_intercept": self._mac_filter} if IS_MAC else {"win32_event_filter": self._win_filter}
        self.listener = keyboard.Listener(**kw)
        self.listener.start()

    def stop(self):
        if self.listener:
            self.listener.stop()
            self.listener = None
            self.held.clear()
            self.held_raw.clear()
            self.held_prefix.clear()
            self.swallow_up.clear()
            self.pass_mac.clear()
            self.pending = None
            # 置き換えて押したままのキーが残らないよう離す
            for target in list(self.remap_down.values()):
                try:
                    self.ctrl.release(KeyCode.from_vk(target))
                except Exception:
                    pass
            self.remap_down.clear()

    # ---------- 共通処理 ----------
    def _set_mod(self, name, down):
        if name not in MOD_ALIASES:
            return False
        (self.held_raw.add if down else self.held_raw.discard)(name)
        self.held = {MOD_ALIASES[n] for n in self.held_raw}
        return True

    def _sync_state(self, now):
        """取りこぼした「離した」イベントで状態が残り続けないよう補正する"""
        for c, st in list(self.held_prefix.items()):
            if now - st["last"] > (PREFIX_STALE if st["solo"] else PREFIX_STALE_COMBO):
                del self.held_prefix[c]
        # マクロ実行中は修飾キーを自分で一時的に離しているので、その間は補正しない
        if IS_WIN and not self.busy:
            import ctypes
            for n in list(self.held_raw):
                if not ctypes.windll.user32.GetAsyncKeyState(CODES[n]) & 0x8000:
                    self._set_mod(n, False)

    def _name(self, code):
        """キーコード -> キー名。表に無いキー(記号など)は現在の配列での文字を名前にする。"""
        name = NAMES.get(code)
        if name is None and IS_WIN:
            name = self.char_names.get(code)
            if name is None:
                import ctypes
                ch = ctypes.windll.user32.MapVirtualKeyW(code, 2)  # MAPVK_VK_TO_CHAR
                name = chr(ch).lower() if 32 < ch < 0x8000 else ""  # 最上位ビット = デッドキー
                self.char_names[code] = name
        return name or None

    def _handle(self, code, down):
        """戻り値: 'pass' / 'suppress' / ('remap', 新コード)"""
        name = self._name(code)
        # 修飾キーの状態は、置き換え後のキーで数える(caps_lock → ctrl_l なら ctrl を押している扱い)
        mod = self._set_mod(NAMES.get(self.remaps.get(code, code)), down)
        now = self.now()

        # 判定待ち: 「前置キーを押しながら」か「速いタイピングの重なり」かを、先に離された方で決める
        if self.pending:
            pcode, macro = self.pending
            if code == pcode:
                if down:
                    return "suppress"  # キーリピート
                self.pending = None    # 前置キーより先に離された → 押しながら操作
                self._fire(macro)
                return "suppress"
            if code in self.held_prefix and not down:
                self._flush_pending()  # 前置キーが先に離された → タイピングとして確定
            elif down and not mod:
                self._flush_pending()  # 別のキーが押された → タイピングとして確定
            # それ以外(修飾キー、先に打っていた別のキーの離し)では判定を続ける

        if down:
            self.swallow_up.discard(code)  # 押し直されたら前回の握りつぶし予約は無効
        elif code in self.swallow_up:
            self.swallow_up.discard(code)
            return "suppress"

        # 前置キー: 押下中は握りつぶし、単独で離されたら本来のキーとして送る
        if code in self.prefix_keys:
            if down:
                st = self.held_prefix.setdefault(
                    code, {"t": now, "last": now, "used": False, "typed": False, "solo": True})
                st["last"] = now  # キーリピートで更新される
                return "suppress"
            if code in self.held_prefix:
                if not self.held_prefix.pop(code)["used"]:
                    self._tap_code(code)
                return "suppress"

        if down and not mod:  # 名前の無いキーでも、前置キーの送り出し(入力順の維持)は必要
            self._sync_state(now)
            for st in self.held_prefix.values():
                st["solo"] = False  # 別のキーが押されたので、以後キーリピートは届かない
            # すでに通常入力として送った前置キーは「押しながら」に使わない
            live = {c: st for c, st in self.held_prefix.items() if not st["typed"]}
            # 押してすぐ次のキーが来た前置キーは「押しながら」ではなく速いタイピング
            holding = {c for c, st in live.items()
                       if st["used"] or now - st["t"] >= PREFIX_HOLD}
            held = self.held | {NAMES[c] for c in holding}
            macro = self.macros.get((frozenset(held), name))
            if not macro and len(holding) < len(live):
                # 押したばかりの前置キーも含めれば一致する → どちらが先に離されるかで判定
                full = self.held | {NAMES[c] for c in live}
                quick = self.macros.get((frozenset(full), name))
                if quick:
                    self.pending = (code, quick)
                    return "suppress"
            if macro:
                self.swallow_up.add(code)
                self._fire(macro)
                return "suppress"
            # マクロに無い組み合わせ → 前置キーを先に通常入力として送る(タイピング中の取りこぼし防止)
            self._type_prefixes()

        if code in self.remaps:
            return ("remap", self.remaps[code])
        return "pass"

    def _fire(self, macro):
        for st in self.held_prefix.values():
            st["used"] = True
        threading.Thread(target=self._run_macro, args=(macro,), daemon=True).start()

    def _flush_pending(self):
        """判定待ちをタイピングとして確定: 前置キー → 待たせたキー(押下) の順に送る"""
        pcode, _ = self.pending
        self.pending = None
        self._type_prefixes()
        if IS_MAC:
            self.pass_mac[pcode] = self.pass_mac.get(pcode, 0) + 1
        self.ctrl.press(KeyCode.from_vk(pcode))  # 離すのは実際のキーの離しがそのまま届く

    def _type_prefixes(self):
        """まだ使っていない前置キーを通常入力として送り、以後は「押しながら」に使わない"""
        for c, st in list(self.held_prefix.items()):
            if not st["used"]:
                self._tap_code(c)
                st["used"] = st["typed"] = True

    def _tap_code(self, code):
        if IS_MAC:
            self.pass_mac[code] = self.pass_mac.get(code, 0) + 2
        self.ctrl.tap(KeyCode.from_vk(code))

    # ---------- Windows ----------
    def _win_filter(self, msg, data):
        if data.flags & 0x10:  # LLKHF_INJECTED: 自分(や他ソフト)が送ったキーは素通し
            return
        listener = self.listener
        if listener is None:
            return
        down = msg in (0x0100, 0x0104)  # WM_KEYDOWN / WM_SYSKEYDOWN
        code = data.vkCode
        try:
            r = self._handle(code, down)
            if r == "pass":
                return
            if r != "suppress":
                # suppress_event は例外を投げて戻らないので、置き換え後のキーは先に送る
                k = KeyCode.from_vk(r[1])
                if down:
                    self.remap_down[code] = r[1]
                    self.ctrl.press(k)
                else:
                    self.remap_down.pop(code, None)
                    self.ctrl.release(k)
        except Exception as e:  # ここで例外を漏らすとフック全体が止まる
            self.log(f"[エラー] キー処理: {e}")
            return
        listener.suppress_event()  # 元のキーを握りつぶす

    # ---------- macOS ----------
    def _mac_filter(self, event_type, event):
        import Quartz as Q
        if self.busy:
            return event  # マクロ送信中のイベントは素通し
        code = Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode)
        if event_type == Q.kCGEventFlagsChanged:
            name = NAMES.get(code)
            mod = MOD_ALIASES.get(name)
            if mod:
                flag = {"ctrl": Q.kCGEventFlagMaskControl, "shift": Q.kCGEventFlagMaskShift,
                        "alt": Q.kCGEventFlagMaskAlternate, "cmd": Q.kCGEventFlagMaskCommand}[mod]
                self._set_mod(name, bool(Q.CGEventGetFlags(event) & flag))
            return event  # 修飾キーのリマップはmacOS標準設定を推奨
        if event_type not in (Q.kCGEventKeyDown, Q.kCGEventKeyUp):
            return event
        if self.pass_mac.get(code):
            self.pass_mac[code] -= 1
            return event  # 前置キーの送り直し
        r = self._handle(code, event_type == Q.kCGEventKeyDown)
        if r == "pass":
            return event
        if r == "suppress":
            return None
        Q.CGEventSetIntegerValueField(event, Q.kCGKeyboardEventKeycode, r[1])
        return event

    # ---------- マクロ ----------
    def _run_macro(self, macro):
        with self.macro_lock:
            self.log(f"実行: {macro.get('hotkey', '')}")
            self.busy = True
            held = []
            try:
                # 押しっぱなしの修飾キー(例: shift+s の shift)が出力に混ざらないよう一旦離す
                held = [n for n in list(self.held_raw) if n in CODES]
                if IS_WIN and any(MOD_ALIASES[n] in ("alt", "cmd") for n in held):
                    # Alt / Win を単独で離すとメニューやスタートが開くので、何もしないキーを挟む
                    self.ctrl.tap(KeyCode.from_vk(0xE8))
                for n in held:
                    self.ctrl.release(KeyCode.from_vk(CODES[n]))
                for act in macro.get("actions", []):
                    self._do(act)
            except Exception as e:
                self.log(f"[エラー] {e}")
            finally:
                try:
                    # まだ押されている修飾キーは押し直す(続けて操作できるように)
                    for n in held:
                        if n in self.held_raw:
                            self.ctrl.press(KeyCode.from_vk(CODES[n]))
                finally:
                    self.busy = False

    def press_combo(self, combo):
        keys = [to_pynput(normalize(p)) for p in combo.split("+") if p.strip()]
        pressed = []
        try:
            for k in keys:
                self.ctrl.press(k)
                pressed.append(k)
        finally:  # 途中で失敗しても押しっぱなしを残さない
            for k in reversed(pressed):
                self.ctrl.release(k)

    def _run_system_action(self, action):
        if action == "@system_terminal":
            self.open_terminal()
        elif action == "@system_mic_mute":
            muted = self.toggle_mic_access()
            self.log("マイクへのアクセス: " + ("OFF (マイク停止中)" if muted else "ON (マイク有効)"))
        elif action == "@system_sleep":
            if IS_MAC:
                subprocess.run(["pmset", "sleepnow"], check=True)
            elif sys.platform == "win32":
                import ctypes
                if not ctypes.windll.powrprof.SetSuspendState(False, True, False):
                    raise OSError(ctypes.get_last_error(), "スリープへの移行に失敗しました")
            else:
                subprocess.run(["systemctl", "suspend"], check=True)
        else:
            raise ValueError(f"不明なシステム操作: {action}")

    # ---------- マイクへのアクセス ----------
    # Windows設定「プライバシーとセキュリティ > マイク > マイクへのアクセス」のスイッチ。
    # この値が Deny の間、アプリはマイクを使えない(管理者権限不要・即時反映)。
    MIC_CONSENT_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"

    def toggle_mic_access(self):
        """マイクへのアクセスを切り替え、切り替え後にマイクが使えない状態なら True を返す。"""
        if IS_WIN:
            muted = self._windows_mic_access()
            return self._windows_mic_access(allow=muted)
        if IS_MAC:
            vol = int(self._osascript("input volume of (get volume settings)"))
            if vol > 0:
                self._mic_prev_volume = vol  # 解除時に元の入力音量へ戻す
                self._osascript("set volume input volume 0")
                return True
            self._osascript(f"set volume input volume {getattr(self, '_mic_prev_volume', 100)}")
            return False
        if shutil.which("pactl"):
            subprocess.run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "toggle"], check=True)
            out = subprocess.run(["pactl", "get-source-mute", "@DEFAULT_SOURCE@"],
                                 capture_output=True, text=True, check=True).stdout
            return "yes" in out
        subprocess.run(["amixer", "set", "Capture", "toggle"], check=True)
        out = subprocess.run(["amixer", "get", "Capture"], capture_output=True, text=True, check=True).stdout
        return "[off]" in out

    def is_mic_muted(self):
        """マイクが使えない状態か(トレイのチェック表示用)。取得できないときは False。"""
        try:
            if IS_WIN:
                return self._windows_mic_access()
            if IS_MAC:
                return int(self._osascript("input volume of (get volume settings)")) == 0
            if shutil.which("pactl"):
                out = subprocess.run(["pactl", "get-source-mute", "@DEFAULT_SOURCE@"],
                                     capture_output=True, text=True, check=True).stdout
                return "yes" in out
            out = subprocess.run(["amixer", "get", "Capture"], capture_output=True, text=True, check=True).stdout
            return "[off]" in out
        except Exception:
            return False

    def _windows_mic_access(self, allow=None):
        """Windowsの「マイクへのアクセス」設定を読み書きする。
        allow=None なら読み取り、True/False なら書き込み。マイクが使えない状態(Deny)なら True を返す。"""
        import winreg
        access = winreg.KEY_READ | (winreg.KEY_SET_VALUE if allow is not None else 0)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.MIC_CONSENT_KEY, 0, access) as key:
            if allow is not None:
                winreg.SetValueEx(key, "Value", 0, winreg.REG_SZ, "Allow" if allow else "Deny")
                return not allow
            value, _ = winreg.QueryValueEx(key, "Value")
            return value != "Allow"

    @staticmethod
    def _osascript(script):
        return subprocess.run(["osascript", "-e", script],
                              capture_output=True, text=True, check=True).stdout.strip()

    def run_function(self, name):
        action = combo_for(name)
        if is_system_action(action):
            self._run_system_action(action)
        else:
            self.press_combo(action)

    def switch_app(self, target):
        """指定したアプリを前面表示し、起動していなければ起動する。"""
        if sys.platform == "win32":
            if self._switch_windows_app(target):
                return
            subprocess.Popen([target])
        elif IS_MAC:
            if target.lower().endswith(".app") or os.path.exists(target):
                subprocess.Popen(["open", target])
            else:
                subprocess.Popen(["open", "-a", target])
        else:
            result = subprocess.run(["wmctrl", "-xa", target], check=False)
            if result.returncode:
                subprocess.Popen([target])

    def open_terminal(self, command=""):
        """新しいターミナルを開き、指定があればコマンドを実行する。"""
        if sys.platform == "win32":
            terminal = shutil.which("wt.exe")
            shell = shutil.which("pwsh.exe") or shutil.which("powershell.exe") or "powershell.exe"
            if terminal:
                args = [terminal]
                if command:
                    # wt は ; を自分のコマンド区切りとして解釈するので \; にして渡す
                    args += [shell, "-NoExit", "-Command", command.replace(";", "\\;")]
            else:
                args = [shell]
                if command:
                    args += ["-NoExit", "-Command", command]
            subprocess.Popen(args)
        elif IS_MAC:
            if command:
                escaped = command.replace("\\", "\\\\").replace('"', '\\"')
                subprocess.Popen([
                    "osascript", "-e", "tell application \"Terminal\"",
                    "-e", f'do script "{escaped}"', "-e", "activate", "-e", "end tell",
                ])
            else:
                subprocess.Popen(["open", "-a", "Terminal"])
        else:
            terminal = next((p for name in ("x-terminal-emulator", "gnome-terminal", "konsole", "xterm")
                             if (p := shutil.which(name))), None)
            if not terminal:
                raise FileNotFoundError("利用できるターミナルが見つかりません")
            args = [terminal]
            if command:
                if os.path.basename(terminal) == "gnome-terminal":
                    args += ["--", "sh", "-lc", f"{command}; exec sh"]
                else:
                    args += ["-e", "sh", "-lc", f"{command}; exec sh"]
            subprocess.Popen(args)

    @staticmethod
    def _switch_windows_app(target):
        """実行ファイルのフルパスまたはファイル名に一致するウィンドウを前面へ出す。"""
        import ctypes
        from ctypes import wintypes

        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        wanted_path = os.path.normcase(os.path.abspath(target)) if os.path.dirname(target) else None
        wanted_name = os.path.basename(target).casefold()
        if not os.path.splitext(wanted_name)[1]:
            wanted_name += ".exe"  # 「chrome」のような拡張子なしの指定
        found = []
        query_name = kernel32.QueryFullProcessImageNameW
        query_name.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                               wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        query_name.restype = wintypes.BOOL

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def visit(hwnd, _):
            if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) == 0:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            process = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not process:
                return True
            try:
                size = wintypes.DWORD(32768)
                buf = ctypes.create_unicode_buffer(size.value)
                if query_name(process, 0, buf, ctypes.byref(size)):
                    actual = os.path.normcase(buf.value)
                    if ((wanted_path and actual == wanted_path) or
                            (not wanted_path and os.path.basename(actual).casefold() == wanted_name)):
                        found.append(hwnd)
                        return False
            finally:
                kernel32.CloseHandle(process)
            return True

        user32.EnumWindows(visit, 0)
        if not found:
            return False
        hwnd = found[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        if not user32.SetForegroundWindow(hwnd):
            # 裏で動くアプリからの前面化はWindowsに断られることがある。Altを一度送ると通る
            user32.keybd_event(0x12, 0, 0, 0)
            user32.keybd_event(0x12, 0, 2, 0)
            user32.SetForegroundWindow(hwnd)
        return True

    def _do(self, act):
        kind, val = act["type"], str(act.get("value", ""))
        if kind == "text":
            self.ctrl.type(val)
        elif kind == "wait":
            time.sleep(min(max(float(val), 0.0), 60.0))
        elif kind in ("key", "combo"):
            self.press_combo(val)
        elif kind == "func":
            self.run_function(val)
        elif kind == "open":
            if IS_MAC:
                subprocess.Popen(["open", val])
            else:
                os.startfile(val)
        elif kind == "app":
            self.switch_app(val)
        elif kind == "terminal":
            self.open_terminal(val)
        else:
            raise ValueError(f"不明なアクション: {kind}")
        time.sleep(0.01)
