#!/usr/bin/env bash
# ===== 知南·Echo 服务器一键部署脚本 =====
# 用法：在项目目录（含 backend/ frontend/ deploy/）执行  bash deploy_remote.sh
# 要求：Linux x86_64 / arm64，Python 3.10+，可访问外网
set -e
cd "$(dirname "$0")"

# 运行服务的账号：解析用户上传的 PDF / Office 文件，不该用 root 来做。
# 默认用系统自带的 www-data；想换账号：DEPLOY_USER=你的账号 bash deploy_remote.sh
DEPLOY_USER="${DEPLOY_USER:-www-data}"

echo "🌸 [1/6] 安装系统依赖（nginx）"
if command -v apt-get >/dev/null; then
  apt-get update -qq && apt-get install -y -qq nginx >/dev/null
elif command -v yum >/dev/null; then
  yum install -y -q nginx >/dev/null
fi

echo "🐍 [2/6] 检查 Python"
python3 --version || { echo "请先安装 Python 3.10+"; exit 1; }

echo "📦 [3/6] 创建虚拟环境并安装依赖"
python3 -m venv /opt/echo/venv 2>/dev/null || { mkdir -p /opt/echo && python3 -m venv /opt/echo/venv; }
/opt/echo/venv/bin/pip install -q --upgrade pip
/opt/echo/venv/bin/pip install -q -r backend/requirements.txt

echo "📂 [4/6] 部署代码到 /opt/echo"
mkdir -p /opt/echo
rm -rf /opt/echo/app
cp -r backend/app backend/run.py backend/requirements.txt /opt/echo/
[ -f backend/.env ] && cp backend/.env /opt/echo/.env
# 数据目录（数据库、上传的文件、日志）归运行账号所有；代码和 .env 它只需要读
mkdir -p /opt/echo/data
chown -R "$DEPLOY_USER":"$DEPLOY_USER" /opt/echo/data
chown root:"$DEPLOY_USER" /opt/echo
chmod 750 /opt/echo && chmod 640 /opt/echo/.env 2>/dev/null || true
chown -R root:"$DEPLOY_USER" /opt/echo/app /opt/echo/.env /opt/echo/frontend 2>/dev/null || true

echo "🏗 [5/6] 构建前端（服务器无 node 时跳过，使用预构建产物）"
if command -v npm >/dev/null; then
  cd frontend && npm install --silent && npm run build && cd ..
fi
if [ -d frontend/dist ]; then
  rm -rf /opt/echo/frontend && mkdir -p /opt/echo/frontend
  cp -r frontend/dist /opt/echo/frontend/dist
fi

echo "⚙️ [6/6] 配置 systemd 与 nginx"
cp deploy/nginx-standalone.conf /etc/nginx/conf.d/echo.conf 2>/dev/null || true
rm -f /etc/nginx/sites-enabled/default 2>/dev/null || true
nginx -t 2>/dev/null && systemctl reload nginx || systemctl restart nginx

cat > /etc/systemd/system/echo.service <<'UNIT'
[Unit]
Description=Zhinan Echo - Learning DDL Agent
After=network.target

[Service]
WorkingDirectory=/opt/echo
ExecStart=/opt/echo/venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
Restart=always
RestartSec=3
# 以普通账号运行（见脚本开头的 DEPLOY_USER）
User=DEPLOY_USER_PLACEHOLDER
Environment=PYTHONUNBUFFERED=1
# 截止时间、提醒档位都按本地时间算：时区必须是确定的
Environment=TZ=Asia/Shanghai

[Install]
WantedBy=multi-user.target
UNIT

sed -i "s/DEPLOY_USER_PLACEHOLDER/$DEPLOY_USER/" /etc/systemd/system/echo.service

systemctl daemon-reload
systemctl enable --now echo
sleep 3
systemctl --no-pager status echo | head -5
echo
echo "✅ 部署完成！访问 http://$(curl -s -m 3 ifconfig.me 2>/dev/null || echo '服务器IP')/"
echo "   测试账号：demo1 / echo123456"
echo "   ⚠ 演示地址目前是 HTTP。密码在网络上明文传输，正式使用前请按 deploy/nginx-https.conf.example 启用 HTTPS。"
