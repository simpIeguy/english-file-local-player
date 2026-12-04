@echo off
chcp 65001 >nul
setlocal enableextensions
cd /d "%~dp0"
set EF_HOST=0.0.0.0

echo ============================================================
echo   English File Local Player - LAN SERVER
echo   Students: open one of the addresses below in a browser.
echo   Keep this window open while the class is studying.
echo   Close this window to stop the server.
echo ============================================================
echo.

rem -- Firewall: clear stale BLOCK rules for the bundled Python, then make
rem -- sure BOTH the TCP port and runtime\python.exe are allowed (Gate 14G).
set "FW_BLOCK=0"
for /f "delims=" %%A in ('netsh advfirewall firewall show rule name=all dir=in program="%~dp0runtime\python.exe" verbose 2^>nul ^| findstr /I /C:"Action:" ^| findstr /I "Block"') do set "FW_BLOCK=1"
if "%FW_BLOCK%"=="0" goto fw_del_done
echo   Windows Firewall: removing stale BLOCK rules for runtime\python.exe...
powershell -NoProfile -Command "Start-Process netsh -ArgumentList 'advfirewall firewall delete rule name=all dir=in program=\"%~dp0runtime\python.exe\"' -Verb RunAs -WindowStyle Hidden -Wait" >nul 2>&1
:fw_del_done

netsh advfirewall firewall show rule name="English File Player LAN" >nul 2>&1
if not errorlevel 1 goto fw_port_ready
echo   Windows Firewall: opening port 8765 for all network profiles.
echo   A Windows "Allow changes?" prompt will appear - click Yes.
powershell -NoProfile -Command "Start-Process netsh -ArgumentList 'advfirewall firewall add rule name=\"English File Player LAN\" dir=in action=allow protocol=TCP localport=8765 profile=any' -Verb RunAs -WindowStyle Hidden -Wait"
:fw_port_ready

netsh advfirewall firewall show rule name="English File Player LAN (Python)" >nul 2>&1
if not errorlevel 1 goto fw_prog_ready
echo   Windows Firewall: allowing runtime\python.exe on all network profiles.
powershell -NoProfile -Command "Start-Process netsh -ArgumentList 'advfirewall firewall add rule name=\"English File Player LAN (Python)\" dir=in action=allow program=\"%~dp0runtime\python.exe\" profile=any' -Verb RunAs -WindowStyle Hidden -Wait"
:fw_prog_ready

netsh advfirewall firewall show rule name="English File Player LAN" >nul 2>&1
if errorlevel 1 goto fw_warn
netsh advfirewall firewall show rule name="English File Player LAN (Python)" >nul 2>&1
if errorlevel 1 goto fw_warn
echo   Windows Firewall: TCP 8765 and runtime\python.exe are allowed.
echo.
goto fw_done
:fw_warn
echo [!] WARNING: Port 8765 is still NOT open in Windows Firewall.
echo     Right-click Start_LAN_Server.bat and choose "Run as administrator" ONCE
echo     to let phones and tablets on the Wi-Fi network connect.
echo.
:fw_done

echo   Open one of these addresses on the students' devices:
echo.
".\runtime\python.exe" -c "import socket,ipaddress; seen=set(i[4][0] for i in socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET)); seen.update(socket.gethostbyname_ex(socket.gethostname())[2]); seen={ip for ip in seen if not ip.startswith('127.')}; virt=lambda ip: ip.startswith('169.254.') or (ip.startswith('172.') and int(ip.split('.')[1]) in range(16,32)); rank=lambda ip: 2 if virt(ip) else (0 if ip.startswith('192.168.') or ip.startswith('10.') else 1); order=lambda ip: (rank(ip), ipaddress.IPv4Address(ip)); print(chr(10).join('  http://'+ip+':8765'+('   (virtual/VPN?)' if virt(ip) else '') for ip in sorted(seen,key=order)) or '  (no LAN address found - is the network cable plugged in?)')"

echo.
echo   Local (this computer): http://127.0.0.1:8765
echo.
echo Starting server on 0.0.0.0:8765 ...
echo.

rem -- Open the teacher's own browser once the server is listening (up to 15 s).
start "" /b ".\runtime\python.exe" -c "import time,urllib.request,webbrowser; end=time.time()+15; code='while time.time()<end:\n try:\n  if urllib.request.urlopen(u,timeout=1).status==200: break\n except Exception: time.sleep(0.3)'; exec(code, {'time':time,'urllib':urllib,'end':end,'u':'http://127.0.0.1:8765/api/setup/status'}); webbrowser.open('http://127.0.0.1:8765')"

".\runtime\python.exe" -m uvicorn src.server:app --host 0.0.0.0 --port 8765 --log-level warning

echo.
echo Server stopped.
endlocal