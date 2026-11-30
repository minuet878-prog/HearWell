# 部署聽伴公開 MCP 服務

先完成程式審查與合併，並確認自動部署成功。這份設定預計使用 VPS 上既有的 `/home/jason/hearwell`，另外開 `hearwell-mcp.service`。它只聽 `127.0.0.1:8765`，由 Nginx 將正式網站的 `/mcp` 請求轉過去。

## 1. 建立 MCP 服務

在 VPS 建立 `/etc/systemd/system/hearwell-mcp.service`。systemd 負責啟動這支服務及處理意外結束後的重啟。

```ini
[Unit]
Description=Tingpal public MCP server
After=network.target

[Service]
Type=exec
User=jason
WorkingDirectory=/home/jason/hearwell
Environment=ALLOWED_HOSTS=tingpal.tw
Environment=SITE_URL=https://tingpal.tw
ExecStart=/home/jason/hearwell/.venv/bin/python -m uvicorn screening.mcp_server.asgi:app --host 127.0.0.1 --port 8765 --no-access-log
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
InaccessiblePaths=-/home/jason/hearwell/.env -/home/jason/.ssh -/home/jason/.pgpass

[Install]
WantedBy=multi-user.target
```

如要使用瀏覽器版 Inspector，在 `[Service]` 加 `Environment=MCP_ALLOWED_ORIGINS=http://localhost:6274`。來源是瀏覽器頁面的協定、網域與埠，依實際值填寫，有多個就以逗號分隔。一般遠端 MCP 用戶端可直接連線，無須設定瀏覽器來源。

自動部署只會在這支服務已啟用時重啟它。用 `command -v systemctl` 查 VPS 上的執行檔路徑，再用 `sudo visudo -f /etc/sudoers.d/hearwell-mcp` 對 `jason` 開放下列單一指令。範例假設路徑是 `/usr/bin/systemctl`。

```sudoers
jason ALL=(root) NOPASSWD: /usr/bin/systemctl restart hearwell-mcp.service
```

驗證 unit 後，由本人啟動服務。

```bash
sudo systemd-analyze verify /etc/systemd/system/hearwell-mcp.service
sudo systemctl daemon-reload
sudo systemctl enable --now hearwell-mcp.service
systemctl status hearwell-mcp.service --no-pager
```

## 2. 設定 Nginx 轉發

將以下兩行設在 Nginx 的 `http` 區塊。首版限流以每個 IP 每秒 5 次為起點。連線日誌只記 IP、時間、方法、路徑、狀態與回應大小，依現有連線日誌保留 14 天的方式輪替。

```nginx
limit_req_zone $binary_remote_addr zone=tingpal_mcp:10m rate=5r/s;
log_format tingpal_mcp '$remote_addr [$time_local] "$request_method $uri" $status $body_bytes_sent';
```

在既有 `tingpal.tw` 的 HTTPS `server` 區塊內加上精確的 `/mcp` 路徑。短時間可連續完成 MCP 連線、列工具與呼叫，超出額度時回 `429`。 [Nginx 限流文件](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html) · [Nginx 轉發文件](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)

```nginx
location = /mcp {
    limit_req zone=tingpal_mcp burst=15 nodelay;
    limit_req_status 429;
    client_max_body_size 64k;
    access_log /var/log/nginx/tingpal-mcp.access.log tingpal_mcp;

    proxy_pass http://127.0.0.1:8765;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Cookie "";
    proxy_set_header Connection "";
    proxy_buffering off;
}
```

將上面的日誌加入現有 Nginx 的 14 天輪替設定。`sudo nginx -t` 通過後，由本人執行 `sudo systemctl reload nginx`。

## 3. 從外部驗收

從 VPS 以外的機器送 MCP 的列工具請求。回應應為 `200`，帶 `X-Robots-Tag: noindex`，內容列出五支工具。

```bash
curl -isS --fail-with-body https://tingpal.tw/mcp \
  -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  -H 'Mcp-Protocol-Version: 2025-11-25' \
  --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

用 MCP 客戶端連線同一網址，再用空參數呼叫 `estimate_hearing_aid_subsidy`。應收到 `needs_more_info`，下一題欄位為 `certificate`。確認 `https://tingpal.tw/` 也能開啟。

從同一個測試 IP 對 `/mcp` 短暫連續送出至少 25 個並行的列工具請求，確認超出額度時有 `429` 回應。等限流計數下降後，再確認單次請求能成功。

用假資料呼叫問答與聽力圖工具，放入容易辨識的假問句及點位。檢查 Nginx 的 MCP 連線日誌與服務的 `journalctl -u hearwell-mcp.service`，只應出現連線及運作資訊，查不到測試用的問句、點位或回傳內容。

如果需要下線，從 Nginx 移除 `/mcp` 區塊，驗證設定再重載 Nginx，接著執行 `sudo systemctl disable --now hearwell-mcp.service`。
