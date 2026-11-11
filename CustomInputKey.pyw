# ダブルクリックで黒い画面なし・トレイ常駐で起動するランチャー
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))  # 本体は src/ にまとめてある

try:
    from app import main

    main()
except Exception:
    # 黒い画面が無いので、起動に失敗しても何も見えない。原因をファイルに残して知らせる
    log = ROOT / "crash.log"
    log.write_text(traceback.format_exc(), encoding="utf-8")
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, f"Custom Input Key を起動できませんでした。\n詳細: {log}", "Custom Input Key", 0x10)
    raise
