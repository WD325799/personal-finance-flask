# -*- coding: utf-8 -*-
"""一键把「个人财务记账系统」部署到 Linux 云服务器（Ubuntu/Debian 或 CentOS 系）。

在本地运行，通过 SSH 登录服务器，自动完成：
  1. 检测系统、安装 python3-venv 与 nginx
  2. 上传 app.py / web/ / backup.py / requirements-server.txt 到 /opt/finance
  3. 建虚拟环境装依赖（Flask + gunicorn）
  4. 写 systemd 服务（gunicorn -w 1 --threads 8，带 FV_PASSWORD），开机自启
  5. 配 nginx 反向代理（80 → 127.0.0.1:8000）
  6. 配每日 3 点自动备份（/etc/cron.d/finance）
  7. 自检：本机 8000 端口接口 200、80 端口页面 200

用法：
  py -3.14 deploy_server.py --host 1.2.3.4 --user root --password 你的密码 \
        --app-password 网站登录口令 [--port 22] [--skip-upload-db]

可选：--upload-db 把本地 data/finance.db 一起传上去（默认不传，服务器从空白开始）。
"""
import argparse
import os
import posixpath
import sys
import time

try:
    import paramiko
except ImportError:
    raise SystemExit("缺少 paramiko：先执行  py -3.14 -m pip install paramiko")

BASE = os.path.dirname(os.path.abspath(__file__))
REMOTE = "/opt/finance"
SERVICE = "/etc/systemd/system/finance.service"
NGINX_SITE = "/etc/nginx/sites-available/finance"


def log(msg):
    print(msg, flush=True)


def run(cli, cmd, check=True, quiet=False, timeout=600):
    """在服务器上执行命令，返回 (退出码, 输出)。"""
    if not quiet:
        log("  $ " + cmd.split("\n")[0][:120])
    chan = cli.get_transport().open_session()
    chan.settimeout(timeout)
    chan.exec_command(cmd)
    out = b""
    while True:
        if chan.recv_ready():
            out += chan.recv(65536)
        if chan.recv_stderr_ready():
            out += chan.recv_stderr(65536)
        if chan.exit_status_ready():
            break
        time.sleep(0.05)
    code = chan.recv_exit_status()
    text = out.decode("utf-8", "replace").strip()
    if check and code != 0:
        log(text)
        raise SystemExit("命令失败（退出码 %d）：%s" % (code, cmd.split("\n")[0]))
    return code, text


def put_text(sftp, path, text, mode=0o644):
    with sftp.file(path, "w") as f:
        f.write(text)
    sftp.chmod(path, mode)


def put_dir(sftp, local_dir, remote_dir, cli):
    run(cli, "mkdir -p '%s'" % remote_dir, quiet=True)
    for name in sorted(os.listdir(local_dir)):
        lp = os.path.join(local_dir, name)
        rp = posixpath.join(remote_dir, name)
        if os.path.isdir(lp):
            put_dir(sftp, lp, rp, cli)
        else:
            sftp.put(lp, rp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=22)
    ap.add_argument("--user", default="root")
    ap.add_argument("--password", required=True)
    ap.add_argument("--app-password", required=True, help="网站登录口令（FV_PASSWORD）")
    ap.add_argument("--app-user", default="admin")
    ap.add_argument("--upload-db", action="store_true", help="把本地 data/finance.db 一起上传")
    ap.add_argument("--domain", default="", help="有域名时填上，nginx server_name 用它")
    args = ap.parse_args()

    log("① 连接 %s@%s:%d" % (args.user, args.host, args.port))
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(hostname=args.host, port=args.port, username=args.user,
                password=args.password, timeout=20)
    sftp = cli.open_sftp()

    _, osrel = run(cli, "cat /etc/os-release 2>/dev/null | head -3", check=False, quiet=True)
    log("  系统：" + osrel.replace("\n", " | ")[:100])
    is_deb = "ubuntu" in osrel.lower() or "debian" in osrel.lower()

    log("② 安装 python3-venv / nginx")
    if is_deb:
        run(cli, "export DEBIAN_FRONTEND=noninteractive; "
                 "apt-get update -qq && apt-get install -y -qq python3 python3-venv python3-pip nginx "
                 "curl ca-certificates >/dev/null 2>&1", timeout=900)
    else:
        run(cli, "dnf install -y -q python3 python3-pip nginx curl >/dev/null 2>&1 || "
                 "yum install -y -q python3 python3-pip nginx curl >/dev/null 2>&1", timeout=900)

    log("③ 上传代码到 %s" % REMOTE)
    run(cli, "mkdir -p %s/data/backup" % REMOTE, quiet=True)
    for f in ("app.py", "backup.py", "requirements-server.txt"):
        sftp.put(os.path.join(BASE, f), posixpath.join(REMOTE, f))
        log("  ↑ " + f)
    put_dir(sftp, os.path.join(BASE, "web"), posixpath.join(REMOTE, "web"), cli)
    log("  ↑ web/（index.html、css、js）")
    if args.upload_db and os.path.exists(os.path.join(BASE, "data", "finance.db")):
        sftp.put(os.path.join(BASE, "data", "finance.db"), posixpath.join(REMOTE, "data", "finance.db"))
        log("  ↑ data/finance.db（把本地账目一起搬上去）")

    log("④ 建虚拟环境、装依赖")
    run(cli, "cd %s && (test -d .venv || python3 -m venv .venv)" % REMOTE, timeout=300)
    run(cli, "cd %s && .venv/bin/pip install -q --upgrade pip && "
             ".venv/bin/pip install -q -r requirements-server.txt" % REMOTE, timeout=900)
    _, pyver = run(cli, "cd %s && .venv/bin/python -V" % REMOTE, quiet=True)
    log("  Python：" + pyver)

    log("⑤ 写 systemd 服务并启动")
    unit = """[Unit]
Description=Personal Finance (Flask + gunicorn)
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory={root}
Environment="FV_HOST=127.0.0.1"
Environment="FV_PORT=8000"
Environment="FV_USER={user}"
Environment="FV_PASSWORD={pwd}"
ExecStart={root}/.venv/bin/gunicorn -w 1 --threads 8 -b 127.0.0.1:8000 --timeout 60 app:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
""".format(root=REMOTE, user=args.app_user, pwd=args.app_password)
    put_text(sftp, SERVICE, unit)
    run(cli, "systemctl daemon-reload && systemctl enable -q finance >/dev/null 2>&1; "
             "systemctl restart finance", quiet=True)
    time.sleep(4)
    code, status = run(cli, "systemctl is-active finance", check=False, quiet=True)
    log("  服务状态：" + status)
    if status.strip() != "active":
        _, jl = run(cli, "journalctl -u finance -n 30 --no-pager", check=False, quiet=True)
        log(jl)
        raise SystemExit("服务没起来，看上面的日志")

    log("⑥ 配置 nginx 反向代理")
    nginx_conf = """server {{
    listen 80;
    listen [::]:80;
    server_name {name};

    client_max_body_size 12m;

    location / {{
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }}
}}
""".format(name=args.domain or "_")
    if is_deb:
        put_text(sftp, NGINX_SITE, nginx_conf)
        run(cli, "ln -sf %s /etc/nginx/sites-enabled/finance && rm -f /etc/nginx/sites-enabled/default" % NGINX_SITE)
        run(cli, "nginx -t && systemctl reload nginx", quiet=True)
    else:
        put_text(sftp, "/etc/nginx/conf.d/finance.conf", nginx_conf)
        # CentOS 的 nginx 默认 server 块会抢 80，把它注释掉
        run(cli, "sed -i 's/^\\s*listen\\s\\+80\\s*;/#&/' /etc/nginx/nginx.conf || true", check=False, quiet=True)
        run(cli, "nginx -t && systemctl enable -q nginx >/dev/null 2>&1; systemctl restart nginx", quiet=True)

    log("⑦ 配上每日 3 点备份")
    cron = "0 3 * * * root cd %s && %s/.venv/bin/python backup.py >> /var/log/finance-backup.log 2>&1\n" % (REMOTE, REMOTE)
    put_text(sftp, "/etc/cron.d/finance", cron)

    log("⑧ 自检")
    code, t = run(cli, "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/meta", check=False, quiet=True)
    log("  后端 /api/meta → HTTP " + t)
    code, t2 = run(cli, "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/", check=False, quiet=True)
    log("  nginx 首页 → HTTP " + t2 + "（401 表示口令已生效，正常）")
    code, t3 = run(cli, "curl -s -u '%s:%s' -o /dev/null -w '%%{http_code}' http://127.0.0.1/api/meta"
                  % (args.app_user, args.app_password), check=False, quiet=True)
    log("  带口令访问 /api/meta → HTTP " + t3)
    _, disk = run(cli, "df -h / | tail -1", check=False, quiet=True)
    log("  磁盘：" + disk)

    sftp.close()
    cli.close()
    log("\n完成。浏览器打开： http://%s/" % args.host)
    log("登录账号：%s    口令：%s" % (args.app_user, args.app_password))
    log("如果打不开，检查云厂商控制台「防火墙/安全组」是否放行了 80 端口。")


if __name__ == "__main__":
    main()
