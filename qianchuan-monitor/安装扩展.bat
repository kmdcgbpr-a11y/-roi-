@echo off
set "EXT=%~dp0extension"
set "CHROME="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined CHROME if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "CHROME=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not defined CHROME if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" set "CHROME=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
<nul set /p "=%EXT%"| clip
if exist "%EXT%\manifest.json" start "" explorer.exe /select,"%EXT%"
if defined CHROME goto openchrome
start "" "chrome://extensions/"
goto opened
:openchrome
start "" "%CHROME%" "chrome://extensions/"
:opened
echo.
echo   要加载的文件夹是这一层（已复制到剪贴板，也已用资源管理器选中）：
echo   %EXT%
echo.
echo   注意：不是 qianchuan-monitor，而是它里面的 extension 文件夹！
echo   extension 文件夹里只有 3 个文件：manifest.json、background.js、content.js
echo.
echo   请在刚打开的扩展页面里完成：
echo     1. 右上角开启「开发者模式」
echo     2. 点「加载已解压的扩展程序」
echo     3. 在文件夹选择框里选中资源管理器里高亮的 extension 文件夹，点「选择文件夹」
echo     4. 若之前已加载过，点该扩展卡片上的刷新图标即可
echo.
echo   完成后回到千川页面刷新一次，软件右上角变成绿色「监控中」即生效。
echo.
pause
