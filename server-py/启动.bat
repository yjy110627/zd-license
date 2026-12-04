@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  zd-license 自建授权服务
echo  首次运行会生成 zd.env（密钥/口令都在里面）
echo ============================================
python run.py %1
pause
