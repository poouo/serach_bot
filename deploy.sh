#!/usr/bin/env bash
# =============================================================================
# TG Search Bot 交互式 Docker 部署脚本
#
# 支持：
#   1. 安装：从 GHCR 拉取由 GitHub Actions 构建好的镜像，不在本机编译
#   2. 更新：显示当前版本，在线备份 SQLite 后拉取新镜像并重建容器
#   3. 卸载：可选择仅删容器、删容器+镜像、或彻底删除数据
#   4. 状态/日志：查看容器健康状态、版本、端口、数据目录和最近日志
#
# 要求：Linux/macOS 主机，已安装 Docker；无需安装 docker compose。
# 用法：sudo bash deploy.sh
# 可选环境变量：TGSEARCH_HOME、TGSEARCH_CONTAINER、TGSEARCH_IMAGE、TGSEARCH_TAG
# =============================================================================

set -u

SCRIPT_VERSION="1.0.0"
IMAGE_REPO="ghcr.io/poouo/serach_bot"
DEFAULT_TAG="latest"
CONTAINER_NAME="tgsearch"
DEFAULT_PORT="8080"
CONTAINER_PORT="8080"
STATE_FILE_NAME="deploy.state"
ENV_FILE_NAME=".env"

ENV_TMP=$(printenv TGSEARCH_CONTAINER 2>/dev/null || true)
if [ -n "$ENV_TMP" ]; then CONTAINER_NAME="$ENV_TMP"; fi
ENV_TMP=$(printenv TGSEARCH_IMAGE 2>/dev/null || true)
if [ -n "$ENV_TMP" ]; then IMAGE_REPO="$ENV_TMP"; fi
ENV_TMP=$(printenv TGSEARCH_TAG 2>/dev/null || true)
if [ -n "$ENV_TMP" ]; then DEFAULT_TAG="$ENV_TMP"; fi

if [ "$(id -u)" = "0" ]; then
  DEFAULT_INSTALL_DIR="/opt/tg-search"
else
  DEFAULT_INSTALL_DIR="$HOME/tg-search"
fi
ENV_TMP=$(printenv TGSEARCH_HOME 2>/dev/null || true)
if [ -n "$ENV_TMP" ]; then DEFAULT_INSTALL_DIR="$ENV_TMP"; fi

if [ -t 1 ]; then
  C_RESET=$(tput sgr0 2>/dev/null || true)
  C_BOLD=$(tput bold 2>/dev/null || true)
  C_RED=$(tput setaf 1 2>/dev/null || true)
  C_GREEN=$(tput setaf 2 2>/dev/null || true)
  C_YELLOW=$(tput setaf 3 2>/dev/null || true)
  C_BLUE=$(tput setaf 4 2>/dev/null || true)
else
  C_RESET=""
  C_BOLD=""
  C_RED=""
  C_GREEN=""
  C_YELLOW=""
  C_BLUE=""
fi

# ---------------------------------------------------------------- runtime state
CONTAINER_EXISTS=0
CONTAINER_RUNNING=0
RESIDUAL=0
CONTAINER_STATUS=""
HEALTH_STATUS=""
INSTALL_DIR=""
DATA_DIR=""
STATE_FILE=""
ENV_FILE=""
HOST_PORT=""
IMAGE_TAG="$DEFAULT_TAG"
RUN_USER_OPT=""
APP_VERSION=""
GENERATED_PW=0
BACKUP_FILE=""
INSTALLED_AT=""
UPDATED_AT=""
ASK_RESULT=""

ST_INSTALL_DIR=""
ST_ENV_FILE=""
ST_DATA_DIR=""
ST_PORT=""
ST_TAG=""
ST_VERSION=""
ST_INSTALLED_AT=""
ST_UPDATED_AT=""
ST_USER_OPT=""

# ------------------------------------------------------------------- helpers
hr() {
  echo "============================================================"
}

info() {
  echo "$C_BLUE[信息]$C_RESET $*"
}

ok() {
  echo "$C_GREEN[完成]$C_RESET $*"
}

warn() {
  echo "$C_YELLOW[提示]$C_RESET $*"
}

err() {
  echo "$C_RED[错误]$C_RESET $*"
}

pause() {
  if [ -t 0 ]; then
    printf '%s' "按回车返回菜单..."
    read -r PAUSE_DUMMY
  fi
}

ask() {
  ASK_LABEL=$1
  ASK_DEFAULT=$2
  if [ -n "$ASK_DEFAULT" ]; then
    printf '%s [%s]: ' "$ASK_LABEL" "$ASK_DEFAULT" >&2
  else
    printf '%s: ' "$ASK_LABEL" >&2
  fi
  read -r ASK_RESULT
  if [ -z "$ASK_RESULT" ]; then
    ASK_RESULT="$ASK_DEFAULT"
  fi
}

ask_secret() {
  ASK_LABEL=$1
  printf '%s: ' "$ASK_LABEL" >&2
  if [ -t 0 ] && command -v stty >/dev/null 2>&1; then
    stty -echo
  fi
  read -r ASK_RESULT
  if [ -t 0 ] && command -v stty >/dev/null 2>&1; then
    stty echo
  fi
  echo >&2
}

confirm() {
  CONFIRM_TEXT=$1
  CONFIRM_DEFAULT=$2
  if [ -z "$CONFIRM_DEFAULT" ]; then
    CONFIRM_DEFAULT="N"
  fi
  while true; do
    if [ "$CONFIRM_DEFAULT" = "Y" ]; then
      printf '%s [Y/n]: ' "$CONFIRM_TEXT"
    else
      printf '%s [y/N]: ' "$CONFIRM_TEXT"
    fi
    read -r CONFIRM_INPUT
    if [ -z "$CONFIRM_INPUT" ]; then
      CONFIRM_INPUT="$CONFIRM_DEFAULT"
    fi
    case "$CONFIRM_INPUT" in
      y|Y|yes|YES) return 0 ;;
      n|N|no|NO) return 1 ;;
      *) warn "请输入 y 或 n" ;;
    esac
  done
}

ask_int() {
  ASK_LABEL=$1
  ASK_DEFAULT=$2
  ASK_MIN=$3
  ASK_MAX=$4
  while true; do
    ask "$ASK_LABEL" "$ASK_DEFAULT"
    case "$ASK_RESULT" in
      *[!0-9]*)
        warn "请输入数字"
        continue
        ;;
    esac
    if [ "$ASK_RESULT" -lt "$ASK_MIN" ] || [ "$ASK_RESULT" -gt "$ASK_MAX" ]; then
      warn "请输入 $ASK_MIN 到 $ASK_MAX 之间的数字"
      continue
    fi
    break
  done
}

command_exists() {
  command -v "$1" >/dev/null 2>&1
}

require_docker() {
  if ! command_exists docker; then
    err "未找到 docker 命令。本脚本仅支持 Docker 部署，请先安装 Docker 引擎。"
    exit 1
  fi
  if ! docker info >/dev/null 2>&1; then
    err "Docker 守护进程不可用，请启动 Docker，或使用有权限的用户/加入 docker 组后重试。"
    exit 1
  fi
}

generate_password() {
  if command_exists openssl; then
    openssl rand -hex 12
    return 0
  fi
  head -c 32 /dev/urandom | tr -dc 'A-Za-z0-9' | head -c 24
}

valid_username() {
  printf '%s' "$1" | grep -Eq '^[A-Za-z0-9_.-]+$'
}

valid_password() {
  printf '%s' "$1" | grep -Eq '^[A-Za-z0-9!@%^&*()_+=.,:;?/-]+$'
}

valid_bot_token() {
  printf '%s' "$1" | grep -Eq '^[0-9]+:[A-Za-z0-9_-]+$'
}

valid_bot_username() {
  printf '%s' "$1" | grep -Eq '^[A-Za-z][A-Za-z0-9_]{2,31}$'
}

port_in_use() {
  CHECK_PORT=$1
  if command_exists ss; then
    if ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":$CHECK_PORT$"; then
      return 0
    fi
  elif command_exists netstat; then
    if netstat -ltn 2>/dev/null | awk '{print $4}' | grep -q ":$CHECK_PORT$"; then
      return 0
    fi
  fi
  return 1
}

host_ip() {
  IP_VALUE=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
  if [ -z "$IP_VALUE" ]; then
    IP_VALUE=$(ip route get 1.1.1.1 2>/dev/null | awk '{print $7; exit}' || true)
  fi
  if [ -z "$IP_VALUE" ]; then
    IP_VALUE="<服务器IP>"
  fi
  printf '%s' "$IP_VALUE"
}

load_state() {
  if [ -n "$STATE_FILE" ] && [ -f "$STATE_FILE" ]; then
    . "$STATE_FILE"
    return 0
  fi
  return 1
}

write_state() {
  if [ -z "$STATE_FILE" ]; then
    STATE_FILE="$INSTALL_DIR/deploy.state"
  fi
  {
    echo "ST_INSTALL_DIR=\"$INSTALL_DIR\""
    echo "ST_ENV_FILE=\"$ENV_FILE\""
    echo "ST_DATA_DIR=\"$DATA_DIR\""
    echo "ST_PORT=\"$HOST_PORT\""
    echo "ST_TAG=\"$IMAGE_TAG\""
    echo "ST_VERSION=\"$APP_VERSION\""
    echo "ST_INSTALLED_AT=\"$INSTALLED_AT\""
    echo "ST_UPDATED_AT=\"$UPDATED_AT\""
    echo "ST_USER_OPT=\"$RUN_USER_OPT\""
  } > "$STATE_FILE"
  chmod 600 "$STATE_FILE" 2>/dev/null || true
}

current_version() {
  VERSION_VALUE=""
  if [ "$CONTAINER_EXISTS" = "1" ]; then
    if [ "$CONTAINER_RUNNING" = "1" ]; then
      VERSION_VALUE=$(docker exec "$CONTAINER_NAME" python -c 'import app.version as v; print(v.__version__)' 2>/dev/null || true)
    fi
    if [ -z "$VERSION_VALUE" ]; then
      IMAGE_ID=$(docker inspect -f '{{.Image}}' "$CONTAINER_NAME" 2>/dev/null || true)
      if [ -n "$IMAGE_ID" ]; then
        VERSION_VALUE=$(docker image inspect -f '{{ index .Config.Labels "org.opencontainers.image.version" }}' "$IMAGE_ID" 2>/dev/null || true)
      fi
    fi
  fi
  case "$VERSION_VALUE" in
    "<no value>"|"") VERSION_VALUE="" ;;
  esac
  if [ -z "$VERSION_VALUE" ]; then
    VERSION_VALUE="$ST_VERSION"
  fi
  if [ -z "$VERSION_VALUE" ]; then
    VERSION_VALUE="未知"
  fi
  printf '%s' "$VERSION_VALUE"
}

try_residual() {
  CAND_DIR=$1
  if [ -n "$CAND_DIR" ] && [ -f "$CAND_DIR/deploy.state" ]; then
    INSTALL_DIR="$CAND_DIR"
    STATE_FILE="$INSTALL_DIR/deploy.state"
    load_state
    if [ -n "$ST_INSTALL_DIR" ]; then INSTALL_DIR="$ST_INSTALL_DIR"; fi
    STATE_FILE="$INSTALL_DIR/deploy.state"
    ENV_FILE="$INSTALL_DIR/$ENV_FILE_NAME"
    if [ -n "$ST_ENV_FILE" ]; then ENV_FILE="$ST_ENV_FILE"; fi
    DATA_DIR="$INSTALL_DIR/data"
    if [ -n "$ST_DATA_DIR" ]; then DATA_DIR="$ST_DATA_DIR"; fi
    HOST_PORT="$DEFAULT_PORT"
    if [ -n "$ST_PORT" ]; then HOST_PORT="$ST_PORT"; fi
    IMAGE_TAG="$DEFAULT_TAG"
    if [ -n "$ST_TAG" ]; then IMAGE_TAG="$ST_TAG"; fi
    RESIDUAL=1
    return 0
  fi
  return 1
}

detect_installation() {
  CONTAINER_EXISTS=0
  CONTAINER_RUNNING=0
  RESIDUAL=0
  CONTAINER_STATUS=""
  HEALTH_STATUS=""
  INSTALL_DIR=""
  DATA_DIR=""
  STATE_FILE=""
  ENV_FILE=""
  HOST_PORT=""
  IMAGE_TAG="$DEFAULT_TAG"
  RUN_USER_OPT=""

  if docker container inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
    CONTAINER_EXISTS=1
    CONTAINER_STATUS=$(docker inspect -f '{{.State.Status}}' "$CONTAINER_NAME" 2>/dev/null || true)
    if [ "$CONTAINER_STATUS" = "running" ]; then
      CONTAINER_RUNNING=1
    fi
    HEALTH_STATUS=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$CONTAINER_NAME" 2>/dev/null || true)

    INSTALL_DIR=$(docker inspect -f '{{ index .Config.Labels "com.tgsearch.install-dir" }}' "$CONTAINER_NAME" 2>/dev/null || true)
    case "$INSTALL_DIR" in "<no value>") INSTALL_DIR="" ;; esac
    LABEL_TAG=$(docker inspect -f '{{ index .Config.Labels "com.tgsearch.image-tag" }}' "$CONTAINER_NAME" 2>/dev/null || true)
    case "$LABEL_TAG" in "<no value>") LABEL_TAG="" ;; esac
    if [ -n "$LABEL_TAG" ]; then IMAGE_TAG="$LABEL_TAG"; fi
    MOUNT_DATA=$(docker inspect -f '{{ range .Mounts }}{{ if eq .Destination "/data" }}{{ .Source }}{{ end }}{{ end }}' "$CONTAINER_NAME" 2>/dev/null || true)
    case "$MOUNT_DATA" in "<no value>") MOUNT_DATA="" ;; esac
    if [ -n "$MOUNT_DATA" ]; then DATA_DIR="$MOUNT_DATA"; fi
    PORT_MAP=$(docker port "$CONTAINER_NAME" "$CONTAINER_PORT/tcp" 2>/dev/null | head -n 1 || true)
    if [ -n "$PORT_MAP" ]; then
      HOST_PORT=$(printf '%s' "$PORT_MAP" | sed 's/.*://')
    fi
    if [ -z "$INSTALL_DIR" ] && [ -n "$DATA_DIR" ]; then
      INSTALL_DIR=$(dirname "$DATA_DIR")
    fi
    if [ -z "$INSTALL_DIR" ]; then INSTALL_DIR="$DEFAULT_INSTALL_DIR"; fi
    STATE_FILE="$INSTALL_DIR/deploy.state"
    ENV_FILE="$INSTALL_DIR/$ENV_FILE_NAME"
    if [ -f "$STATE_FILE" ]; then
      load_state
      if [ -n "$ST_TAG" ]; then IMAGE_TAG="$ST_TAG"; fi
      if [ -n "$ST_PORT" ]; then HOST_PORT="$ST_PORT"; fi
      if [ -n "$ST_DATA_DIR" ]; then DATA_DIR="$ST_DATA_DIR"; fi
      if [ -n "$ST_ENV_FILE" ]; then ENV_FILE="$ST_ENV_FILE"; fi
      if [ -n "$ST_USER_OPT" ]; then RUN_USER_OPT="$ST_USER_OPT"; fi
      if [ -n "$ST_INSTALL_DIR" ]; then INSTALL_DIR="$ST_INSTALL_DIR"; fi
      if [ -n "$ST_VERSION" ]; then APP_VERSION="$ST_VERSION"; fi
    fi
    if [ -z "$HOST_PORT" ]; then HOST_PORT="$DEFAULT_PORT"; fi
    if [ -z "$DATA_DIR" ]; then DATA_DIR="$INSTALL_DIR/data"; fi
    return 0
  fi

  try_residual "$DEFAULT_INSTALL_DIR" || try_residual "$HOME/tg-search" || try_residual "$PWD"
  if [ "$RESIDUAL" = "1" ]; then
    if [ -n "$ST_INSTALLED_AT" ]; then INSTALLED_AT="$ST_INSTALLED_AT"; fi
    return 0
  fi
  return 0
}

show_menu() {
  VERSION_TEXT=$(current_version)
  hr
  echo " TG Search Bot 部署管理 v$SCRIPT_VERSION"
  echo " 镜像来源: $IMAGE_REPO （GitHub Actions 自动构建）"
  hr
  if [ "$CONTAINER_EXISTS" = "1" ]; then
    if [ "$CONTAINER_RUNNING" = "1" ]; then
      echo " 安装状态: 已安装（运行中，健康: $HEALTH_STATUS）"
    else
      echo " 安装状态: 已安装（容器未运行，状态: $CONTAINER_STATUS）"
    fi
    echo " 当前版本: $VERSION_TEXT"
    echo " 镜像标签: $IMAGE_TAG"
    echo " 访问端口: $HOST_PORT"
    echo " 安装目录: $INSTALL_DIR"
    echo " 数据目录: $DATA_DIR"
  elif [ "$RESIDUAL" = "1" ]; then
    echo " 安装状态: 未安装（检测到保留的配置/数据，可恢复安装或彻底卸载）"
    echo " 历史版本: $VERSION_TEXT"
    echo " 安装目录: $INSTALL_DIR"
    echo " 数据目录: $DATA_DIR"
  else
    echo " 安装状态: 未安装"
    echo " 默认安装目录: $DEFAULT_INSTALL_DIR"
  fi
  hr
  echo "  1) 安装"
  echo "  2) 更新"
  echo "  3) 卸载"
  echo "  4) 状态 / 日志"
  echo "  0) 退出"
  hr
  echo " 提示: 更新会先在线备份 SQLite 数据库，再拉取镜像重建容器。"
}

show_logs() {
  echo
  echo "---- 最近日志（tail 80）----"
  docker logs --tail 80 "$CONTAINER_NAME" 2>&1 || true
}

print_credentials() {
  HOST_IP_SHOW=$(host_ip)
  echo
  echo "----------------------------------------"
  echo " 后台地址: http://$HOST_IP_SHOW:$HOST_PORT"
  echo " 管理员账号: $ADMIN_USERNAME"
  if [ "$GENERATED_PW" = "1" ]; then
    INIT_PW=$(docker exec "$CONTAINER_NAME" cat /data/initial_admin_password.txt 2>/dev/null || true)
    if [ -n "$INIT_PW" ]; then
      echo " 初始管理员密码: $INIT_PW"
    else
      echo " 初始密码文件: 数据目录中的 initial_admin_password.txt（也可查看容器日志）"
    fi
    echo " 登录后请立即在「账户安全」修改密码。"
  else
    echo " 管理员密码: 你设置的值（保存在安装目录的 .env，权限 600）"
  fi
  echo "----------------------------------------"
}

pull_image() {
  info "拉取镜像 $IMAGE_REPO:$IMAGE_TAG ..."
  if docker pull "$IMAGE_REPO:$IMAGE_TAG"; then
    return 0
  fi
  warn "镜像拉取失败。私有 GHCR 包需要先登录，或先在 GitHub Actions 中构建镜像。"
  if ! confirm "是否登录 GHCR 后重试?" "Y"; then
    return 1
  fi
  printf '%s' "GitHub 用户名: "
  read -r GH_USER
  printf '%s' "GitHub Token（需要 read:packages 权限，输入不显示）: "
  if [ -t 0 ] && command -v stty >/dev/null 2>&1; then stty -echo; fi
  read -r GH_TOKEN
  if [ -t 0 ] && command -v stty >/dev/null 2>&1; then stty echo; fi
  echo
  if printf '%s' "$GH_TOKEN" | docker login ghcr.io -u "$GH_USER" --password-stdin; then
    if docker pull "$IMAGE_REPO:$IMAGE_TAG"; then
      return 0
    fi
  fi
  err "仍然无法拉取镜像。请检查：1) GitHub Actions 是否成功推送镜像；2) GHCR 包是否为 public 或 Token 权限是否正确。"
  return 1
}

prepare_data_dir() {
  RUN_USER_OPT=""
  if ! mkdir -p "$DATA_DIR" 2>/dev/null; then
    err "无法创建数据目录: $DATA_DIR"
    return 1
  fi
  if [ "$(id -u)" = "0" ]; then
    if ! chown -R 10001:10001 "$DATA_DIR" 2>/dev/null; then
      warn "无法将数据目录 chown 给容器用户 10001，请检查挂载权限。"
    fi
    return 0
  fi
  if chown -R 10001:10001 "$DATA_DIR" 2>/dev/null; then
    return 0
  fi
  if [ -w "$DATA_DIR" ]; then
    RUN_USER_OPT="--user $(id -u):$(id -g)"
    info "数据目录由当前用户拥有，容器将以 UID $(id -u) 运行。"
    return 0
  fi
  err "数据目录不可写，且无法 chown。请用 root 运行脚本，或先执行: sudo chown -R $(id -u):$(id -g) $DATA_DIR"
  return 1
}

run_container() {
  RUN_IMAGE=$1
  # shellcheck disable=SC2086
  docker run -d \
    --name "$CONTAINER_NAME" \
    --restart unless-stopped \
    --label "com.tgsearch.managed-by=deploy.sh" \
    --label "com.tgsearch.install-dir=$INSTALL_DIR" \
    --label "com.tgsearch.image-tag=$IMAGE_TAG" \
    --env-file "$ENV_FILE" \
    -p "$HOST_PORT:$CONTAINER_PORT" \
    -v "$DATA_DIR:/data" \
    $RUN_USER_OPT \
    "$RUN_IMAGE"
}

wait_healthy() {
  WAIT_COUNT=0
  while [ "$WAIT_COUNT" -lt 60 ]; do
    WAIT_STATUS=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$CONTAINER_NAME" 2>/dev/null || true)
    case "$WAIT_STATUS" in
      healthy) return 0 ;;
      unhealthy|exited|dead|"") return 1 ;;
      running)
        if docker exec "$CONTAINER_NAME" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3)" >/dev/null 2>&1; then
          return 0
        fi
        ;;
    esac
    sleep 2
    WAIT_COUNT=$((WAIT_COUNT + 1))
  done
  return 2
}

app_version() {
  APP_VER=$(docker exec "$CONTAINER_NAME" python -c 'import app.version as v; print(v.__version__)' 2>/dev/null || true)
  if [ -z "$APP_VER" ]; then
    APP_VER="未知"
  fi
  printf '%s' "$APP_VER"
}

write_new_env() {
  ENV_FILE="$INSTALL_DIR/$ENV_FILE_NAME"
  if [ -f "$ENV_FILE" ]; then
    mv "$ENV_FILE" "$ENV_FILE.bak-$(date +%Y%m%d-%H%M%S)"
    warn "已备份旧 .env 文件。"
  fi
  BOT_FLAG=0
  if [ -n "$BOT_TOKEN" ]; then
    BOT_FLAG=1
  fi
  {
    echo "# Generated by deploy.sh v$SCRIPT_VERSION at $(date '+%Y-%m-%d %H:%M:%S')"
    echo "ADMIN_USERNAME=$ADMIN_USERNAME"
    echo "ADMIN_PASSWORD=$ADMIN_PASSWORD"
    echo "BOT_ENABLED=$BOT_FLAG"
    echo "BOT_TOKEN=$BOT_TOKEN"
    echo "BOT_USERNAME=$BOT_USERNAME"
    echo "DISPLAY_TZ=$DISPLAY_TZ"
    echo "BASE_URL=$BASE_URL"
    echo "TRUST_PROXY_HEADERS=$TRUST_PROXY_HEADERS"
    echo "CRAWL_CONCURRENCY=$CRAWL_CONCURRENCY"
    echo "CRAWL_DELAY_MS=$CRAWL_DELAY_MS"
    echo "CRAWL_INTERVAL_SECONDS=$CRAWL_INTERVAL_SECONDS"
    echo "CRAWL_BACKFILL_PAGES=$CRAWL_BACKFILL_PAGES"
    echo "LOG_LEVEL=INFO"
  } > "$ENV_FILE"
  chmod 600 "$ENV_FILE" 2>/dev/null || true
}

new_install_prompts() {
  hr
  echo " 安装向导（直接回车使用默认值）"
  ask "安装目录" "$DEFAULT_INSTALL_DIR"
  INSTALL_DIR="$ASK_RESULT"
  case "$INSTALL_DIR" in
    /*) ;;
    *) INSTALL_DIR="$PWD/$INSTALL_DIR" ;;
  esac
  if ! mkdir -p "$INSTALL_DIR" 2>/dev/null; then
    err "无法创建安装目录: $INSTALL_DIR"
    return 1
  fi
  INSTALL_DIR=$(cd "$INSTALL_DIR" && pwd)
  STATE_FILE="$INSTALL_DIR/deploy.state"
  ENV_FILE="$INSTALL_DIR/$ENV_FILE_NAME"
  if [ -f "$STATE_FILE" ]; then
    warn "该目录已有部署配置，请使用「恢复安装」或先彻底卸载。"
    return 1
  fi

  ask "数据目录（SSD 上更佳）" "$INSTALL_DIR/data"
  DATA_DIR="$ASK_RESULT"
  case "$DATA_DIR" in
    /*) ;;
    *) DATA_DIR="$PWD/$DATA_DIR" ;;
  esac
  if [ -e "$DATA_DIR" ] && [ -n "$(ls -A "$DATA_DIR" 2>/dev/null)" ]; then
    warn "数据目录已存在且非空，将复用其中的数据。"
    warn "如果其中已有数据库，管理员账号/密码以原数据库为准；.env 里的 ADMIN_PASSWORD 只在首次初始化时生效。"
    if ! confirm "继续使用该数据目录?" "Y"; then return 1; fi
  fi
  if ! mkdir -p "$DATA_DIR" 2>/dev/null; then
    err "无法创建数据目录: $DATA_DIR"
    return 1
  fi
  DATA_DIR=$(cd "$DATA_DIR" && pwd)

  while true; do
    ask "宿主机访问端口" "$DEFAULT_PORT"
    HOST_PORT="$ASK_RESULT"
    case "$HOST_PORT" in
      *[!0-9]*)
        warn "端口必须是数字"
        continue
        ;;
    esac
    if [ "$HOST_PORT" -lt 1 ] || [ "$HOST_PORT" -gt 65535 ]; then
      warn "端口范围是 1 到 65535"
      continue
    fi
    if port_in_use "$HOST_PORT"; then
      warn "端口 $HOST_PORT 已被占用"
      if confirm "仍然使用这个端口?" "N"; then break; fi
      continue
    fi
    break
  done

  while true; do
    ask "管理员用户名" "admin"
    ADMIN_USERNAME="$ASK_RESULT"
    if valid_username "$ADMIN_USERNAME"; then break; fi
    warn "用户名只能包含字母、数字、下划线、点和中划线"
  done

  GENERATED_PW=0
  while true; do
    ask_secret "管理员密码（留空自动生成强密码）"
    ADMIN_PASSWORD="$ASK_RESULT"
    if [ -z "$ADMIN_PASSWORD" ]; then
      ADMIN_PASSWORD=$(generate_password)
      GENERATED_PW=1
      break
    fi
    if valid_password "$ADMIN_PASSWORD"; then
      break
    fi
    warn "密码请使用 ASCII 字符，且不要包含空格、引号或反斜杠"
  done

  while true; do
    ask "Bot Token（可留空，仅使用 Web 后台）" ""
    BOT_TOKEN="$ASK_RESULT"
    if [ -z "$BOT_TOKEN" ]; then break; fi
    if valid_bot_token "$BOT_TOKEN"; then break; fi
    warn "Token 格式应类似 123456789:AAxxxxxxxxxxxxxxxxx"
  done

  while true; do
    ask "Bot 用户名（不带 @，可留空）" ""
    BOT_USERNAME="$ASK_RESULT"
    BOT_USERNAME=$(printf '%s' "$BOT_USERNAME" | sed 's/^@//')
    if [ -z "$BOT_USERNAME" ]; then break; fi
    if valid_bot_username "$BOT_USERNAME"; then break; fi
    warn "Bot 用户名格式不正确"
  done

  while true; do
    ask "显示时区" "Asia/Shanghai"
    DISPLAY_TZ="$ASK_RESULT"
    if [ -d /usr/share/zoneinfo ] && [ ! -e "/usr/share/zoneinfo/$DISPLAY_TZ" ]; then
      warn "找不到时区 $DISPLAY_TZ"
      continue
    fi
    break
  done

  ask "对外访问地址（反向代理/HTTPS 时填写，可留空）" ""
  BASE_URL="$ASK_RESULT"
  case "$BASE_URL" in
    *" "*|*"#"*)
      warn "地址不能包含空格或 #，已忽略"
      BASE_URL=""
      ;;
  esac
  TRUST_PROXY_HEADERS=0
  if confirm "是否运行在反向代理（Nginx/Caddy）之后?" "N"; then
    TRUST_PROXY_HEADERS=1
  fi

  ask_int "抓取请求间隔（毫秒）" "1200" 0 60000
  CRAWL_DELAY_MS="$ASK_RESULT"
  ask_int "抓取并发频道数" "2" 1 8
  CRAWL_CONCURRENCY="$ASK_RESULT"
  ask_int "默认抓取周期（秒）" "900" 60 86400
  CRAWL_INTERVAL_SECONDS="$ASK_RESULT"
  ask_int "新频道首次回填页数" "15" 0 200
  CRAWL_BACKFILL_PAGES="$ASK_RESULT"

  while true; do
    ask "镜像标签" "$DEFAULT_TAG"
    IMAGE_TAG="$ASK_RESULT"
    if printf '%s' "$IMAGE_TAG" | grep -Eq '^[A-Za-z0-9_.-]+$'; then break; fi
    warn "镜像标签格式不正确"
  done

  echo
  hr
  echo " 安装信息汇总"
  echo " 安装目录: $INSTALL_DIR"
  echo " 数据目录: $DATA_DIR"
  echo " 访问端口: $HOST_PORT"
  echo " 管理员: $ADMIN_USERNAME"
  if [ "$GENERATED_PW" = "1" ]; then
    echo " 管理员密码: 自动生成（安装完成后显示）"
  else
    echo " 管理员密码: 已设置"
  fi
  if [ -n "$BOT_TOKEN" ]; then
    echo " Telegram Bot: 已配置"
  else
    echo " Telegram Bot: 未配置（只运行 Web 后台）"
  fi
  echo " 镜像: $IMAGE_REPO:$IMAGE_TAG"
  echo " 抓取: 并发 $CRAWL_CONCURRENCY，间隔 $CRAWL_DELAY_MS ms，周期 $CRAWL_INTERVAL_SECONDS s"
  hr
  if ! confirm "确认开始安装?" "Y"; then
    info "已取消安装。"
    return 1
  fi
  return 0
}

reuse_install_flow() {
  info "检测到已卸载但保留的配置和数据。"
  if ! confirm "直接恢复安装（保留数据和管理员密码）?" "Y"; then
    return 1
  fi
  if [ ! -f "$ENV_FILE" ]; then
    err "配置 .env 不存在，无法恢复。请选择「彻底卸载」清理后重新安装。"
    return 1
  fi
  if [ ! -f "$STATE_FILE" ]; then
    err "部署状态文件不存在，无法恢复。请彻底卸载后重新安装。"
    return 1
  fi
  load_state
  if [ -n "$ST_TAG" ]; then IMAGE_TAG="$ST_TAG"; fi
  if [ -n "$ST_PORT" ]; then HOST_PORT="$ST_PORT"; fi
  if [ -n "$ST_DATA_DIR" ]; then DATA_DIR="$ST_DATA_DIR"; fi
  if [ -n "$ST_ENV_FILE" ]; then ENV_FILE="$ST_ENV_FILE"; fi
  if [ -n "$ST_USER_OPT" ]; then RUN_USER_OPT="$ST_USER_OPT"; fi
  if [ -n "$ST_INSTALLED_AT" ]; then INSTALLED_AT="$ST_INSTALLED_AT"; fi
  if [ -z "$INSTALL_DIR" ] || [ -z "$DATA_DIR" ] || [ -z "$HOST_PORT" ]; then
    err "部署状态不完整，请彻底卸载后重新安装。"
    return 1
  fi
  ask "恢复使用的镜像标签" "$IMAGE_TAG"
  IMAGE_TAG="$ASK_RESULT"
  if ! pull_image; then return 1; fi
  if ! prepare_data_dir; then return 1; fi
  docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
  if ! run_container "$IMAGE_REPO:$IMAGE_TAG"; then
    err "容器启动失败。"
    show_logs
    docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    return 1
  fi
  if ! wait_healthy; then
    err "容器健康检查失败。"
    show_logs
    docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    return 1
  fi
  APP_VERSION=$(app_version)
  UPDATED_AT=$(date '+%Y-%m-%d %H:%M:%S')
  write_state
  ok "恢复安装完成，当前版本 $APP_VERSION"
  HOST_IP_SHOW=$(host_ip)
  echo
  echo "----------------------------------------"
  echo " 后台地址: http://$HOST_IP_SHOW:$HOST_PORT"
  echo " 管理员账号与密码沿用原有数据，请使用之前的凭据登录。"
  echo " 如需重置密码: docker exec -it $CONTAINER_NAME python scripts/reset_password.py --username admin --random"
  echo "----------------------------------------"
  return 0
}

install_flow() {
  GENERATED_PW=0
  INSTALLED_AT=$(date '+%Y-%m-%d %H:%M:%S')
  UPDATED_AT=""
  if ! new_install_prompts; then return 1; fi
  if ! pull_image; then return 1; fi
  prepare_data_dir || return 1
  write_new_env
  docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
  if ! run_container "$IMAGE_REPO:$IMAGE_TAG"; then
    err "容器启动失败，请检查 Docker 日志。"
    show_logs
    docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    return 1
  fi
  info "等待服务健康检查..."
  if ! wait_healthy; then
    err "服务健康检查失败，已停止新容器。请查看日志定位问题。"
    show_logs
    docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    return 1
  fi
  APP_VERSION=$(app_version)
  STATE_FILE="$INSTALL_DIR/deploy.state"
  write_state
  ok "安装完成，当前版本 $APP_VERSION"
  print_credentials
  return 0
}

update_flow() {
  if [ "$CONTAINER_EXISTS" != "1" ]; then
    warn "尚未安装，请先选择「安装」。"
    return 1
  fi
  CURRENT_VERSION=$(current_version)
  hr
  echo " 更新 TG Search Bot"
  echo " 当前版本: $CURRENT_VERSION"
  echo " 当前镜像: $IMAGE_REPO:$IMAGE_TAG"
  echo " 当前端口: $HOST_PORT"
  echo " 数据目录: $DATA_DIR"
  hr
  ask "要更新到的镜像标签" "$IMAGE_TAG"
  NEW_TAG="$ASK_RESULT"
  if ! printf '%s' "$NEW_TAG" | grep -Eq '^[A-Za-z0-9_.-]+$'; then
    warn "镜像标签格式不正确"
    return 1
  fi
  OLD_TAG="$IMAGE_TAG"
  IMAGE_TAG="$NEW_TAG"
  if [ -z "$ENV_FILE" ] || [ ! -f "$ENV_FILE" ]; then
    err "配置文件不存在，无法更新。请重新安装。"
    return 1
  fi
  if ! pull_image; then return 1; fi

  OLD_IMAGE_ID=$(docker inspect -f '{{.Image}}' "$CONTAINER_NAME" 2>/dev/null || true)
  NEW_IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$IMAGE_REPO:$IMAGE_TAG" 2>/dev/null || true)
  if [ -n "$OLD_IMAGE_ID" ] && [ "$OLD_IMAGE_ID" = "$NEW_IMAGE_ID" ]; then
    info "当前运行的已经是最新镜像（$NEW_IMAGE_ID）。"
    if ! confirm "镜像没有变化，是否仍然重启容器以应用配置?" "N"; then
      return 0
    fi
  fi

  if ! confirm "确认更新到 $IMAGE_TAG? 更新前会先备份数据库。" "Y"; then
    return 1
  fi

  BACKUP_FILE=""
  if [ "$CONTAINER_RUNNING" = "1" ]; then
    BACKUP_TS=$(date +%Y%m%d-%H%M%S)
    info "在线备份 SQLite 数据库..."
    if docker exec "$CONTAINER_NAME" python -c "import os, sqlite3; os.makedirs('/data/backups', exist_ok=True); s=sqlite3.connect('/data/tgsearch.db'); d=sqlite3.connect('/data/backups/pre-update-$BACKUP_TS.db'); s.backup(d); d.close(); s.close(); print('backup-ok')"; then
      BACKUP_FILE="$DATA_DIR/backups/pre-update-$BACKUP_TS.db"
      ok "数据库已备份: $BACKUP_FILE"
    else
      warn "在线备份失败。"
      if ! confirm "仍然继续更新（建议先手动备份）?" "N"; then return 1; fi
    fi
  else
    warn "容器未运行，跳过在线备份。"
  fi

  if ! confirm "开始重建容器?" "Y"; then
    return 1
  fi

  if [ -n "$ST_USER_OPT" ]; then
    RUN_USER_OPT="$ST_USER_OPT"
  else
    RUN_USER_OPT=""
  fi
  info "停止旧容器..."
  docker stop --time 20 "$CONTAINER_NAME" >/dev/null 2>&1 || true
  docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true

  info "启动新版本..."
  if ! run_container "$IMAGE_REPO:$IMAGE_TAG"; then
    err "新容器启动失败，准备回滚..."
    rollback_update "$OLD_IMAGE_ID"
    return 1
  fi
  info "等待健康检查..."
  if ! wait_healthy; then
    err "新版本健康检查失败，准备回滚..."
    show_logs
    docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    rollback_update "$OLD_IMAGE_ID"
    return 1
  fi
  APP_VERSION=$(app_version)
  UPDATED_AT=$(date '+%Y-%m-%d %H:%M:%S')
  if [ -z "$INSTALLED_AT" ] && [ -n "$ST_INSTALLED_AT" ]; then INSTALLED_AT="$ST_INSTALLED_AT"; fi
  write_state
  ok "更新完成: $CURRENT_VERSION -> $APP_VERSION"
  echo " 镜像: $IMAGE_REPO:$IMAGE_TAG"
  if [ -n "$BACKUP_FILE" ]; then
    echo " 数据库备份: $BACKUP_FILE"
  fi
  return 0
}

rollback_update() {
  OLD_IMAGE=$1
  if [ -z "$OLD_IMAGE" ]; then
    err "没有可用的旧镜像，无法自动回滚，请检查日志并手动处理。"
    return 1
  fi
  warn "正在回滚到旧镜像..."
  docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
  if ! run_container "$OLD_IMAGE"; then
    err "回滚启动失败。请手动检查：docker logs $CONTAINER_NAME"
    return 1
  fi
  if ! wait_healthy; then
    err "回滚后健康检查仍失败，请查看日志。"
    show_logs
    return 1
  fi
  APP_VERSION=$(app_version)
  ok "已回滚到旧版本 $APP_VERSION（镜像标签记录保持为 $OLD_TAG）"
  warn "数据目录中保留了更新前的备份，可在 $DATA_DIR/backups 下找到。"
  return 0
}

remove_container() {
  if docker container inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
    info "停止并删除容器 $CONTAINER_NAME ..."
    docker stop --time 20 "$CONTAINER_NAME" >/dev/null 2>&1 || true
    docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
  fi
}

remove_image() {
  info "删除镜像 $IMAGE_REPO:$IMAGE_TAG ..."
  if ! docker rmi "$IMAGE_REPO:$IMAGE_TAG" >/dev/null 2>&1; then
    warn "镜像删除失败（可能仍被其他容器使用）。"
  fi
}

remove_install_files() {
  if [ -n "$DATA_DIR" ] && [ -d "$DATA_DIR" ]; then
    case "$DATA_DIR" in
      ""|"/"|"/root"|"/home"|"/opt"|"$HOME")
        err "拒绝删除危险路径: $DATA_DIR"
        return 1
        ;;
    esac
    DATA_PATH_LEN=$(printf '%s' "$DATA_DIR" | wc -c)
    if [ "$DATA_PATH_LEN" -lt 5 ]; then
      err "拒绝删除过短路径: $DATA_DIR"
      return 1
    fi
    echo "即将永久删除数据目录: $DATA_DIR"
    printf '%s' "请输入 DELETE 确认: "
    read -r CONFIRM_DELETE
    if [ "$CONFIRM_DELETE" != "DELETE" ]; then
      warn "已取消删除数据。"
      return 1
    fi
    rm -rf -- "$DATA_DIR"
    ok "数据目录已删除。"
  fi
  if [ -n "$ENV_FILE" ] && [ -f "$ENV_FILE" ]; then rm -f -- "$ENV_FILE"; fi
  if [ -n "$STATE_FILE" ] && [ -f "$STATE_FILE" ]; then rm -f -- "$STATE_FILE"; fi
  if [ -n "$INSTALL_DIR" ] && [ -d "$INSTALL_DIR" ]; then
    rmdir "$INSTALL_DIR" 2>/dev/null || true
  fi
  return 0
}

uninstall_flow() {
  if [ "$CONTAINER_EXISTS" != "1" ] && [ "$RESIDUAL" != "1" ]; then
    warn "未检测到安装。"
    return 1
  fi
  if [ "$CONTAINER_EXISTS" != "1" ]; then
    hr
    echo " 检测到保留的配置与数据"
    echo " 安装目录: $INSTALL_DIR"
    echo " 数据目录: $DATA_DIR"
    echo " 历史版本: $(current_version)"
    hr
    if confirm "彻底删除这些配置和数据（不可恢复）?" "N"; then
      remove_install_files
    fi
    return 0
  fi

  hr
  echo " 卸载 TG Search Bot"
  echo " 当前版本: $(current_version)"
  echo " 数据目录: $DATA_DIR"
  hr
  echo "  1) 删除容器（保留镜像、配置和数据，可随时恢复安装）"
  echo "  2) 删除容器和镜像（保留配置和数据）"
  echo "  3) 完全卸载（删除容器、镜像、配置和数据）"
  echo "  0) 取消"
  printf '%s' "请选择: "
  read -r UNINSTALL_CHOICE
  case "$UNINSTALL_CHOICE" in
    1)
      if ! confirm "确认删除容器（数据保留）?" "N"; then return 1; fi
      remove_container
      ok "容器已删除，配置和数据保留在 $INSTALL_DIR"
      ;;
    2)
      if ! confirm "确认删除容器和镜像（数据保留）?" "N"; then return 1; fi
      remove_container
      remove_image
      ok "容器和镜像已删除，配置和数据保留在 $INSTALL_DIR"
      ;;
    3)
      if ! confirm "确认完全卸载（容器、镜像、配置和数据都将删除）?" "N"; then return 1; fi
      remove_container
      remove_image
      remove_install_files
      ok "完全卸载完成。"
      ;;
    0|*)
      info "已取消卸载。"
      ;;
  esac
  return 0
}

status_flow() {
  hr
  if [ "$CONTAINER_EXISTS" = "1" ]; then
    echo " 容器状态"
    docker ps -a --filter "name=^/$CONTAINER_NAME$" --format "table {{.Names}}\t{{.Status}}\t{{.Image}}" 2>/dev/null || true
    echo
    echo " 当前版本: $(current_version)"
    echo " 健康状态: $HEALTH_STATUS"
    echo " 镜像标签: $IMAGE_TAG"
    echo " 访问端口: $HOST_PORT"
    echo " 安装目录: $INSTALL_DIR"
    echo " 数据目录: $DATA_DIR"
    if [ -d "$DATA_DIR" ]; then
      echo " 数据占用: $(du -sh "$DATA_DIR" 2>/dev/null | awk '{print $1}')"
    fi
    echo
    echo " 容器资源:"
    docker stats --no-stream "$CONTAINER_NAME" 2>/dev/null || true
    show_logs
  elif [ "$RESIDUAL" = "1" ]; then
    echo " 未安装，但检测到保留的配置和数据"
    echo " 历史版本: $(current_version)"
    echo " 安装目录: $INSTALL_DIR"
    echo " 数据目录: $DATA_DIR"
    echo " 可使用「安装」执行恢复安装，或「卸载」彻底清理。"
  else
    echo " 未安装"
    echo " 默认安装目录: $DEFAULT_INSTALL_DIR"
  fi
  hr
}

main() {
  require_docker
  while true; do
    if [ -t 1 ]; then clear 2>/dev/null || true; fi
    detect_installation
    show_menu
    printf '%s' "请选择操作 [0-4]: "
    if ! read -r MENU_CHOICE; then
      echo
      exit 0
    fi
    case "$MENU_CHOICE" in
      1)
        if [ "$CONTAINER_EXISTS" = "1" ]; then
          warn "检测到已安装。请使用「更新」，或先「卸载」。"
        elif [ "$RESIDUAL" = "1" ]; then
          reuse_install_flow
        else
          install_flow
        fi
        ;;
      2)
        update_flow
        ;;
      3)
        uninstall_flow
        ;;
      4)
        status_flow
        ;;
      0|q|Q)
        echo "再见。"
        exit 0
        ;;
      *)
        warn "无效选项"
        ;;
    esac
    pause
  done
}

main
