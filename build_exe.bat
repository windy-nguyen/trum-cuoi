@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "BUILD=%TEMP%\trumcuoi_build"

echo [1/3] Dang dong goi TrumCuoi.exe...
pyinstaller --noconfirm --clean --distpath "%BUILD%\dist" --workpath "%BUILD%\work" TrumCuoi.spec || goto loi

echo [2/3] Dang dong goi TrumCuoi-Setup.exe (chung 5 phut)...
python installer\make.py "%BUILD%\dist\TrumCuoi.exe" TrumCuoi-Setup.exe || goto loi

echo [3/3] Dua ban moi vao app...
copy /Y "%BUILD%\dist\TrumCuoi.exe" TrumCuoi.exe >nul 2>nul && goto xong
rem App dang mo: de ban moi vao ban_moi, app tu hien nut Cap nhat
if not exist ban_moi mkdir ban_moi
copy /Y "%BUILD%\dist\TrumCuoi.exe" ban_moi\TrumCuoi.exe >nul || goto loi
rmdir /s /q "%BUILD%"
echo App dang mo nen TrumCuoi.exe chua duoc thay. Ban moi nam trong ban_moi: app hien nut Cap nhat neu VERSION da tang.
exit /b 0
:xong
rmdir /s /q "%BUILD%"
echo Xong: TrumCuoi.exe va TrumCuoi-Setup.exe
exit /b 0

:loi
echo [LOI] Dong goi that bai!
pause
exit /b 1
