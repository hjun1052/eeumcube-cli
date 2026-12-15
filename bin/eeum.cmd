@echo off
setlocal
set ROOT=%~dp0..
python "%ROOT%\eeumcube_cli\__main__.py" %*
