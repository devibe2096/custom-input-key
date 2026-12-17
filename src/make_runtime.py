"""タスクマネージャーで「Python」ではなく「Custom Input Key」と表示させるための起動用 exe を作る。

pythonw.exe をそのまま使うと、タスクマネージャーには exe の説明欄（FileDescription）の「Python」が出る。
そこで pythonw.exe を runtime/CustomInputKey.exe としてコピーし、説明欄とアイコンを書き換える。
同じフォルダーに pyvenv.cfg を置くので、標準ライブラリと pip で入れたパッケージは元の Python のものを使う。

使い方: python src/make_runtime.py   （make_shortcut.ps1 からも呼ばれる）
Python を入れ直した・上げたときは、もう一度実行する。
"""
import shutil
import struct
import sys
from pathlib import Path

import win32api  # pywin32

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "runtime"
EXE = RUNTIME / "CustomInputKey.exe"
ICON = ROOT / "src" / "app_icon.ico"
APP_NAME = "Custom Input Key"
VERSION = (1, 4, 0, 0)

RT_ICON, RT_GROUP_ICON, RT_VERSION = 3, 14, 16


def _pad(b):
    return b + b"\0" * ((4 - len(b) % 4) % 4)


def _block(key, value=b"", wtype=1, value_len=None, children=b""):
    """VS_VERSIONINFO の入れ子の1ブロック（wLength, wValueLength, wType, szKey, 値, 子）"""
    if value_len is None:
        value_len = len(value)
    body = struct.pack("<HHH", 0, value_len, wtype) + (key + "\0").encode("utf-16-le")
    body = _pad(body) + value
    if children:
        body = _pad(body) + children
    return struct.pack("<H", len(body)) + body[2:]


def _string(key, text):
    value = (text + "\0").encode("utf-16-le")
    return _pad(_block(key, value, 1, len(text) + 1))


def version_resource():
    ms = (VERSION[0] << 16) | VERSION[1]
    ls = (VERSION[2] << 16) | VERSION[3]
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x00010000, ms, ls, ms, ls,
                        0x3F, 0, 0x40004, 1, 0, 0, 0)
    ver = ".".join(map(str, VERSION))
    strings = b"".join(_string(k, v) for k, v in [
        ("FileDescription", APP_NAME),
        ("ProductName", APP_NAME),
        ("InternalName", "CustomInputKey"),
        ("OriginalFilename", "CustomInputKey.exe"),
        ("FileVersion", ver),
        ("ProductVersion", ver),
        ("LegalCopyright", f"Python {sys.version.split()[0]} (PSF License)"),
    ])
    table = _pad(_block("040904B0", children=strings))
    sfi = _pad(_block("StringFileInfo", children=table))
    var = _pad(_block("Translation", struct.pack("<HH", 0x0409, 0x04B0), 0))
    vfi = _pad(_block("VarFileInfo", children=var))
    return _block("VS_VERSION_INFO", fixed, 0, len(fixed), sfi + vfi)


def _resources(path, rtype):
    """exe の中の、その種類のリソースの (名前, 言語) 一覧"""
    h = win32api.LoadLibraryEx(str(path), 0, 0x2)  # LOAD_LIBRARY_AS_DATAFILE
    try:
        out = []
        try:
            names = win32api.EnumResourceNames(h, rtype)
        except win32api.error:
            return []
        for name in names:
            for lang in win32api.EnumResourceLanguages(h, rtype, name):
                out.append((name, lang))
        return out
    finally:
        win32api.FreeLibrary(h)


def main():
    if sys.platform != "win32":
        raise SystemExit("Windows 専用です")
    base = Path(sys.base_prefix)
    pythonw = base / "pythonw.exe"
    if not pythonw.exists():
        raise SystemExit(f"pythonw.exe が見つかりません: {pythonw}")

    RUNTIME.mkdir(exist_ok=True)
    try:
        shutil.copy2(pythonw, EXE)
    except PermissionError:
        raise SystemExit("CustomInputKey.exe が動いています。トレイから終了してから、もう一度実行してください")
    # exe が読み込む DLL（exe と同じフォルダーから探されるので、横に置く）
    for dll in base.glob("*.dll"):
        shutil.copy2(dll, RUNTIME / dll.name)
    # 標準ライブラリ・DLLs・site-packages は元の Python のものを使う
    (RUNTIME / "pyvenv.cfg").write_text(
        f"home = {base}\ninclude-system-site-packages = true\nversion = {sys.version.split()[0]}\n",
        encoding="utf-8")

    versions = _resources(EXE, RT_VERSION)
    groups = _resources(EXE, RT_GROUP_ICON)
    icons = _resources(EXE, RT_ICON)

    h = win32api.BeginUpdateResource(str(EXE), False)
    try:
        # 説明欄（タスクマネージャーに出る名前）
        lang = versions[0][1] if versions else 0x0409
        for name, l in versions:
            if l != lang:
                win32api.UpdateResource(h, RT_VERSION, name, None, l)
        win32api.UpdateResource(h, RT_VERSION, 1, version_resource(), lang)

        # アイコン（.ico の画像を RT_ICON に、目次を RT_GROUP_ICON に入れる）
        data = ICON.read_bytes()
        _, _, count = struct.unpack_from("<HHH", data, 0)
        next_id = max([n for n, _ in icons if isinstance(n, int)] or [0]) + 1
        group = struct.pack("<HHH", 0, 1, count)
        for i in range(count):
            w, hgt, colors, res, planes, bits, size, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
            win32api.UpdateResource(h, RT_ICON, next_id + i, data[offset:offset + size], 0x0409)
            group += struct.pack("<BBBBHHIH", w, hgt, colors, res, planes, bits, size, next_id + i)
        gname, glang = groups[0] if groups else (1, 0x0409)
        win32api.UpdateResource(h, RT_GROUP_ICON, gname, group, glang)
    except Exception:
        win32api.EndUpdateResource(h, True)  # 途中で失敗したら書き込まない
        raise
    win32api.EndUpdateResource(h, False)
    print(f"作成しました: {EXE}")


if __name__ == "__main__":
    main()
