# 起動用の exe（runtime\CustomInputKey.exe）を作り、アイコン付きのショートカット「Custom Input Key.lnk」を
# このフォルダとデスクトップに作る。自動起動（レジストリの Run）もその exe に向けて登録する。
# フォルダを移したとき・Python を入れ直したときも、これをもう一度実行する。
$ErrorActionPreference = 'Stop'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path (Split-Path (Get-Command pythonw).Source) 'python.exe'
& $python "$dir\src\make_runtime.py"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$exe = "$dir\runtime\CustomInputKey.exe"

$shell = New-Object -ComObject WScript.Shell
foreach ($target in @($dir, [Environment]::GetFolderPath("Desktop"))) {
    $lnk = $shell.CreateShortcut((Join-Path $target "Custom Input Key.lnk"))
    $lnk.TargetPath = $exe
    $lnk.Arguments = "`"$dir\CustomInputKey.pyw`""
    $lnk.WorkingDirectory = $dir
    $lnk.IconLocation = "$dir\src\app_icon.ico,0"
    $lnk.Save()
}
Write-Output "ショートカットを作成しました"

# 自動起動（アプリの「PC起動時に自動起動」と同じ値を書く）
& $python -c "import sys; sys.path.insert(0, r'$dir\src'); import autostart; autostart.set_enabled(True); print('自動起動を登録しました:', autostart._command())"
