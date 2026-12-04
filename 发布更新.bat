@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

if "%GH_TOKEN%"=="" (
  echo 先设置令牌： set GH_TOKEN=ghp_xxxxxxxx
  echo 令牌权限： repo（经典） 或 Fine-grained: Contents RW + Releases RW
  pause & exit /b 1
)
if "%GH_REPO%"=="" set GH_REPO=yjy110627/zd-license

set /p VC=versionCode（整数，如 20104）:
set /p VN=versionName（如 2.01.04）:
set /p APK=APK 路径:
set /p NOTE=更新说明:

python tools\zdrelease.py release --token %GH_TOKEN% --repo %GH_REPO% ^
  --apk "%APK%" --version-code %VC% --version-name %VN% --note "%NOTE%"

pause
