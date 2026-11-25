@echo off
rem run.bat - Windows 启动器
rem 自动定位 Python 环境、补装依赖、调用 oa_cited_download.py
rem 用法与主脚本一致：run.bat --oa OA.pdf [--dry-run] ...
setlocal enabledelayedexpansion

set "SCRIPT_DIR=%~dp0"
set "SKILL_DIR=%SCRIPT_DIR%.."
set "MAIN=%SCRIPT_DIR%oa_cited_download.py"
set "VENV=%SKILL_DIR%\.venv"

rem ---- 1. WorkBuddy managed default venv（Windows 下为 Scripts\python.exe）
set "PY=%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
if exist "%PY%" goto :deps

rem ---- 2. WorkBuddy managed 版本目录（取名称排序最高版本）
set "BASE="
for /d %%d in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do (
    if exist "%%d\python.exe" set "BASE=%%d\python.exe"
)

rem ---- 3. 系统 Python 兜底
if not defined BASE (
    where python >nul 2>nul && set "BASE=python"
)
if not defined BASE (
    where py >nul 2>nul && set "BASE=py"
)
if not defined BASE (
    echo 错误：未找到 Python。请安装 Python 3.9+（python.org）后再运行。 1>&2
    exit /b 1
)

rem ---- 用基础 Python 建 skill 本地 venv
if not exist "%VENV%\Scripts\python.exe" (
    echo 首次运行，创建虚拟环境：%VENV% 1>&2
    "%BASE%" -m venv "%VENV%"
    if errorlevel 1 (
        echo 错误：venv 创建失败，请检查 Python 安装。 1>&2
        exit /b 1
    )
)
set "PY=%VENV%\Scripts\python.exe"

:deps
rem ---- 依赖自检（缺则装到当前环境）
"%PY%" -c "import requests, pdfplumber, docx" 2>nul
if errorlevel 1 (
    echo 安装依赖：requests pdfplumber python-docx 1>&2
    "%PY%" -m pip install --quiet requests pdfplumber python-docx
    if errorlevel 1 (
        echo 错误：依赖安装失败，请检查网络或手动 pip install requests pdfplumber python-docx 1>&2
        exit /b 1
    )
)

rem ---- 转发全部参数给主脚本
"%PY%" "%MAIN%" %*
endlocal
