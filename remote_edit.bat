@echo off
rem Edit Nocturne from the Claude mobile app (Claude Code Remote Control).
rem Keep this window open while working from the phone.
title Nocturne Remote Control
cd /d "%~dp0"
"%USERPROFILE%\.local\bin\claude.exe" remote-control --name "Nocturne" --permission-mode default %*
pause