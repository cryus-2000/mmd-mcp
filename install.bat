@echo off
rem Double-click to set up mmd-mcp and register it with Claude Code / Claude Desktop / Codex.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
pause
