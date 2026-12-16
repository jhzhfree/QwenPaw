# QwenPaw 开发命令参考（支持局域网访问）

本文档记录开发环境的启动、停止与验证命令。服务显式绑定服务器 IP `192.168.24.204`，可从其他终端访问前端页面。当前环境已初始化，可直接从第 3 节开始。

## 1. 环境位置

| 项目 | 路径 / 版本 |
| --- | --- |
| 项目根目录 | `/opt/QwenPaw` |
| Python 虚拟环境 | `/opt/QwenPaw/.venv`（Python 3.12.3） |
| Node / npm | `/opt/QwenPaw/.venv/opt/node/bin`（Node 22.23.4） |
| 后端工作目录 | `/opt/QwenPaw/.venv/workdir` |
| console 构建产物 | `/opt/QwenPaw/console/dist` |
| 服务器 IP | `192.168.24.204`（以实际 `hostname -I` 为准） |
| 后端监听 | `192.168.24.204:8088`，本机 `http://127.0.0.1:8088`，远程 `http://192.168.24.204:8088` |
| 前端监听 | `192.168.24.204:5173`，本机 `http://127.0.0.1:5173`，远程 `http://192.168.24.204:5173` |

> 如需监听所有网卡，可把启动命令中的 `--host 192.168.24.204` 改为 `--host 0.0.0.0`。

## 2. 环境初始化 / 代码更新后重建

```bash
cd /opt/QwenPaw
export PATH=/opt/QwenPaw/.venv/bin:/opt/QwenPaw/.venv/opt/node/bin:$PATH
export PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple/

# Python 依赖（full 扩展暂不可用，见第 7 节）
python -m pip install -e '.[dev,test,channels]'

# 前端依赖与构建
cd /opt/QwenPaw/console
npm ci --registry=https://registry.npmmirror.com --no-audit --no-fund
npm run build

# 工作目录初始化（首次或配置缺失时；已存在则无需重复）
cd /opt/QwenPaw
export QWENPAW_WORKING_DIR=/opt/QwenPaw/.venv/workdir
export QWENPAW_TELEMETRY_DISABLED=true
qwenpaw init --defaults --accept-security
```

## 3. 通用环境变量

启动任何服务前先执行：

```bash
cd /opt/QwenPaw
export PATH=/opt/QwenPaw/.venv/bin:/opt/QwenPaw/.venv/opt/node/bin:$PATH
export QWENPAW_WORKING_DIR=/opt/QwenPaw/.venv/workdir
export QWENPAW_CONSOLE_STATIC_DIR=/opt/QwenPaw/console/dist
export QWENPAW_TELEMETRY_DISABLED=true
export NO_PROXY=localhost,127.0.0.1,192.168.24.204
export no_proxy=localhost,127.0.0.1,192.168.24.204
export SERVER_IP=192.168.24.204
export VITE_API_BASE_URL=http://192.168.24.204:8088
```

> `VITE_API_BASE_URL` 让 Vite 把 `/api` 代理到服务器 IP；若后端绑定 `127.0.0.1` 或 `0.0.0.0`，可省略（默认代理到 `http://localhost:8088`）。
>
> `NO_PROXY` 用于避免本机 HTTP 代理拦截本机/局域网请求；若代理环境变量未设置，可省略。
>
> 绑定 `0.0.0.0` 后，同一网络内的设备都能访问服务。若网络不完全可信，建议启用鉴权：
>
> ```bash
> export QWENPAW_AUTH_ENABLED=true
> export QWENPAW_AUTH_USERNAME=admin
> export QWENPAW_AUTH_PASSWORD='请替换为强密码'
> ```
>
> 首次启动会自动注册该账号；前端页面会要求登录。启用鉴权后，`/api/healthz` 也需要 Bearer Token（见第 6 节）。

## 4. 前台启动（开发推荐，Ctrl+C 停止）

终端 1 — 后端（热重载）：

```bash
cd /opt/QwenPaw
qwenpaw app --reload --host 192.168.24.204 --port 8088
```

终端 2 — 前端（HMR）：

```bash
cd /opt/QwenPaw/console
VITE_API_BASE_URL=http://192.168.24.204:8088 ./node_modules/.bin/vite --host 192.168.24.204 --port 5173
```

直接调用 Vite 可避免 `npm run dev -- --host ...` 在某些 shell 下把 `--host` 误传给 Node（报错 `node: bad option: --host`）。若坚持用 npm 脚本，必须保留 `--` 分隔符：`npm run dev -- --host 192.168.24.204 --port 5173`。

其他终端访问前端：`http://192.168.24.204:5173/`。前端通过 Vite 代理调用 `/api`，无需额外配置跨域。

停止：在对应终端按 `Ctrl+C`。

## 5. 后台启动与停止（PID 文件方式）

启动：

```bash
mkdir -p /opt/QwenPaw/.venv/run

cd /opt/QwenPaw
setsid env \
  PATH=/opt/QwenPaw/.venv/bin:/opt/QwenPaw/.venv/opt/node/bin:$PATH \
  QWENPAW_WORKING_DIR=/opt/QwenPaw/.venv/workdir \
  QWENPAW_CONSOLE_STATIC_DIR=/opt/QwenPaw/console/dist \
  QWENPAW_TELEMETRY_DISABLED=true \
  qwenpaw app --reload --host 192.168.24.204 --port 8088 \
  > /opt/QwenPaw/.venv/run/backend.log 2>&1 < /dev/null &
echo $! > /opt/QwenPaw/.venv/run/backend.pid

cd /opt/QwenPaw/console
setsid env \
  PATH=/opt/QwenPaw/.venv/opt/node/bin:$PATH \
  VITE_API_BASE_URL=http://192.168.24.204:8088 \
  ./node_modules/.bin/vite --host 192.168.24.204 --port 5173 \
  > /opt/QwenPaw/.venv/run/frontend.log 2>&1 < /dev/null &
echo $! > /opt/QwenPaw/.venv/run/frontend.pid

# 等待就绪（后端冷启动可能需约 1 分钟）
for i in $(seq 1 60); do
  code=$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' http://192.168.24.204:8088/api/healthz || true)
  [ "$code" = "200" ] && break
  sleep 2
done
```

停止：

```bash
# 按进程组停止（包含 --reload / vite 派生的子进程）
kill -- -"$(cat /opt/QwenPaw/.venv/run/backend.pid)" 2>/dev/null || true
kill -- -"$(cat /opt/QwenPaw/.venv/run/frontend.pid)" 2>/dev/null || true
rm -f /opt/QwenPaw/.venv/run/backend.pid /opt/QwenPaw/.venv/run/frontend.pid

# 等待优雅退出完成（端口释放）
for i in $(seq 1 20); do
  ss -ltn 2>/dev/null | grep -Eq ':(8088|5173)\b' || break
  sleep 1
done

# 若没有 PID 文件，可按端口清理
pkill -f 'qwenpaw app' || true
pkill -f 'vite --host' || true
```

## 6. 验证

本机验证：

```bash
curl --noproxy '*' -sS -w '\nHTTP=%{http_code}\n' http://127.0.0.1:8088/api/healthz
curl --noproxy '*' -sS -o /dev/null -w 'HTTP=%{http_code}\n' http://127.0.0.1:8088/
curl --noproxy '*' -sS -o /dev/null -w 'HTTP=%{http_code}\n' http://127.0.0.1:5173/
curl --noproxy '*' -sS -w '\nHTTP=%{http_code}\n' http://127.0.0.1:5173/api/healthz
```

其他终端验证（把 `SERVER_IP` 换成实际服务器 IP）：

```bash
export SERVER_IP=192.168.24.204
curl --noproxy '*' -sS -w '\nHTTP=%{http_code}\n' "http://$SERVER_IP:8088/api/healthz"
curl --noproxy '*' -sS -o /dev/null -w 'frontend=%{http_code}\n' "http://$SERVER_IP:5173/"
curl --noproxy '*' -sS -w '\nHTTP=%{http_code}\n' "http://$SERVER_IP:5173/api/healthz"

# 确认端口监听在 0.0.0.0
ss -ltn | grep -E ':(8088|5173)\b' || echo 'PORTS_CLOSED'
```

浏览器访问：`http://192.168.24.204:5173/`。如启用了鉴权，先登录获取 Token，再访问受保护接口：

```bash
TOKEN=$(curl --noproxy '*' -sS -X POST "http://$SERVER_IP:8088/api/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"你的密码"}' | python3 -c 'import json,sys; print(json.load(sys.stdin).get("token",""))')
curl --noproxy '*' -sS -H "Authorization: Bearer $TOKEN" "http://$SERVER_IP:8088/api/healthz"
```

正常返回：健康检查 `{"status":"ok", ...}`，HTTP 均为 `200`。后端刚启动时 `/api/healthz` 可能短暂返回 `503`，属于正常的后台初始化阶段。若远程终端无法访问，检查服务器防火墙 / 云安全组是否放行 `8088`、`5173`。

## 7. 常用开发命令

```bash
cd /opt/QwenPaw
export PATH=/opt/QwenPaw/.venv/bin:/opt/QwenPaw/.venv/opt/node/bin:$PATH

# 快速单测
QWENPAW_WORKING_DIR=$(mktemp -d) python -m pytest tests/unit -x -q --no-cov

# PR 冒烟（集成测试 p0）
python -m pytest tests/integration/ -m p0 --no-cov

# 前端格式化 / 单测
cd /opt/QwenPaw/console && npm run format && npm run test:run
```

## 8. 已知限制与注意事项

- `pip install -e '.[dev,test,full]'` 在本环境会失败：`dbt-core-experimental-parser==2.0.15` 的构建脚本需从 GitHub Releases 下载 wheel，代理返回 502，且 PyPI 镜像仅有 sdist。使用第 2 节的 `[dev,test,channels]` 替代。
- 默认模型 Provider 为 `kilo`，但未配置 API Key。实际对话需在控制台「设置 → 模型」配置密钥，或改用本地模型（Ollama / LM Studio / QwenPaw Local）。
- 代码更新后需重新构建 console 并重启后端，浏览器用 `Ctrl+Shift+R` 清缓存。
- 后端 `--reload` 会监控整个项目目录；工作目录放在 `.venv/` 下，初始化或插件安装时可能触发一次额外重载，属正常现象。
- `pre-commit install` 已执行；`pre-commit run --all-files` 需要访问 GitHub 拉取 hook 仓库，本网络环境下可能无法完成。
- 绑定 `0.0.0.0` 会让服务对同网段设备开放；默认无鉴权，仅限可信网络使用。公开的服务器应配置 `QWENPAW_AUTH_ENABLED=true` 及账号密码，并限制防火墙访问来源。
