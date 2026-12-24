#!/bin/sh
set -eu

mkdir -p /etc/nginx/conf.d

cat <<'EOF' > /etc/nginx/conf.d/default.conf

map $http_cf_connecting_ip $xiaoan_real_ip_1 {
    ""      $http_x_real_ip;
    default $http_cf_connecting_ip;
}
map $xiaoan_real_ip_1 $xiaoan_client_ip {
    ""      $binary_remote_addr;
    default $xiaoan_real_ip_1;
}
map $http_x_forwarded_proto $xiaoan_fwd_proto {
    ""      $scheme;
    default $http_x_forwarded_proto;
}
map $http_user_agent $xiaoan_bad_ua {
    default 0;
    "" 1;
    ~*(?:sqlmap|nikto|nessus|masscan|zgrab|gobuster|dirbuster|wpscan|acunetix|nuclei|python-requests|scrapy|curl|wget|headlesschrome) 1;
}

limit_req_zone $xiaoan_client_ip zone=xiaoan_auth_limit:10m rate=12r/m;
limit_req_zone $xiaoan_client_ip zone=xiaoan_api_limit:10m rate=180r/m;
limit_req_zone $xiaoan_client_ip zone=xiaoan_media_limit:10m rate=600r/m;

server {
    listen 80;
    listen [::]:80;
    server_name _;

    server_tokens off;
    client_max_body_size 320m;

    # Block common vulnerability scanners and sensitive file probes
    location ~* (?:/\.(?:env|git|svn|hg)|wp-admin|wp-login\.php|phpinfo|phpmyadmin|\.(?:db|sqlite3?|key|pem|bak)$) {
        return 403;
    }

    location = /robots.txt {
        default_type text/plain;
        return 200 "User-agent: *\nDisallow: /\n";
    }

    # Block obvious scraper/scanner user agents on API endpoints
    location ^~ /api/auth/ {
        if ($xiaoan_bad_ua) { return 403; }
        limit_req zone=xiaoan_auth_limit burst=10 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $xiaoan_client_ip;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $xiaoan_fwd_proto;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_read_timeout 60s;
    }

    location ^~ /api/public-ref/ {
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $xiaoan_fwd_proto;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 180s;
    }

    location ~ ^/api/gallery/(?:thumb|image|media)$ {
        if ($xiaoan_bad_ua) { return 403; }
        limit_req zone=xiaoan_media_limit burst=120 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $xiaoan_client_ip;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $xiaoan_fwd_proto;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_buffering on;
        proxy_buffer_size 64k;
        proxy_buffers 16 64k;
        proxy_read_timeout 120s;
    }

    location ^~ /api/ {
        if ($xiaoan_bad_ua) { return 403; }
        limit_req zone=xiaoan_api_limit burst=60 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $xiaoan_client_ip;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $xiaoan_fwd_proto;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_buffering off;
        proxy_request_buffering off;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }

    location /assets/ {
        root /app/skills/xiaoan-image/assets/prompt-studio;
        expires 30d;
        add_header Cache-Control "public, immutable" always;
        add_header X-Content-Type-Options "nosniff" always;
        add_header X-Frame-Options "DENY" always;
        add_header Referrer-Policy "no-referrer" always;
        add_header X-Robots-Tag "noindex, nofollow, noarchive" always;
    }

    location / {
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $xiaoan_client_ip;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $xiaoan_fwd_proto;
        proxy_set_header X-Forwarded-Host $http_host;
    }
}
EOF

# The Debian package ships a catch-all site that shadows the application vhost.
rm -f /etc/nginx/sites-enabled/default
