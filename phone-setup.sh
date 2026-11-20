#!/usr/bin/env bash
# Sets up find.admou.se behind nginx: your own homefind UI on your phone (see homefind/phone.py).
# homefind keeps an ssh tunnel open from this server's 127.0.0.1:8766 to the PC it runs on; nginx
# passes the phone's requests into it. homefind itself turns away any browser without the private
# link's cookie, and nginx also never passes on what only the Firefox helper on the PC asks for.
# Run on the server as root:  sudo bash phone-setup.sh
# Safe to re-run.
set -euo pipefail

DOMAIN=find.admou.se
PORT=8766  # [phone] port in config.toml

[ "$(id -u)" -eq 0 ] || { echo "run with sudo" >&2; exit 1; }

echo "==> Configuring nginx"
# Not rewritten on a re-run: certbot adds its HTTPS settings to this file.
if [ ! -e /etc/nginx/sites-available/phone ]; then
cat > /etc/nginx/sites-available/phone <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name ${DOMAIN};
    access_log off;  # the private link is in its first request

    add_header X-Robots-Tag "noindex, nofollow" always;
    add_header Strict-Transport-Security "max-age=31536000" always;
    gzip on;
    gzip_types application/json text/javascript;

    location = /robots.txt { default_type text/plain; return 200 "User-agent: *\nDisallow: /\n"; }
    # Only for the Firefox helper on the PC (web.HELPER_ONLY): your profile from apply.toml above all.
    location ~ ^/(homefind\.user\.js|api/(apply-profile|is24-sync|apply-hello|apply-report|is24-messages))\$ { return 404; }
    location / {
        proxy_pass http://127.0.0.1:${PORT};
        proxy_set_header Host \$host;
        proxy_http_version 1.1;
        proxy_read_timeout 60s;
        error_page 502 504 = @away;
    }
    location @away {  # no tunnel: homefind isn't running, or the PC is off or asleep
        default_type text/plain;
        return 503 "homefind isn't reachable right now: is the PC on, and homefind --loop running?\n";
    }
}
EOF
fi
ln -sf /etc/nginx/sites-available/phone /etc/nginx/sites-enabled/phone
nginx -t
systemctl reload nginx

echo "==> Getting TLS certificate"
certbot --nginx -d "$DOMAIN" --redirect --keep-until-expiring

echo
echo "Done. Open the link that  python3 -m homefind --phone  prints, on your phone."
