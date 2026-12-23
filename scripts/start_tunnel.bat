@echo off
REM ------------------------------------------------------------------
REM  Opens a free Cloudflare "quick tunnel" so n8n Cloud can reach the
REM  REMINDER API only (port 5001). The dashboard (port 5000) is NOT shared.
REM
REM  In the text that appears, find the line with an address like:
REM      https://some-random-words.trycloudflare.com
REM  Copy it into n8n: Settings node > tunnel_url
REM
REM  The address CHANGES every time this window is restarted.
REM  Keep this window open while you want reminders to work.
REM ------------------------------------------------------------------
cloudflared tunnel --url http://127.0.0.1:5001
pause
