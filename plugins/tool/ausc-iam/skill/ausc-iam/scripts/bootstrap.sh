#!/bin/sh
# ausc-iam skill 引导脚本（macOS / Linux）：把 skill 包内的 agentctl 安装到用户数据目录，
# 供之后的无界面子命令和宿主接入物使用。
#
# 用法：sh <skill根>/scripts/bootstrap.sh
# 输出：stdout 只有一段 JSON（agentctl skill-install 的结果）。失败时 ok=false 且退出码非 0。
#   enginePath  之后所有 agentctl 子命令都用这个路径
#   state       installed（首次安装）| updated（覆盖了旧版本）| unchanged（已是同一版本）
#   version / dataDir
# 环境变量 AUSC_AGENTCTL_BIN：指定要安装的 agentctl 路径（默认取包内 bin/<系统>-<架构>/agentctl）。
# 本脚本只做定位与试运行，不修改数据目录以外的任何文件。

set -u

json_escape() {
  printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
}

fail() {
  printf '{"ok": false, "error": "%s"}\n' "$(json_escape "$1")"
  exit 2
}

# 解析脚本自身路径（宿主可能通过符号链接加载 skill）
script=$0
while [ -L "$script" ]; do
  target=$(readlink "$script") || break
  case $target in
    /*) script=$target ;;
    *) script=$(dirname "$script")/$target ;;
  esac
done
skill_root=$(cd "$(dirname "$script")/.." && pwd -P) || fail "无法定位 skill 根目录：$script"

os=$(uname -s 2>/dev/null) || fail "无法识别操作系统（uname 失败）"
arch=$(uname -m 2>/dev/null)
case $os in
  Darwin) os=darwin ;;
  Linux) os=linux ;;
  MINGW*|MSYS*|CYGWIN*) os=windows ;;
  *) fail "不支持的操作系统：${os}（skill 包内只有 Windows、macOS、Linux 的 agentctl）" ;;
esac
if [ "$os" = windows ]; then
  # Windows 只有 amd64 一种构建（ARM64 机器经系统仿真运行）
  src="$skill_root/bin/windows-amd64/agentctl.exe"
else
  case $arch in
    x86_64|amd64) arch=amd64 ;;
    arm64|aarch64) arch=arm64 ;;
    *) fail "不支持的 CPU 架构：${arch}（skill 包内只有 amd64 与 arm64 的 agentctl）" ;;
  esac
  src="$skill_root/bin/$os-$arch/agentctl"
fi
if [ -n "${AUSC_AGENTCTL_BIN:-}" ]; then src=$AUSC_AGENTCTL_BIN; fi
[ -f "$src" ] || fail "skill 包内找不到 agentctl：${src}（确认压缩包解压完整，或用环境变量 AUSC_AGENTCTL_BIN 指定已有的 agentctl）"

engine=$src
if [ ! -x "$engine" ]; then
  # 解压、同步之后常丢失可执行位：先就地补上；目录只读时复制到临时文件运行
  chmod u+x "$engine" 2>/dev/null || true
fi
if [ ! -x "$engine" ]; then
  tmp_engine=$(mktemp 2>/dev/null) || fail "无法创建临时文件，且 $src 没有执行权限；请手动执行 chmod u+x \"$src\" 后重试"
  if ! cp "$src" "$tmp_engine" 2>/dev/null; then
    rm -f "$tmp_engine"
    fail "无法执行 ${src}（没有执行权限，复制到临时目录也失败）；请手动执行 chmod u+x \"$src\" 后重试"
  fi
  chmod u+x "$tmp_engine"
  engine=$tmp_engine
  trap 'rm -f "$tmp_engine"' EXIT
fi

# 先试运行：macOS 对带隔离属性的下载文件会直接终止进程（退出码 137），这里给出处置命令而不是留下一句难懂的 killed
version_out=$("$engine" version 2>/dev/null)
code=$?
if [ "$code" -ne 0 ]; then
  if [ "$os" = darwin ] && xattr -p com.apple.quarantine "$src" >/dev/null 2>&1; then
    fail "macOS 拦截了未签名的 agentctl（隔离属性）。请先征得用户同意，再执行：xattr -d com.apple.quarantine \"$src\" ，然后重新运行本脚本"
  fi
  fail "agentctl 无法运行（退出码 ${code}）：${src}。Apple 芯片的 Mac 请确认用的是 arm64 包，Intel 芯片用 amd64 包"
fi
case $version_out in
  *"agentctl version"*) ;;
  *) fail "agentctl version 输出异常：$version_out" ;;
esac

# skill-install：把当前引擎复制到 <数据目录>/bin/ 并试运行，stdout 即结果 JSON
"$engine" skill-install
rc=$?

# 把包内 server.txt 的地址设为默认服务端：从哪个平台下载 skill 就接入哪个平台。
# config set server 的输出丢弃，保证 stdout 只有一段 JSON；设置失败不阻断安装。
server_file="$skill_root/config/server.txt"
if [ "$rc" -eq 0 ] && [ -f "$server_file" ]; then
  server_url=$(sed -e 's/\r$//' -e '/^[[:space:]]*$/d' "$server_file" | head -n 1)
  case "$server_url" in
    http://*|https://*) "$engine" config set server "$server_url" >/dev/null 2>&1 || true ;;
  esac
fi
exit "$rc"
