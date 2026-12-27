from __future__ import annotations

import json
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import controller


HOST = "127.0.0.1"
PREFERRED_PORT = 8765
LAST_HEARTBEAT = time.monotonic()


HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>DJ_Lilmar音频转换王V1.2</title>
  <style>
    :root { color-scheme: light; }
    body { margin: 0; font-family: -apple-system, "PingFang SC", sans-serif; background: #f4f6f8; color: #1f2937; }
    header { padding: 20px 28px; background: #111827; color: #ffffff; display: flex; align-items: center; justify-content: space-between; }
    h1 { font-size: 20px; margin: 0; letter-spacing: 0; }
    .status { font-size: 14px; color: #d1d5db; }
    .status strong { color: #34d399; }
    main { padding: 24px 28px 32px; max-width: 1100px; margin: 0 auto; }
    .actions { display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 20px; }
    button { border: 0; border-radius: 6px; padding: 10px 14px; font-size: 14px; background: #2563eb; color: #fff; cursor: pointer; }
    button.secondary { background: #374151; }
    button.danger { background: #b91c1c; }
    button:disabled { opacity: .45; cursor: not-allowed; }
    .panels { display: grid; grid-template-columns: 1fr; gap: 16px; }
    section { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 16px; }
    section h2 { margin: 0 0 12px; font-size: 16px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; border-bottom: 1px solid #e5e7eb; padding: 8px 6px; vertical-align: top; }
    th { color: #6b7280; font-weight: 600; }
    pre { margin: 0; white-space: pre-wrap; font-family: Menlo, monospace; font-size: 12px; background: #0f172a; color: #e5e7eb; border-radius: 6px; padding: 12px; max-height: 420px; overflow: auto; }
    .muted { color: #6b7280; }
  </style>
</head>
<body>
  <header>
    <h1>DJ_Lilmar音频转换王V1.2</h1>
    <div class="status">当前状态：<strong id="status">检查中</strong> | <span id="summary"></span></div>
  </header>
  <main>
    <div class="actions">
      <button id="start" onclick="call('/api/start')">开启监听</button>
      <button id="stop" class="danger" onclick="call('/api/stop')">停止监听</button>
      <button id="once" onclick="call('/api/once')">立即处理一次</button>
      <button class="secondary" onclick="call('/api/open')">打开输出目录</button>
      <button class="secondary" onclick="clearHistory()">清空转换记录</button>
      <button class="danger" onclick="cleanNcm()">清理旧 NCM</button>
      <button id="toggleLogButton" class="secondary" onclick="toggleLog()">隐藏日志</button>
      <button class="secondary" onclick="refresh()">刷新</button>
    </div>
    <div class="panels">
      <section>
        <h2>已转换歌曲</h2>
        <div id="tracks"><span class="muted">加载中...</span></div>
      </section>
      <section id="logSection">
        <h2>运行日志</h2>
        <pre id="log" style="display:block">加载中...</pre>
      </section>
    </div>
  </main>
  <script>
    let busy = false;
    async function call(url) {
      if (busy) return;
      busy = true;
      setButtonsDisabled(true);
      try {
        const res = await fetch(url, {method: "POST"});
        const data = await res.json();
        if (!data.ok && data.reason) {
          alert(data.reason);
        }
      } catch (err) {
        alert("请求失败: " + err);
      } finally {
        busy = false;
        setButtonsDisabled(false);
        await refresh();
      }
    }
    function setButtonsDisabled(value) {
      document.querySelectorAll("button").forEach((btn) => (btn.disabled = value));
    }
    function toggleLog() {
      const log = document.getElementById("log");
      const button = document.getElementById("toggleLogButton");
      if (log.style.display === "none") {
        log.style.display = "block";
        button.textContent = "隐藏日志";
      } else {
        log.style.display = "none";
        button.textContent = "显示日志";
      }
    }
    async function clearHistory() {
      if (!confirm("确定清空已转换歌曲记录吗？不会删除已生成的 MP3。")) return;
      try {
        const res = await fetch("/api/clear_history", {method: "POST"});
        const data = await res.json();
        alert(data.ok ? "转换记录已清空" : (data.error || "清空失败"));
        await refresh();
      } catch (err) {
        alert("请求失败: " + err);
      }
    }
    async function cleanNcm() {
      if (!confirm("确定清理网易云音乐目录中的旧 NCM 和 LRC 文件吗？此操作不可恢复。")) return;
      try {
        const res = await fetch("/api/clean_ncm", {method: "POST"});
        const data = await res.json();
        alert(data.ok ? "已清理 " + data.deleted_count + " 个 NCM/LRC 文件" : (data.error || "清理失败"));
        await refresh();
      } catch (err) {
        alert("请求失败: " + err);
      }
    }
    async function refresh() {
      const statusRes = await fetch("/api/status").then((res) => res.json());
      const tracksRes = await fetch("/api/tracks").then((res) => res.json());
      const logRes = await fetch("/api/log").then((res) => res.text());

      document.getElementById("status").textContent = statusRes.running ? "已打开监听" : "已停止";
      document.getElementById("summary").textContent =
        "已转换 " + statusRes.converted_count + " 首 | 待同步 " + statusRes.pending_count + " 首";

      const tracks = tracksRes.tracks || [];
      if (!tracks.length) {
        document.getElementById("tracks").innerHTML = '<span class="muted">暂无转换记录</span>';
      } else {
        let html = '<table><thead><tr><th>文件名</th><th>原始文件</th><th>输出路径</th><th>转换时间</th></tr></thead><tbody>';
        tracks.forEach((item) => {
          html += "<tr><td>" + escapeHtml(item.file_name) + "</td><td>" + escapeHtml(item.source) + "</td><td>" + escapeHtml(item.output) + "</td><td>" + escapeHtml(item.created_text) + "</td></tr>";
        });
        html += "</tbody></table>";
        document.getElementById("tracks").innerHTML = html;
      }

      document.getElementById("log").textContent = logRes || "暂无日志";
    }
    function escapeHtml(value) {
      return String(value || "").replace(/[&<>"']/g, (ch) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
      })[ch]);
    }
    refresh();
    setInterval(refresh, 1500);
    setInterval(async () => {
      try { await fetch("/api/heartbeat", {method: "POST"}); } catch (err) {}
    }, 3000);
  </script>
</body>
</html>
"""


def _format_time(timestamp: float) -> str:
    import datetime

    if not timestamp:
        return ""
    try:
        return datetime.datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _send_json(self, value: dict, status: int = 200) -> None:
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text: str, content_type: str = "text/plain; charset=utf-8") -> None:
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            self._send_text(HTML, "text/html; charset=utf-8")
            return
        if path == "/api/status":
            self._send_json(controller.get_status())
            return
        if path == "/api/tracks":
            tracks = controller.get_converted_tracks()
            for item in tracks:
                item["created_text"] = _format_time(item.get("created", 0))
            self._send_json({"tracks": tracks})
            return
        if path == "/api/log":
            self._send_text(controller.get_log_tail())
            return
        self._send_json({"ok": False, "reason": "not_found"}, status=404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        result: dict = {"ok": False, "reason": "unknown"}
        if path == "/api/start":
            result = controller.start_watcher()
            if not result.get("ok") and result.get("reason") == "already_running":
                result["reason"] = "监听已经在运行"
        elif path == "/api/stop":
            result = controller.stop_watcher()
            if not result.get("ok") and result.get("reason") == "not_running":
                result["reason"] = "监听当前未运行"
        elif path == "/api/once":
            result = controller.run_once()
            if not result.get("ok") and result.get("reason") == "already_running":
                result["reason"] = "监听已经在运行，请先停止监听"
            elif result.get("ok"):
                result["reason"] = ""
            else:
                result["reason"] = (result.get("stderr") or result.get("stdout") or "处理失败")[-500:]
        elif path == "/api/open":
            result = controller.open_output_dir()
            if not result.get("ok"):
                result["reason"] = "无法打开输出目录"
        elif path == "/api/heartbeat":
            global LAST_HEARTBEAT
            LAST_HEARTBEAT = time.monotonic()
            result = {"ok": True, "reason": ""}
        elif path == "/api/clear_history":
            result = controller.clear_converted_history()
            if not result.get("ok"):
                result["reason"] = result.get("error", "清空失败")
        elif path == "/api/clean_ncm":
            result = controller.clean_old_ncm_files()
            if result.get("ok"):
                result["reason"] = f"已清理 {result.get('deleted_count', 0)} 个 NCM 文件"
            else:
                result["reason"] = result.get("error", "清理失败")
        elif path == "/api/shutdown":
            result = {"ok": True, "reason": ""}
            threading.Timer(0.3, self.server.shutdown).start()
        self._send_json(result)


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((HOST, port)) == 0


def _heartbeat_monitor(server: ThreadingHTTPServer, timeout: float = 12.0) -> None:
    global LAST_HEARTBEAT
    LAST_HEARTBEAT = time.monotonic()
    while True:
        time.sleep(2.0)
        if time.monotonic() - LAST_HEARTBEAT > timeout:
            server.shutdown()
            return


def main() -> None:
    port = PREFERRED_PORT
    if _port_in_use(port):
        webbrowser.open(f"http://{HOST}:{port}/")
        return

    server = ThreadingHTTPServer((HOST, port), Handler)
    url = f"http://{HOST}:{port}/"
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    threading.Thread(target=_heartbeat_monitor, args=(server,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
