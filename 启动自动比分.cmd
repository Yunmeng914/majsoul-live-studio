@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "CHECK_IMPORTS=import rapidocr, onnxruntime, PIL, numpy, cv2"

if exist "%~dp0runtime\python.exe" goto :run_portable
if exist "%~dp0.venv\Scripts\python.exe" goto :check_venv
goto :detect_sys_py

:run_portable
echo [当前版本] 绿色便携版（使用内置 Python 与离线 OCR 环境）
"%~dp0runtime\python.exe" "%~dp0score_live.py" %*
goto :after_run

:check_venv
"%~dp0.venv\Scripts\python.exe" -c "%CHECK_IMPORTS%" >nul 2>nul
if not errorlevel 1 goto :run_venv
goto :detect_sys_py

:run_venv
echo [当前版本] 源码版（使用本地虚拟环境 .venv）
"%~dp0.venv\Scripts\python.exe" "%~dp0score_live.py" %*
goto :after_run

:detect_sys_py
set "SYS_PY="
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "SYS_PY=python"
if not "%SYS_PY%"=="" goto :check_sys_deps
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "SYS_PY=py -3"
if "%SYS_PY%"=="" goto :no_python

:check_sys_deps
%SYS_PY% -c "%CHECK_IMPORTS%" >nul 2>nul
if not errorlevel 1 goto :run_sys_py
goto :prompt_setup

:run_sys_py
echo [当前版本] 源码版（使用本机系统 Python）
%SYS_PY% "%~dp0score_live.py" %*
goto :after_run

:prompt_setup
echo.
echo [当前版本] 源码版（目录内不含内置 runtime，需调用本机 Python 运行）
echo 检测到本机 Python 尚未安装完整运行依赖（rapidocr / onnxruntime / opencv / pillow / numpy）。
echo 如不想配置环境，可前往 GitHub Releases 下载绿色便携版：majsoul-live-studio-win64-portable.zip
echo.
set "INSTALL_CHOICE="
set /p "INSTALL_CHOICE=是否现在自动创建本地虚拟环境 (.venv)、安装依赖并初始化 OCR 模型？[Y/n]: "
if /i "%INSTALL_CHOICE%"=="n" goto :manual_hint
if /i "%INSTALL_CHOICE%"=="no" goto :manual_hint

echo.
if exist "%~dp0.venv\Scripts\python.exe" goto :install_deps
echo [1/3] 正在创建本地虚拟环境 .venv ...
%SYS_PY% -m venv "%~dp0.venv"
if errorlevel 1 goto :setup_fail

:install_deps
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
echo [2/3] 正在安装 Python 依赖（rapidocr、onnxruntime、opencv 等，首次约需 1-3 分钟）...
"%VENV_PY%" -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
if not errorlevel 1 goto :init_ocr
echo 清华镜像源安装失败，正在切换默认官方源重试...
"%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 goto :setup_fail

:init_ocr
echo [3/3] 正在首次下载并校验 OCR 识别模型（约 15MB，后续启动无需重复下载）...
"%VENV_PY%" "%~dp0score_live.py" --init-ocr
if errorlevel 1 goto :ocr_fail

echo.
echo 环境配置完成，正在启动雀魂赛事直播导播台...
"%VENV_PY%" "%~dp0score_live.py" %*

:after_run
set "EXIT_CODE=%errorlevel%"
if not "%EXIT_CODE%"=="0" pause
exit /b %EXIT_CODE%

:no_python
echo.
echo 未检测到内置运行环境 (runtime) 或本机 Python 3.10+。
echo - 免安装使用（推荐）：前往 Releases 下载解压 majsoul-live-studio-win64-portable.zip 并双击 启动自动比分.cmd
echo - 源码运行：请安装 Python 3.10~3.13（64位，安装时勾选 Add python.exe to PATH）后重新双击本脚本。
pause
exit /b 1

:manual_hint
echo.
echo 已取消自动配置。你也可以在当前目录打开终端手动执行：
echo   pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
echo   python score_live.py
pause
exit /b 1

:ocr_fail
echo.
echo OCR 模型自动下载失败，请检查网络后重新运行本脚本，或直接使用免安装的绿色便携版。
pause
exit /b 1

:setup_fail
echo.
echo 依赖安装失败，请检查网络连接后重试，或直接使用免安装的绿色便携版。
pause
exit /b 1
