#!/usr/bin/env bash
set -Eeuo pipefail

APP_NAME="xiaoan-studio"
DEFAULT_IMAGE="ghcr.io/yukkcat/klong-studio:latest"
REPO_URL="https://github.com/yukkcat/klong-studio.git"

log() { printf '\033[1;36m[xiaoan-studio]\033[0m %s\n' "$*"; }
ok()  { printf '\033[1;32m[xiaoan-studio]\033[0m %s\n' "$*"; }
warn(){ printf '\033[1;33m[xiaoan-studio]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[xiaoan-studio] 错误:\033[0m %s\n' "$*" >&2; exit 1; }

has_tty() { ( : < /dev/tty ) > /dev/tty 2>/dev/null; }
valid_port() { [[ "$1" =~ ^[0-9]{1,5}$ ]] && (( 1 <= 10#$1 && 10#$1 <= 65535 )); }

prompt_value() {
  local label="$1" default="${2:-}" answer=""
  if [[ -n "$default" ]]; then
    printf '%s [%s]: ' "$label" "$default" > /dev/tty
  else
    printf '%s: ' "$label" > /dev/tty
  fi
  IFS= read -r answer < /dev/tty || true
  printf '%s' "${answer:-$default}"
}

usage() {
  cat <<'EOF'
小安工作台 一键部署与更新脚本

用法:
  bash deploy/install.sh [动作] [选项]

动作 (不传参数进入交互式菜单):
  menu          打开交互式命令行菜单
  install       一键安装并启动服务
  update        一键拉取最新镜像或代码并无缝重启
  restart       重启已部署服务
  stop          停止服务 (保留配置与数据)
  status        查看容器或本地进程运行状态
  logs          查看实时运行日志
  uninstall     停止并移除容器部署

选项:
  --mode MODE           部署形态: docker (服务器/1Panel推荐) 或 local (本机Python联动CLI)
  --install-dir DIR     安装目录 (Docker 默认 /opt/xiaoan-studio，本机默认 ~/xiaoan-studio)
  --port PORT           监听端口 (默认: 8765)
  --bind HOST           绑定地址: 127.0.0.1 (反代推荐) 或 0.0.0.0 (直连访问)
  --image IMAGE         自定义镜像地址 (默认: ghcr.io/yukkcat/klong-studio:latest)
  --non-interactive     免交互模式，直接使用参数或已保存配置执行
  -h, --help            查看帮助信息
EOF
}

env_value() {
  local file="$1" key="$2"
  [[ -f "$file" ]] || return 0
  awk -F= -v k="$key" '$1 == k {sub(/^[^=]*=/, ""); sub(/\r$/, ""); print; exit}' "$file"
}

write_compose_files() {
  local dir="$1" bind_addr="$2" port="$3" image="$4"
  mkdir -p "$dir"
  cat > "$dir/.env" <<EOF
KLONG_STUDIO_MODE=docker
KLONG_STUDIO_BIND=${bind_addr}
KLONG_STUDIO_PORT=${port}
KLONG_STUDIO_IMAGE=${image}
XIAOAN_S3_ENDPOINT=
XIAOAN_S3_REGION=us-east-1
XIAOAN_S3_BUCKET=xiaoan-media
XIAOAN_S3_ACCESS_KEY=
XIAOAN_S3_SECRET_KEY=
XIAOAN_PUBLIC_BASE_URL=
EOF
  chmod 600 "$dir/.env" 2>/dev/null || true

  cat > "$dir/docker-compose.yml" <<'EOF'
services:
  xiaoan-studio:
    image: ${XIAOAN_STUDIO_IMAGE:-${KLONG_STUDIO_IMAGE:-ghcr.io/yukkcat/klong-studio:latest}}
    container_name: xiaoan-studio
    ports:
      - "${KLONG_STUDIO_BIND:-127.0.0.1}:${KLONG_STUDIO_PORT:-8765}:80"
    environment:
      XIAOAN_S3_ENDPOINT: ${XIAOAN_S3_ENDPOINT:-}
      XIAOAN_S3_REGION: ${XIAOAN_S3_REGION:-us-east-1}
      XIAOAN_S3_BUCKET: ${XIAOAN_S3_BUCKET:-xiaoan-media}
      XIAOAN_S3_ACCESS_KEY: ${XIAOAN_S3_ACCESS_KEY:-}
      XIAOAN_S3_SECRET_KEY: ${XIAOAN_S3_SECRET_KEY:-}
      XIAOAN_PUBLIC_BASE_URL: ${XIAOAN_PUBLIC_BASE_URL:-}
    restart: unless-stopped
EOF
}

wait_http_ready() {
  local url="$1" tries=25
  for ((i = 1; i <= tries; i++)); do
    if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}

print_reverse_proxy_tip() {
  local port="$1"
  cat <<EOF

--------------------------------------------------------
1Panel / OpenResty / Nginx 反向代理推荐配置 (防生图超时断连):
  代理地址: http://127.0.0.1:${port}
  请在站点反向代理配置中加入长超时参数:
    proxy_connect_timeout 60s;
    proxy_send_timeout 600s;
    proxy_read_timeout 600s;
--------------------------------------------------------
EOF
}

do_docker_install() {
  local dir="$1" bind_addr="$2" port="$3" image="$4"
  command -v docker >/dev/null 2>&1 || die "未检测到 docker，请先安装 Docker 或在 1Panel 应用商店安装 Docker"
  docker compose version >/dev/null 2>&1 || die "当前 Docker 不支持 docker compose v2"

  write_compose_files "$dir" "$bind_addr" "$port" "$image"
  log "正在拉取镜像: ${image}"
  (cd "$dir" && docker compose --env-file .env pull)
  log "正在启动容器服务..."
  (cd "$dir" && docker compose --env-file .env up -d)

  local check_host="${bind_addr}"
  [[ "$check_host" == "0.0.0.0" ]] && check_host="127.0.0.1"
  if wait_http_ready "http://${check_host}:${port}/"; then
    ok "部署成功！访问地址: http://${check_host}:${port}"
  else
    warn "容器已启动，请通过 docker compose logs 检查状态: ${dir}"
  fi
  print_reverse_proxy_tip "$port"
}

do_local_install() {
  local dir="$1" port="$2"
  command -v git >/dev/null 2>&1 || die "未检测到 git，请先安装 Git"
  command -v python3 >/dev/null 2>&1 || die "未检测到 python3 (需 Python 3.10+)"

  if [[ -d "$dir/.git" ]]; then
    log "检测到已有仓库，正在同步最新代码..."
    git -C "$dir" pull --ff-only
  else
    log "正在克隆上游 Xiaoan Studio 到 ${dir}..."
    git clone "$REPO_URL" "$dir"
  fi

  mkdir -p "$HOME/.codex/skills" "$HOME/.claude/skills" "$HOME/.gemini/antigravity/skills"
  ln -sfn "$dir/skills/xiaoan-image" "$HOME/.codex/skills/xiaoan-image"
  ln -sfn "$dir/skills/xiaoan-image" "$HOME/.claude/skills/xiaoan-image"
  ln -sfn "$dir/skills/xiaoan-image" "$HOME/.gemini/antigravity/skills/xiaoan-image"
  ok "已自动将 xiaoan-image 技能挂载至 Codex / Claude Code / Antigravity 全局目录"

  log "正在后台启动本地小安工作台 (端口 ${port})..."
  nohup python3 "$dir/skills/xiaoan-image/scripts/prompt_studio.py" --port "$port" --no-browser >"$dir/studio.log" 2>&1 &
  if wait_http_ready "http://127.0.0.1:${port}/api/health"; then
    ok "本地工作台已启动: http://127.0.0.1:${port}"
  else
    warn "进程已拉起，日志位于: ${dir}/studio.log"
  fi
}

do_update() {
  local dir="$1"
  if [[ -f "$dir/docker-compose.yml" ]]; then
    log "检测到 Docker 部署目录 ${dir}，正在拉取最新镜像并无缝重建..."
    (cd "$dir" && docker compose --env-file .env pull && docker compose --env-file .env up -d)
    local p
    p="$(env_value "$dir/.env" "KLONG_STUDIO_PORT")"
    ok "一键更新完成！当前端口: ${p:-8765}"
  elif [[ -d "$dir/.git" ]]; then
    log "检测到本地源码目录 ${dir}，正在拉取最新提交..."
    git -C "$dir" pull --ff-only
    ok "代码与内置前端产物已更新至最新版！重启本地 prompt_studio.py 即可生效。"
  else
    die "在 ${dir} 未找到已安装的 docker-compose.yml 或 Git 仓库，请通过 --install-dir 指定路径"
  fi
}

main() {
  local action="" mode="" install_dir="" port="" bind_addr="" image="" non_interactive=0

  while (($# > 0)); do
    case "$1" in
      menu|install|update|restart|stop|status|logs|uninstall)
        action="$1"; shift ;;
      --mode)
        mode="${2:-}"; shift 2 ;;
      --install-dir)
        install_dir="${2:-}"; shift 2 ;;
      --port)
        port="${2:-}"; shift 2 ;;
      --bind)
        bind_addr="${2:-}"; shift 2 ;;
      --image)
        image="${2:-}"; shift 2 ;;
      --non-interactive)
        non_interactive=1; shift ;;
      -h|--help)
        usage; exit 0 ;;
      *)
        die "未知参数: $1 (使用 --help 查看说明)" ;;
    esac
  done

  if [[ -z "$action" ]]; then
    if (( non_interactive == 1 )) || ! has_tty; then
      action="install"
    else
      action="menu"
    fi
  fi

  if [[ "$action" == "menu" ]]; then
    printf '\n========================================================\n' > /dev/tty
    printf '  小安工作台 一键部署与维护管理\n' > /dev/tty
    printf '========================================================\n' > /dev/tty
    printf '  1) 一键安装部署 (Docker 容器版 - 推荐服务器 / 1Panel / NAS)\n' > /dev/tty
    printf '  2) 一键安装启动 (本机 Python 版 - 联动 Codex / Claude / Antigravity)\n' > /dev/tty
    printf '  3) 一键无缝更新至最新版 (自动识别 Docker 或本机源码)\n' > /dev/tty
    printf '  4) 查看服务运行状态\n' > /dev/tty
    printf '  5) 查看实时日志\n' > /dev/tty
    printf '  6) 重启服务\n' > /dev/tty
    printf '  7) 停止并移除容器服务\n' > /dev/tty
    printf '  0) 退出\n' > /dev/tty
    printf '--------------------------------------------------------\n' > /dev/tty
    local choice
    choice="$(prompt_value "请输入数字选择" "1")"
    case "$choice" in
      1) action="install"; mode="docker" ;;
      2) action="install"; mode="local" ;;
      3) action="update" ;;
      4) action="status" ;;
      5) action="logs" ;;
      6) action="restart" ;;
      7) action="uninstall" ;;
      0) exit 0 ;;
      *) die "无效选项: $choice" ;;
    esac
  fi

  case "$action" in
    install)
      mode="${mode:-docker}"
      if [[ "$mode" == "docker" ]]; then
        local def_dir="/opt/xiaoan-studio"
        [[ "$(uname -s)" == "Darwin" ]] && def_dir="$HOME/xiaoan-studio-docker"
        if (( non_interactive == 0 )) && has_tty; then
          install_dir="${install_dir:-$(prompt_value "安装目录" "$def_dir")}"
          port="${port:-$(prompt_value "监听端口" "8765")}"
          printf '绑定范围: 1) 127.0.0.1 (配合 1Panel/Nginx 反代推荐)  2) 0.0.0.0 (直接按 IP:端口 访问)\n' > /dev/tty
          local b_choice
          b_choice="$(prompt_value "选择绑定范围" "1")"
          if [[ "$b_choice" == "2" ]]; then bind_addr="${bind_addr:-0.0.0.0}"; else bind_addr="${bind_addr:-127.0.0.1}"; fi
          image="${image:-$(prompt_value "容器镜像地址" "$DEFAULT_IMAGE")}"
        else
          install_dir="${install_dir:-$def_dir}"
          port="${port:-8765}"
          bind_addr="${bind_addr:-127.0.0.1}"
          image="${image:-$DEFAULT_IMAGE}"
        fi
        valid_port "$port" || die "端口号无效: $port"
        do_docker_install "$install_dir" "$bind_addr" "$port" "$image"
      elif [[ "$mode" == "local" ]]; then
        local def_local="$HOME/xiaoan-studio"
        if (( non_interactive == 0 )) && has_tty; then
          install_dir="${install_dir:-$(prompt_value "克隆安装目录" "$def_local")}"
          port="${port:-$(prompt_value "本地工作台端口" "8765")}"
        else
          install_dir="${install_dir:-$def_local}"
          port="${port:-8765}"
        fi
        valid_port "$port" || die "端口号无效: $port"
        do_local_install "$install_dir" "$port"
      else
        die "不支持的 --mode: $mode (可选 docker 或 local)"
      fi
      ;;
    update)
      if [[ -z "$install_dir" ]]; then
        for cand in "/AI/studio" "/opt/xiaoan-studio" "$PWD" "$HOME/xiaoan-studio"; do
          if [[ -f "$cand/docker-compose.yml" || -d "$cand/.git" ]]; then
            install_dir="$cand"; break
          fi
        done
      fi
      if [[ -z "$install_dir" ]] && (( non_interactive == 0 )) && has_tty; then
        install_dir="$(prompt_value "请输入已安装目录路径" "/opt/xiaoan-studio")"
      fi
      do_update "${install_dir:-/opt/xiaoan-studio}"
      ;;
    status)
      install_dir="${install_dir:-/opt/xiaoan-studio}"
      [[ -f "/AI/studio/docker-compose.yml" && ! -f "$install_dir/docker-compose.yml" ]] && install_dir="/AI/studio"
      if [[ -f "$install_dir/docker-compose.yml" ]]; then
        (cd "$install_dir" && docker compose ps)
      else
        docker ps --filter "name=xiaoan-studio"
      fi
      ;;
    logs)
      install_dir="${install_dir:-/opt/xiaoan-studio}"
      [[ -f "/AI/studio/docker-compose.yml" && ! -f "$install_dir/docker-compose.yml" ]] && install_dir="/AI/studio"
      (cd "$install_dir" && docker compose logs -f --tail=100)
      ;;
    restart)
      install_dir="${install_dir:-/opt/xiaoan-studio}"
      [[ -f "/AI/studio/docker-compose.yml" && ! -f "$install_dir/docker-compose.yml" ]] && install_dir="/AI/studio"
      (cd "$install_dir" && docker compose restart)
      ok "服务已重启"
      ;;
    stop)
      install_dir="${install_dir:-/opt/xiaoan-studio}"
      [[ -f "/AI/studio/docker-compose.yml" && ! -f "$install_dir/docker-compose.yml" ]] && install_dir="/AI/studio"
      (cd "$install_dir" && docker compose stop)
      ok "服务已停止"
      ;;
    uninstall)
      install_dir="${install_dir:-/opt/xiaoan-studio}"
      [[ -f "/AI/studio/docker-compose.yml" && ! -f "$install_dir/docker-compose.yml" ]] && install_dir="/AI/studio"
      if [[ -f "$install_dir/docker-compose.yml" ]]; then
        (cd "$install_dir" && docker compose down)
        ok "已移除容器服务 (配置文件保留在 ${install_dir})"
      fi
      ;;
  esac
}

main "$@"
