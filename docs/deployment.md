# 云端容器部署手册

应用和部署脚本均无 Ubuntu 版本检查。已验证的宿主环境为 **Ubuntu 26.04**，验证范围是隔离环境中的 IPv4 测试 CA 签发、证书复用、systemd 定时器及 Web 测试容器换证。Ubuntu 22.04 未单独验收。[验证记录](validation.md)

| 在宿主机执行的操作 | 实际依赖 |
| --- | --- |
| 获取、构建、启动应用 | Git 及仓库读取权限、Linux 容器环境、Docker Engine 和 Compose v2（部署基线 2.20+）。本机构建镜像时需要 Buildx。启动脚本使用 sh、awk、sed、grep 等系统工具，Python/API 和 Web 依赖在镜像内。[启动脚本](../scripts/deploy-cloud.sh) |
| 使用项目脚本管理公网证书 | root 权限、Python 3.10+（使用 `zip(strict=True)`）、OpenSSL 3+（使用 `verify -no-CAstore`）、systemd 及 `systemd-escape`。校验依赖 Debian/Ubuntu 的 `/etc/ca-certificates.conf` 和 `/usr/share/ca-certificates/mozilla/`。签发时使用 Certbot 5.4+，仅自动安装或更新 Certbot 的分支用到 snapd。[证书实现](../scripts/ensure_tls.py) · [定时器安装](../scripts/ensure-tls.sh) |
| 使用运维平台提供的证书 | 在 `.env` 填写可读的证书链与私钥绝对路径，由平台续期并触发 Web 加载。可直接进入镜像构建和应用启动步骤。其他 Linux 发行版的根证书布局或服务管理器不匹配时可采用此方式。[共享证书操作](#同机多个项目的证书) |

放通业务端口 TCP 8087、7880、7881 和 UDP 7882。使用 HTTP-01 签发或续期时，公网 TCP 80 须能到达提供挑战文件的入口。

## 第一步：获取代码并填写 .env

首次部署运行以下命令。已有目录按[升级与备份](#升级与备份)更新并保留现有密码与配置。

```sh
cd /www/wwwroot
git clone --branch main git@github.com:ttonghao-thao/voice-service-agent.git
cd voice-service-agent
test -e .env || install -m 600 .env.example .env
nano .env
```

填写实际的 `PUBLIC_ORIGIN=https://主机:8087`、`LIVEKIT_URL=wss://主机:7880`、`LIVEKIT_NODE_IP`、数据库与 LiveKit 凭据、Sophon、Router 和已启用查询服务的参数。四项随机凭据分别使用 `openssl rand -hex 32` 生成。填写规则见[配置字段](#配置字段)。

## 第二步：准备公网证书

以下命令用于由本项目管理证书的部署。已有统一证书管理平台时按[同机多个项目的证书](#同机多个项目的证书)配置。

公网 80 端口空闲时将 `TLS_ACME_WEBROOT` 留空。已有 Nginx 或宝塔站点占用 80 时，将它填为实际对该主机提供 `/.well-known/acme-challenge/` 的网站根目录。域名或公网 IPv4 必须能从公网完成 HTTP-01。[已有站点配置](#配置-http-01)

```sh
sudo ./scripts/ensure-tls.sh
```

脚本读取仓库根目录的 `.env`，验证门户及 Sophon LiveKit 的证书身份、私钥配对、公信链和剩余有效期（至少 48 小时）。可用时直接复用。需要签发时使用 Certbot，必要时通过 snap 安装或更新。新证书验证通过后切换到 `/var/lib/voice-service-agent/tls/current`，自动写回 `WEB_TLS_CERT_FILE` 与 `WEB_TLS_KEY_FILE`。脚本清理其管理目录内已被替换的证书版本。其他站点或旧部署指定的外部证书文件仍归原管理方。首次 ACME 注册使用无邮箱账户并接受 Let's Encrypt 服务条款。[公网 IPv4 签发](https://letsencrypt.org/2026/03/11/shorter-certs-certbot/)

同一次命令安装并启用 systemd 续期定时器。入口校验与续期使用同一 `.env`。API 出站访问的私有根按[私有 CA 与 API 信任](#私有-ca-与-api-信任)配置，公网入口签发使用独立目录。

## 第三步：制作镜像

以下命令在项目根目录执行。两张镜像都构建成功后把同一标签写入 `.env`。[API 镜像的依赖下载](#api-镜像的依赖下载)

```sh
(
  set -eu
  vsa_image_tag="$(git rev-parse --short=12 HEAD)-$(date -u +%Y%m%d%H%M%S)"
  sudo docker buildx build --load -f deploy/Dockerfile.api -t "voice-service-agent-api:$vsa_image_tag" .
  sudo docker buildx build --load -f deploy/Dockerfile.web -t "voice-service-agent-web:$vsa_image_tag" .
  sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=$vsa_image_tag/" .env
)
```

## 第四步：启动服务

已有部署升级时先[备份数据库](#升级前备份数据库)。启动脚本检查配置、启动基础服务、执行 Alembic 迁移并等待 API 和 Web 健康。

```sh
sudo ./scripts/deploy-cloud.sh .env
```

### 访问 URL 验证

将以下示例换成实际域名或公网 IPv4，从使用默认系统信任的设备执行。

```sh
curl -fsS --max-time 15 https://voice.example.com:8087/health/ready
curl -fsS --max-time 15 https://voice.example.com:7880/
```

门户应返回 `"status":"ready"` 及已启用的查询，LiveKit 根路径应返回 `OK`。按 [Sophon 容器内检查](validation.md#sophon-live-验证)核对 API TLS 和凭据，再在门户点击 **Start call** 并允许使用麦克风，确认 **Voice ready**、双向音频和查询。[浏览器检查](validation.md#上线时的浏览器检查)

## 配置字段

| 修改位置 | 填写内容 |
| --- | --- |
| `IMAGE_TAG` | API 与 Web 镜像共同使用的标签，第三步制作镜像时写入 |
| `PUBLIC_ORIGIN` | 门户的 HTTPS origin。填实际域名或公网 IPv4 和 `8087`，省略路径和末尾 `/` |
| `WEB_TLS_CERT_FILE`、`WEB_TLS_KEY_FILE` | 模板指向项目管理的公信证书。复用已有公信证书时填主机上的证书链和服务端私钥绝对路径 |
| `API_CA_BUNDLE_FILE` | 默认留空使用系统信任。API 连接私有 CA 签发的服务时填[合并 CA bundle](#私有-ca-与-api-信任)的主机绝对路径 |
| `POSTGRES_PASSWORD`、`REDIS_PASSWORD` | 各服务的 URL-safe 密码。已有数据卷继续使用原部署值 |
| `VOICE_PROVIDER` | 模板为 `sophon_live`。切换 `nvidia` 见[兼容后端](#nvidia-兼容后端) |
| `LIVEKIT_URL` | LiveKit 的 WSS origin。填证书覆盖的域名或 IPv4 和 `7880`，浏览器和 API 容器均须可达 |
| `LIVEKIT_NODE_IP` | 客户端可达的服务器 IPv4，公网部署填实际公网地址 |
| `LIVEKIT_RTC_INTERFACE` | 可选。填 LiveKit 容器处理 `7881/TCP` 和 `7882/UDP` 入站流量的网卡名，留空使用默认候选收集。按[选择 LiveKit 媒体网卡](#选择-livekit-媒体网卡)确认 |
| `LIVEKIT_API_KEY`、`LIVEKIT_API_SECRET` | LiveKit 服务端和 API 共用的密钥对。分别用 URL-safe 随机值，Secret 至少 32 字符 |
| `SOPHON_LIVE_WS_URL`、`SOPHON_LIVE_API_KEY` | Sophon 的完整 WSS 地址，含 `/v1/live/sessions`。上游允许匿名时 Key 可留空 |
| `SOPHON_LIVE_LOCALE` | 本部署的语音语言，按上游选择 `zh-CN` 或 `en-US` |
| `DELEGATION_ROUTER_BASE_URL`、`DELEGATION_ROUTER_MODEL`、`DELEGATION_ROUTER_API_KEY` | Qwen 工作空间的 OpenAI 兼容 base URL（通常以 `/compatible-mode/v1` 结尾）、已批准的模型名和对应 Key。应用自动追加 `/chat/completions` |
| `WEB_SEARCH_API_KEY` | Tavily Search Key，供公开查询和受控兜底 |
| `WEATHER_BASE_URL`、`WEATHER_API_KEY` | 启用天气时填写和风天气专属 HTTPS API Host 和 Key |

### 查询服务的选择

`.env.example` 已写入 `ENABLED_TOOLS=search_knowledge,weather,web_search`。从旧版本保留下来的 `.env` 若没有该行，可直接新增。Sophon 部署保留 `web_search` 和有效的 `WEB_SEARCH_API_KEY`。省略可选服务时，修改工具清单并移除该服务的连接配置。

| 接入方式 | `ENABLED_TOOLS` | 可省略的配置 |
| --- | --- | --- |
| 三类查询 | `search_knowledge,weather,web_search` | 填齐三类服务的连接配置 |
| 省略 CueKB | `weather,web_search` | `CUEKB_BASE_URL`、`CUEKB_API_KEY`、`KNOWLEDGE_BASE_IDS` |
| 省略 QWeather | `search_knowledge,web_search` | `WEATHER_BASE_URL`、`WEATHER_API_KEY` |
| 只接 Tavily | `web_search` | 上述 CueKB 和 QWeather 配置 |

启用了某个查询时，启动脚本会校验其所需连接配置。CueKB 地址和 Key 都为空时，只有明确公开且获授权的独立问题可转 Tavily。停用天气时，专门的天气委派会按工具不可用处理。公网兜底细节见 [知识执行](architecture.md#3-知识执行)。

### CueKB 填写

| 配置 | 填写内容 |
| --- | --- |
| `CUEKB_BASE_URL` | API 容器可达的 CueKB API 根地址，例如 `https://cuekb.example.com`。受控内网可用 `http://cuekb.internal.example.com:8085`。应用会追加接口路径，填写时省略 `/portal/`、`/v2` 和具体接口名。 |
| `CUEKB_API_KEY` | CueKB 签发的业务 `api_key` 原值。为该 Key 关联的 `principal_id` 授予所填库的 `read` 权限。应用自动加 `Authorization: Bearer`。 |
| `KNOWLEDGE_BASE_IDS` | 允许语音客户检索的库 UUID。从 CueKB 门户「知识库管理」复制，或用该业务 Key 调用 `GET /v2/knowledge-bases` 读取对应 `id`。支持 1–50 个不同 UUID，用英文逗号分隔。 |

在目标 CueKB 实例确认业务 Key 拥有所填库的 `read` 权限，且所需资料已发布。语音检索要求 `POST /v2/evidence/query` 和 `POST /v2/evidence/validate` 支持 `cuekb.evidence/2.1`。接口细节见 [CueKB 契约](interfaces/cuekb.md)。

在 **CueKB 服务侧** 成对配置 `CUEKB_EVIDENCE_VOICE_TOKENIZER_PATH` 和 `CUEKB_EVIDENCE_VOICE_TOKENIZER_ID`。前者指向容器内可读的 `tokenizer.json`，后者标识该 tokenizer 的固定版本。语音服务发出 `delivery_profile=voice` 的请求，两项留空时 CueKB 返回 `409 VOICE_TOKENIZER_NOT_CONFIGURED`。

### 生产默认值

生产 Compose 生成 `DATABASE_URL` 和 `REDIS_URL`，设置 `AUTH_MODE=validation`、`AUTO_CREATE_SCHEMA=false`、`CUEKB_MODE=real`、`WEATHER_PROVIDER=qweather` 和 `WEATHER_MODE=real`。`AGENT_PROVIDER=disabled` 关闭独立文本问答模型。`DELEGATION_ROUTER_PROVIDER=openai_compatible` 独立启用 Qwen 解析 Sophon 已发出的原生 `task`。语音回答由 Sophon 生成。`QA_*`、预算与超时由 [生产 Compose](../deploy/compose.production.yaml) 和 [应用设置](../apps/api/app/config.py) 提供默认值。已有 `.env` 中与默认值相同的项可省略。

需要后台工具管理 API 时，在 `.env` 单独设置 `TOOLS_ADMIN_API_KEY`。该接口默认关闭。[后台配置契约](interfaces/voice-tools.md#2-后台配置与刷新)

## 公网证书与续期

### 同机多个项目的证书

按客户端实际访问的域名或 IP 判断。门户 `8087` 与 LiveKit `7880` 使用同一主机名或同一公网 IP 时，可共用证书。多个域名要共用时，证书的 SAN 必须覆盖每个名称。客户端直接用 IP 连接时，需要匹配的 IP SAN。不同项目有独立域名、管理员或私钥权限边界时，分别签发和保管更合适。不同证书可由同一个 80 端口的 HTTP 入口按站点提供挑战文件。[TLS 服务身份](https://datatracker.ietf.org/doc/html/rfc9525#section-6)

**共享证书指定一个续期方。** 若宝塔、宿主 Nginx 的 Certbot 或其他运维平台已管理证书，在本项目 `.env` 中把 `WEB_TLS_CERT_FILE` 和 `WEB_TLS_KEY_FILE` 指向该管理方提供的稳定绝对路径（例如同一 lineage 下的 `fullchain.pem` 和 `privkey.pem`）。让 Compose 只读挂载这两个文件。首次部署跳过 `ensure-tls.sh`。此脚本会对临期或无效证书另行签发并切换本项目路径。

已有部署从项目定时器切换为平台管理时，先在原项目目录执行以下命令。仅在已安装该定时器时执行。等正在进行的检查结束，再修改 `.env` 并重建 Web。

```sh
vsa_tls_unit="voice-service-agent-tls@$(systemd-escape --path "$(pwd -P)")"
sudo systemctl disable --now "$vsa_tls_unit.timer"
while vsa_tls_state=$(systemctl show -p ActiveState --value "$vsa_tls_unit.service"); do
  case "$vsa_tls_state" in inactive|failed) break ;; esac
  sleep 1
done
```

在共享证书管理方的**续期成功钩子**中，仅针对本证书执行下列命令，并通知其他使用者各自重新加载。将目录换为实际部署路径。Web 使用单文件 bind mount，重建后才能可靠地读取原子替换的新文件。维护窗口里已停止的 Web 由启动步骤恢复。

```sh
(
  set -eu
  cd /www/wwwroot/voice-service-agent
  web_id=$(sudo docker compose --env-file .env -f deploy/compose.production.yaml ps --status running -q web)
  if [ -n "$web_id" ]; then
    sudo docker compose --env-file .env -f deploy/compose.production.yaml up -d --no-deps --force-recreate --wait web
  fi
)
```

若各项目独立管理证书，每个管理方维护自己的证书目录和续期任务。本项目的 `/var/lib/voice-service-agent/tls`、Compose 项目名和宿主端口按单实例设计。其他项目应使用各自的目录和端口。项目定时器只检查本项目的 Web。若决定让其他应用消费这里的证书，它们也需要自行检测更新并加载。

### 自动续期

定时器每 12 小时检查证书，失败可从日志查看原因并重试。Web 运行时按需重建以重新绑定更新后的证书，重建可能中断现有通话。安装定时器的仓库和配置应由受信任的部署管理员控制。

```sh
vsa_unit="voice-service-agent-tls@$(systemd-escape --path "$(pwd -P)")"
systemctl list-timers --all "$vsa_unit.timer"
sudo journalctl -u "$vsa_unit.service" -n 30 --no-pager
```

### 配置 HTTP-01

在实际接收公网 `80` 流量的 Nginx 上配置。已有站点时，将下面的 `location` 加入匹配访问地址的 `server`。Ubuntu 空闲 `80` 端口可用 `sudo apt-get install -y nginx`，将完整示例保存到 `/etc/nginx/conf.d/voice-acme.conf`。用实际域名或公网 IPv4 替换 `server_name` 和 `vsa_tls_host`。HTTPS 跳转放在 `location /`，验证路径直接提供文件。容器化 Nginx 需挂载同一挑战目录。

```nginx
server {
    listen 80;
    server_name voice.example.com;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/letsencrypt;
        default_type text/plain;
        try_files $uri =404;
    }
}
```

```sh
vsa_tls_host=voice.example.com
sudo install -d -m 0755 /var/www/letsencrypt/.well-known/acme-challenge
printf '%s\n' acme-ready | sudo tee /var/www/letsencrypt/.well-known/acme-challenge/voice-check >/dev/null
sudo nginx -t && sudo nginx -s reload
```

从外网运行 `curl -fsS http://voice.example.com/.well-known/acme-challenge/voice-check`，将地址换成实际域名或公网 IPv4，预期返回 `acme-ready`。

## 需要时执行

### 升级与备份

升级时进入已有仓库，在 `main` 上用 `git status --short` 检查本地改动。执行下列备份并记下输出目录，再处理现场改动。曾直接修改 Compose 的 API CA 挂载时，按[旧部署 CA 迁移](#旧部署-ca-迁移)处理后再执行 `git pull --ff-only origin main`。

```sh
vsa_backup="$(mktemp -d "$HOME/voice-service-backup.XXXXXXXX")"
install -m 600 .env "$vsa_backup/.env"
git rev-parse HEAD > "$vsa_backup/git-revision"
cp deploy/compose.production.yaml "$vsa_backup/compose.yaml"
if [ -f deploy/compose.api-ca.yaml ]; then
  cp deploy/compose.api-ca.yaml "$vsa_backup/compose.api-ca.yaml"
fi
printf '%s\n' "$vsa_backup"
```

**后续版本按以下顺序升级。** 保留已有仓库、数据库卷、生产凭据、证书路径和旧版本 API/Web 镜像，直至新版本通过验收。

1. 在已有仓库的 `main` 分支完成上面的配置备份。若使用项目证书定时器，维护期间按[定时器停用命令](#同机多个项目的证书)暂停它，避免升级途中重建 Web。平台管理的证书随平台续期。
2. 获取新版本，比较新旧模板。按差异手动将本次需要的配置加入现有 `.env`，沿用已有密码和证书管理方。若快进失败，先处理现场改动再继续。

```sh
git pull --ff-only origin main && git diff "$(cat "$vsa_backup/git-revision")" HEAD -- .env.example
```

3. 执行[第三步的完整构建命令](#第三步制作镜像)。它为本次发布生成新标签，两张镜像构建成功后才更新 `IMAGE_TAG`。若在停止服务前放弃发布，恢复备份的 `.env`。原先使用项目定时器的部署重新启用该定时器。
4. 进入维护窗口，按[数据库备份命令](#升级前备份数据库)停止 Web/API，保存 Alembic revision 与 PostgreSQL dump，确认 `pg_restore --list` 成功后再迁移。
5. 项目自管证书时运行 `sudo ./scripts/ensure-tls.sh`，它会复核证书并恢复定时器。共享证书沿用平台路径和续期钩子。运行 `sudo ./scripts/deploy-cloud.sh .env` 执行迁移、启动和健康检查。
6. 按[访问验证](#访问-url-验证)确认门户 ready、LiveKit 入口和浏览器通话。启动或验证失败时保留备份与日志，按[回滚应用](#回滚应用)比对数据库 revision。revision 相同可切回对应旧镜像和配置。不同则停止应用回滚，先按数据库恢复方案评估备份及迁移后的写入。

### 私有 CA 与 API 信任

当 API 要访问由私有 CA 签发的服务时，准备同时包含系统公信根和所需私有根的 CA bundle，并确保 API 的非 root 用户可读。将其主机绝对路径填入 `.env`。

```dotenv
API_CA_BUNDLE_FILE=/etc/voice-tls/ca-bundle.pem
```

用[标准启动命令](#第四步启动服务)应用配置。脚本选择 [Compose CA 配置](../deploy/compose.api-ca.yaml)，将文件只读挂载给 API 并设置 `SSL_CERT_FILE`。为空时使用镜像内的系统信任。受控门户使用私有 CA 时，客户端需信任该私有根。

按原路径替换 CA bundle 后，用以下命令重建读该文件的 API。

```sh
sudo docker compose --env-file .env --profile sophon -f deploy/compose.production.yaml \
  -f deploy/compose.api-ca.yaml up -d --no-deps --force-recreate --wait api
```

### 旧部署 CA 迁移

旧部署若直接修改过 `api` 的 CA 配置，备份后用 `git diff -- deploy/compose.production.yaml` 定位 `api.environment.SSL_CERT_FILE` 和对应文件挂载。仍依赖私有 CA 时，将原挂载的宿主路径填入 `API_CA_BUNDLE_FILE`。采用系统公信根时留空。移除旧的两项手工改动，保留其余现场配置，再更新仓库并用标准启动命令应用。

### 选择 LiveKit 媒体网卡

Sophon 部署使用固定 `LIVEKIT_NODE_IP` 时，若浏览器已通过信令却无法建立媒体连接，可只收集实际接收媒体流量的容器网卡上的 ICE 候选。将抓包中 Docker 转发的目标地址与容器网卡地址对照。以下命令显示现有 LiveKit 容器的 Compose 网络和网卡地址。[LiveKit 网卡过滤配置](https://github.com/livekit/livekit/blob/v1.13.11/config-sample.yaml#L174-L181)

```sh
vsa_livekit_id=$(sudo docker compose --env-file .env --profile sophon \
  -f deploy/compose.production.yaml ps -q livekit)
sudo docker inspect -f '{{range $name, $network := .NetworkSettings.Networks}}{{println $name $network.IPAddress}}{{end}}' "$vsa_livekit_id"
vsa_livekit_pid=$(sudo docker inspect -f '{{.State.Pid}}' "$vsa_livekit_id")
sudo nsenter -t "$vsa_livekit_pid" -n ip -o -4 addr show
```

在部署机 `.env` 中填写匹配目标地址的容器网卡名。若 `ip` 显示 `eth2@if47`，填 `eth2`。安排维护窗口重建 `livekit`，正在进行的通话会断开。

```dotenv
LIVEKIT_RTC_INTERFACE=eth2
```

```sh
sudo docker compose --env-file .env --profile sophon -f deploy/compose.production.yaml \
  up -d --no-deps --force-recreate --wait livekit
```

预期 `livekit` 为 healthy。如果重建返回 unhealthy，用下列命令查看健康检查输出。网卡不存在时检查新容器的接口名。需要恢复默认候选收集时，将 `LIVEKIT_RTC_INTERFACE` 留空并再次重建 `livekit`。

```sh
vsa_livekit_id=$(sudo docker compose --env-file .env --profile sophon \
  -f deploy/compose.production.yaml ps -q livekit)
sudo docker inspect -f '{{range .State.Health.Log}}{{println .Output}}{{end}}' "$vsa_livekit_id"
```

重建成功后核对网卡地址与媒体流量的转发目标一致，再按[浏览器媒体检查](validation.md#start-call-媒体未建连)复测。

### API 镜像的依赖下载

API 镜像按 `requirements.txt` 安装固定版本。未提供构建配置时，pip 的网络读取超时为 60 秒。依赖下载复用当前 BuildKit builder 的缓存。如果出现下载超时或已发布的固定版本提示 `from versions: none`，先用同一 builder 和 `--progress=plain` 重试上面的 API 构建命令。保留缓存可复用先前下载的包。[pip 超时与重试](https://pip.pypa.io/en/stable/cli/pip/#general-options)

如果部署网络需要指定可达的 PyPI 兼容源，在项目目录外准备 pip 配置。以下以官方 PyPI 为例，使用内部源时填部署方提供的 HTTPS `index-url`。[pip 配置格式](https://pip.pypa.io/en/stable/topics/configuration/#pip-config-file)

```ini
[global]
index-url = https://pypi.org/simple
timeout = 60
retries = 5
```

将第三步命令块中的 API 构建行替换为下面的命令，使用部署机上的实际路径执行整个命令块。构建过程通过 `pip_config` 读取该文件，使用代理 CA 时可以同时传入 `--secret id=proxy_ca,src=/实际路径/ca-bundle.crt`。[BuildKit 构建 Secret](https://docs.docker.com/build/building/secrets/)

```sh
sudo docker buildx build --progress=plain --load \
  --secret id=pip_config,src=/实际路径/pip.conf \
  -f deploy/Dockerfile.api -t "voice-service-agent-api:$vsa_image_tag" .
```

### 升级前备份数据库

通知用户结束通话后暂停 API/Web，备份当前数据库及迁移版本。重新登录后将 `vsa_backup` 设为升级备份时打印的目录。

```sh
(
  set -eu
  test -s "$vsa_backup/.env"
  old_compose() {
    sudo env DEPLOY_ENV_FILE="$vsa_backup/.env" docker compose --env-file "$vsa_backup/.env" \
      --profile sophon -f "$vsa_backup/compose.yaml" "$@"
  }
  old_compose stop -t 30 web api
  old_compose exec -T postgres psql -X -v ON_ERROR_STOP=1 -U voice_service -d voice_service -Atc \
    'SELECT version_num FROM alembic_version ORDER BY 1' > "$vsa_backup/alembic.txt"
  test -s "$vsa_backup/alembic.txt"
  old_compose exec -T postgres pg_dump -U voice_service -d voice_service -Fc > "$vsa_backup/postgres.dump"
  old_compose exec -T postgres pg_restore --list < "$vsa_backup/postgres.dump"
)
```

### 日志与 Start call

`LIVEKIT_SIGNAL_FAILED` 时，从故障设备打开 `LIVEKIT_URL` 对应的 HTTPS 根路径，确认返回 `OK` 并通过证书校验。连接超时核对 `7880/TCP` 和 API 容器的回环访问。`LIVEKIT_JOIN_REJECTED` 时核对 API 和 LiveKit 密钥。`LIVEKIT_MEDIA_FAILED` 时核对 `LIVEKIT_NODE_IP`、`7881/TCP`、`7882/UDP` 和 NAT 映射，必要时[选择媒体网卡](#选择-livekit-媒体网卡)。

API 用 `voice_session_id` 关联 `livekit_session_issued`、`livekit_stream_accepted` 和 `livekit_session_closed_before_stream`。TLS 握手早于 HTTP 请求，握手失败时 HTTP 日志可能为空。

```sh
sudo docker compose --env-file .env --profile sophon -f deploy/compose.production.yaml \
  logs --since=3m --tail=80 web api livekit
```

逐轮委派诊断可在 API 日志按 `sophon_interaction` 和对应 `conversation_id` 查找。日志包含收件、字段错误、意图、执行结果与回执状态。可见任务原文和参数在授权门户展开。

### 回滚应用

使用[备份的配置](#升级与备份)和本机旧镜像恢复 API/Web。命令先核对数据库迁移版本。如果版本不同，由维护人员根据备份处理。重新登录后将 `vsa_backup` 设为实际备份目录。

```sh
(
set -eu
test -s "$vsa_backup/alembic.txt"
sudo docker compose --env-file .env --profile sophon -f deploy/compose.production.yaml exec -T postgres \
  psql -X -v ON_ERROR_STOP=1 -U voice_service -d voice_service -Atc 'SELECT version_num FROM alembic_version ORDER BY 1' \
  > "$vsa_backup/alembic.current"
cmp "$vsa_backup/alembic.txt" "$vsa_backup/alembic.current"
set -- -f "$vsa_backup/compose.yaml"
case "$(sed -n 's/^API_CA_BUNDLE_FILE=//p' "$vsa_backup/.env" | tail -n 1)" in
  ''|'""'|"''") ;;
  *) set -- "$@" -f "$vsa_backup/compose.api-ca.yaml" ;;
esac
sudo env DEPLOY_ENV_FILE="$vsa_backup/.env" docker compose --env-file "$vsa_backup/.env" --profile sophon \
  "$@" up -d --no-deps --pull never --wait api
sudo env DEPLOY_ENV_FILE="$vsa_backup/.env" docker compose --env-file "$vsa_backup/.env" --profile sophon \
  "$@" up -d --no-deps --pull never --force-recreate --wait web
install -m 600 "$vsa_backup/.env" .env
)
```

### NVIDIA 兼容后端

在 `.env` 选择 `VOICE_PROVIDER=nvidia` 时，新增含 `/v1/realtime` 的完整 `VOICECHAT_WS_URL` 和对应的服务端 Bearer Key `VOICECHAT_API_KEY`。启动预检要求保留 `search_knowledge`、`web_search` 及其凭据。LiveKit 和 Sophon 原生 task 的 Qwen 配置适用于 `sophon_live`。使用同一启动命令。
