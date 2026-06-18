@echo off
REM 启动 DTB/DTBO 解析与对比工具 (无需安装依赖)
cd /d "%~dp0"
pythonw dtb_gui.py
if errorlevel 1 (
  echo.
  echo 启动失败, 改用 python 运行以查看错误信息:
  python dtb_gui.py
  pause
)
