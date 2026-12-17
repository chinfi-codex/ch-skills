"""仅供 backfill --login 交互授权。临时本机回调，令牌只在本次进程中使用。"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from collector_silicondata import AuthError, URL

ISSUER = "https://mcp.silicondata.com"
SCOPE = "gpu_index:read"


def _post(endpoint, **kwargs):
    try:
        response = requests.post(ISSUER + endpoint, **kwargs, timeout=25, allow_redirects=False)
        if response.status_code not in (200, 201):
            raise AuthError(f"Silicon Data OAuth {endpoint} HTTP {response.status_code}")
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise AuthError(f"Silicon Data OAuth {endpoint} 连接或格式异常") from None
    if not isinstance(payload, dict) or payload.get("error"):
        raise AuthError(f"Silicon Data OAuth {endpoint} 拒绝请求")
    return payload


def _code(state, launch, timeout=180):
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # URL 带授权码，禁止写入终端或日志。

        def do_GET(self):
            parts = urlsplit(self.path)
            values = parse_qs(parts.query)
            if (parts.path != "/callback" or self.headers.get("Host") != host
                    or not secrets.compare_digest(values.get("state", [""])[0].encode(), state.encode())):
                self.send_error(400)
                return
            result["code"] = values.get("code", [None])[0] if "error" not in values else None
            self.send_response(200 if result["code"] else 403)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("已收到授权回调，请返回终端。" if result["code"] else "未授权。").encode())

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        host = f"localhost:{server.server_port}"
        launch(f"http://{host}/callback")
        server.timeout = 1
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result.get("code"):
        raise AuthError("Silicon Data 未授权或本机回调超时")
    return result["code"]


def login():
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    client = {}

    def launch(redirect):
        registration = _post("/register", json={
            "client_name": "ch-gpu-compute-monitor", "redirect_uris": [redirect],
            "grant_types": ["authorization_code"], "response_types": ["code"],
            "token_endpoint_auth_method": "client_secret_post", "scope": SCOPE})
        if not registration.get("client_id") or not registration.get("client_secret"):
            raise AuthError("Silicon Data 登录客户端注册不完整")
        client.update(client_id=registration["client_id"], client_secret=registration["client_secret"],
                      redirect_uri=redirect, resource=URL)
        query = urlencode({"response_type": "code", "client_id": client["client_id"],
                           "redirect_uri": redirect, "scope": SCOPE, "resource": URL,
                           "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        if not webbrowser.open(ISSUER + "/authorize?" + query):
            raise AuthError("无法打开本机浏览器，请在桌面会话中重试")

    code = _code(state, launch)
    tokens = _post("/token", data=dict(client, grant_type="authorization_code",
                                       code=code, code_verifier=verifier))
    if (str(tokens.get("token_type")).lower() != "bearer" or not tokens.get("access_token")
            or tokens.get("scope", SCOPE) != SCOPE):
        raise AuthError("未获得 GPU 指数只读授权")
    return tokens["access_token"]
