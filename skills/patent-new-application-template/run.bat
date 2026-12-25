@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

REM 查找 python 解释器
set "PY=python"
where python >nul 2>nul
if errorlevel 1 set "PY=py"
where py >nul 2>nul
if errorlevel 1 set "PY=python3"

REM 检查依赖
"%PY%" -c "import docx" >nul 2>nul
if errorlevel 1 (
    echo [提示] 未检测到 python-docx，正在安装...
    "%PY%" -m pip install python-docx
)

REM 运行（支持把 1-3 个文件拖到本脚本上；模板可选，默认用内置模板）
REM 附加 --no-bg 可去除页面底色（成品背景无色）
if "%~1"=="" (
    echo.
    echo 用法: run.bat 源文件.docx [模板.docx] [输出.docx] [--no-bg]
    echo 模板可选：不传时使用 skill 内置的「【模版】新申请.docx」
    echo --no-bg：去除页面底色，成品背景无色（默认保留模板底色）
    echo 也可以把「源文件」直接拖到本脚本图标上。
    echo.
    pause
    exit /b 1
)

"%PY%" fill_template.py %*

echo.
pause
