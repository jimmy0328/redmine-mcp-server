# redmine-mcp-server

讓 Claude Code（或其他 MCP client）直接操作自架 Redmine 的 MCP server，用 Python 撰寫（官方 `mcp` SDK v2，stdio）。

## 工具

| Tool | 用途 |
|---|---|
| `redmine_list_issues` | 依專案、指派人（`me`）、作者、狀態、tracker、主旨關鍵字、更新日期篩選 issue，支援分頁 |
| `redmine_get_issue` | 單一 issue 詳細資料：描述、子任務、關聯、留言/變更歷史、可轉換的下一個狀態 |
| `redmine_create_issue` | 建立 issue（預設指派給自己） |
| `redmine_update_issue` | 改狀態、指派、欄位、完成度，或加留言（notes） |
| `redmine_log_time` | 記錄工時 |
| `redmine_list_time_entries` | 查詢工時紀錄 |
| `redmine_list_projects` | 列出專案（可用名稱/identifier 篩選） |
| `redmine_get_reference_data` | 查 tracker / 狀態 / 優先度 / 工時活動 / 目前使用者 / 專案設定 / 專案成員的 ID |
| `redmine_start_issue_branch` | 類似 `bin/git-story`：從 `develop` 開 `<tracker>/<id>-<主旨>` 分支並把 issue 改成「進行中」 |

## 安裝

需要 Python 3.10+ 和 [uv](https://docs.astral.sh/uv/)。

```sh
cd redmine-mcp-server
uv sync
```

Redmine 端要先開啟 **管理 → 設定 → API → 啟用 REST web service**，
API key 在 **我的帳戶 → API 存取金鑰**（每個人用自己的金鑰，操作會以該帳號的身分與權限進行）。

## 啟動

這是 stdio MCP server，**不需要自己開著跑**：註冊到 MCP client 後，client 會在需要時把它當子行程啟動，關閉時一起結束。

以下 `<網址>`、`<金鑰>` 換成自己的值，路徑換成 `redmine-mcp-server` 的絕對路徑。

### Claude Code（CLI / VS Code / JetBrains）

#### 1. 登入 Claude Code

```sh
claude    # 第一次啟動會開瀏覽器引導登入，完成後輸入 /exit 離開
```

#### 2. 註冊 MCP server

```sh
claude mcp add redmine --scope user \
  -e REDMINE_URL=<網址> \
  -e REDMINE_API_KEY=<金鑰> \
  -- uv --directory /絕對路徑/redmine-mcp-server run redmine-mcp
```

- `--scope user`：所有專案都能用；只想在目前專案用改成 `--scope local`
- 設定存在 `~/.claude.json`，金鑰不會進 repo
- 要改網址或金鑰：`claude mcp remove redmine` 後重新 `add`

#### 3. 確認

```sh
claude mcp list    # 看到 redmine: … - ✔ Connected 即成功
```

或在新開的 Claude Code 工作階段輸入 `/mcp`，確認 `redmine` 為 connected（已開著的工作階段不會載入新加的 server）。
顯示 Failed 時，用下方「手動測試」的直接啟動看錯誤訊息。

### Claude Desktop / Cursor

編輯 `~/Library/Application Support/Claude/claude_desktop_config.json`（Cursor 為 `~/.cursor/mcp.json`）：

```json
{
  "mcpServers": {
    "redmine": {
      "command": "/Users/<you>/.local/bin/uv",
      "args": ["--directory", "/絕對路徑/redmine-mcp-server", "run", "redmine-mcp"],
      "env": { "REDMINE_URL": "<網址>", "REDMINE_API_KEY": "<金鑰>" }
    }
  }
}
```

`command` 要寫 `uv` 的完整路徑（`which uv`），因為 GUI app 讀不到 shell 的 PATH。改完要完全重開 app。

### 手動測試

```sh
# 直接啟動：停住等待輸入代表成功（Ctrl+C 結束）；缺環境變數會印出錯誤並結束
REDMINE_URL=<網址> REDMINE_API_KEY=<金鑰> uv run redmine-mcp

# MCP Inspector：網頁介面逐一呼叫工具，看參數與回傳
REDMINE_URL=<網址> REDMINE_API_KEY=<金鑰> npx @modelcontextprotocol/inspector uv run redmine-mcp
```

### 使用範例

在 Claude Code 直接用自然語言：

- 「列出指派給我、最近更新的 10 個 Redmine issue」
- 「看 #123 的內容和留言」
- 「依 #123 開分支開始做」（在 Claude Code 所在的 repo 從 `develop` 開分支，並把 issue 改成 In Progress）
- 「在 #123 記 2 小時工時，備註 修正登入流程」

## 環境變數

| 變數 | 必填 | 說明 |
|---|---|---|
| `REDMINE_URL` | ✓ | Redmine 網址，例如 `https://redmine.example.com`（子路徑也可以，如 `https://example.com/redmine`） |
| `REDMINE_API_KEY` | ✓ | API 存取金鑰 |
| `REDMINE_IN_PROGRESS_STATUS_ID` | | 「進行中」狀態的 ID。沒設的話會找名稱為 In Progress / 進行中 / 處理中 / Doing 的狀態 |
| `REDMINE_BRANCH_BASE` | | 開分支的 base，預設 `develop` |
| `REDMINE_TIMEOUT_MS` | | API 逾時，預設 30000 |
| `REDMINE_CA_BUNDLE` | | 自簽憑證的 CA 檔路徑 |
| `REDMINE_VERIFY_SSL` | | 設 `false` 關閉 SSL 驗證（只建議內網測試用） |

## 運作方式

```
 你：「依 #123 開分支開始做」
        │
        ▼
┌──────────────┐  stdio (JSON-RPC)  ┌──────────────────┐  HTTPS + X-Redmine-API-Key  ┌──────────────┐
│  Claude Code │ ─────────────────▶ │ redmine-mcp      │ ──────────────────────────▶ │ Redmine      │
│ （模型決定    │ ◀───────────────── │ （Python 子行程） │ ◀────────────────────────── │ REST API     │
│  呼叫哪個工具）│     工具結果文字    │                  │          JSON 回應          └──────────────┘
└──────────────┘                    │                  │ ── git 指令 ──▶ 本機 repo（開分支）
                                    └──────────────────┘
```

Claude 不會直接連 Redmine，所有請求都經過這個 server 轉送。

1. **啟動**：client 依註冊的指令（`uv … run redmine-mcp`）啟動子行程，執行 `redmine_mcp.server:main`。`main()` 檢查 `REDMINE_URL`、`REDMINE_API_KEY` 後呼叫 `mcp.run()`，透過 stdin/stdout 收發 JSON-RPC 訊息。
2. **握手**：client 詢問有哪些工具，server 回傳 9 個工具的名稱、說明（函式 docstring，模型靠它判斷何時使用）、參數 JSON Schema（由函式型別註記自動產生），以及 annotations（只讀／會修改資料）。
3. **呼叫**：模型選定工具與參數，例如 `redmine_list_issues({"assigned_to": "me"})`：
   - SDK 先驗證參數，不合法（如 `limit=500`）直接回錯誤給模型，不會打到 Redmine
   - 工具函式把參數轉成 Redmine 查詢，由 `client.py` 用 httpx 送出，例如
     `GET /issues.json?assigned_to_id=me&status_id=open&sort=updated_on:desc&limit=25`
   - `formatting.py` 把 JSON 整理成 Markdown（或 `response_format="json"` 時回傳結構化資料），附上分頁提示；超過 25,000 字會減少筆數，不會截斷內容
   - 模型讀結果後用自然語言回答
4. **「me」的轉換**：Redmine 查詢支援 `assigned_to_id=me`，但建立 issue、記工時需要數字 ID，所以 `client.resolve_user("me")` 會呼叫一次 `/users/current.json` 取得自己的 ID 並快取。
5. **開分支**（`redmine_start_issue_branch`，唯一會動本機的工具）：
   1. `GET /issues/<id>.json?include=allowed_statuses` 取得主旨、tracker 與可切換的狀態
   2. 組出分支名稱（規則同 `bin/git-story`，git 不允許的字元換成 `-`），用 `git check-ref-format` 驗證
   3. `git checkout -b <分支> develop`（工作目錄為 client 啟動位置，或 `repo_path`）
   4. 找到 In Progress 狀態並 `PUT /issues/<id>.json` 更新；這步失敗時分支已建立，只在結果中加警告
6. **錯誤處理**：`client.py` 把 HTTP 錯誤轉成附帶下一步建議的 `ToolError`，回給模型 `isError: true`，模型可以自行修正：

   | Redmine 回應 | 模型看到的訊息 |
   |---|---|
   | 401 | 金鑰被拒，檢查 `REDMINE_API_KEY` 與 REST API 設定 |
   | 403 | 此帳號在該專案沒有權限 |
   | 404 | 找不到，用 list 工具查正確 ID |
   | 422 | 欄位驗證失敗（附 Redmine 原因），用 `redmine_get_reference_data` 查合法 ID |
   | 逾時／連不上 | 檢查網址、VPN、憑證 |

## 常見問題

| 狀況 | 處理 |
|---|---|
| `/mcp` 顯示 failed | 用「手動測試」的直接啟動看錯誤；常見是路徑錯或沒跑 `uv sync` |
| 工具回傳 API key 被拒 | 檢查金鑰，以及 Redmine 是否啟用 REST web service |
| 連不到 Redmine | 確認網址、VPN；自簽憑證設 `REDMINE_CA_BUNDLE` |
| 開分支沒改狀態 | 狀態名稱不是 In Progress / 進行中 時，設 `REDMINE_IN_PROGRESS_STATUS_ID` |

## 開發

```sh
uv run python tests/smoke.py        # 用 tests/mock_redmine.py 的假 Redmine 跑完整流程，不碰正式資料
npx @modelcontextprotocol/inspector uv run redmine-mcp   # 互動測試（需設定上面的環境變數）
```

## 結構

```
src/redmine_mcp/
├── server.py      # MCPServer 與所有 tools、main()
├── client.py      # Redmine REST client（httpx）、錯誤訊息、環境變數、「me」轉換
├── formatting.py  # Markdown / JSON 輸出、分頁與長度上限
└── git_branch.py  # 分支命名、git 指令、找 In Progress 狀態
tests/
├── mock_redmine.py  # 假 Redmine
└── smoke.py         # 端對端自我檢查
```
