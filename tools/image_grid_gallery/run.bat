@echo off
REM Launch Image Grid Gallery. Optionally pass a folder: run.bat "C:\path\to\output\folder"
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0grid_gallery.py" %*
