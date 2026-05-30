### Challenge WG-13：工具呼叫與 ReAct 迴圈

- **題意摘要**：讓單檔 CLI agent 具備最小工具呼叫能力，模型可要求工具、接收工具結果後再完成回覆。
- **實作方式**：重整 `main.py` 入口，新增 `get_identity()`、`get_runtime_environment()`、`add_numbers`、`TOOLS = [add_numbers]`、串流累積函式與 `run_react_turn()`；模型以 `bind_tools()` 綁定工具。
- **遇到的問題**：系統 Python 缺少專案依賴，改用 `uv run python` 驗證；uv 需要存取使用者快取，因此以核准權限完成驗收。
- **設計決策 / 理解**：保留學生顯示名稱為 Tim，並將平台限制放在 runtime 區塊，不混入身份設定。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] WG-13 必要函式與 `TOOLS` 存在 — ✅ 通過
  - [x] identity 含解題方式與依賴管理，runtime 含 Windows heredoc 限制 — ✅ 通過
- **Agent 備註**：本題只加入 `add_numbers`，尚未加入檔案或 shell 工具；那會留到 WG-14。

### Challenge WG-14：Workspace File and Shell Tools

- **題意摘要**：讓 agent 可以安全地在 workspace 內讀寫、編輯、列目錄與執行指令。
- **實作方式**：新增 `WORKSPACE`、`resolve_workspace_path()`、`read_file`、`write_file`、`edit_file`、`list_dir`、`exec_workspace` 與 Windows 輸出解碼 fallback，並把這些工具加入 `TOOLS`。
- **遇到的問題**：PowerShell 會先解析測試字串中的 `<<`，因此驗收時改在 Python 內用 `chr(60)` 組出 heredoc 測試字串。
- **設計決策 / 理解**：所有檔案路徑都必須落在 `WORKSPACE` 內；Windows 上偵測到 heredoc 時直接回覆改用 `write_file` + `uv run python <script.py>`。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] WG-14 必要 workspace 工具存在 — ✅ 通過
  - [x] `../` 路徑逃逸會被拒絕 — ✅ 通過
  - [x] Windows heredoc 指令會被 `exec_workspace` 擋下 — ✅ 通過
- **Agent 備註**：目前尚未加入 JSONL 對話保存；那是 WG-15 的範圍。

### Challenge WG-15：Write Conversation Turns to JSONL

- **題意摘要**：每輪對話完成後保存 user、assistant、tool 訊息到 JSONL，但不保存 runtime system prompt。
- **實作方式**：新增 `_default_metadata()`、`_serialize_tool_calls()`、`_message_to_jsonl_line()`、`save_session_jsonl()`，並在主迴圈每次 `history.extend(turn_messages)` 後寫入 `session.jsonl`。
- **遇到的問題**：專案依賴需要透過 `uv run python` 驗證；一般 sandbox 權限無法讀取 uv cache，因此以核准權限完成測試。
- **設計決策 / 理解**：保存層只序列化 `HumanMessage`、`AIMessage`、`ToolMessage`，其他訊息型別會略過，確保 `SystemMessage` 不會進 session 檔。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] JSONL 寫入 helpers 存在 — ✅ 通過
  - [x] 測試寫檔包含 metadata/user/assistant — ✅ 通過
  - [x] 測試寫檔不包含 `SystemMessage` 內容 — ✅ 通過
- **Agent 備註**：目前只負責寫入新 session；啟動時讀回舊 session 會留到 WG-16。

### Challenge WG-16：Load Session JSONL on Startup

- **題意摘要**：CLI 啟動時從 JSONL session 還原歷史對話，並能跳過壞掉的資料列。
- **實作方式**：新增 `_row_to_message()` 與 `load_session_jsonl()`，支援 metadata、user、assistant、tool 列；`main()` 會先讀取 `SESSION_JSONL_PATH` 或預設 `session.jsonl`。
- **遇到的問題**：驗收命令中的 JSON 字串容易被 PowerShell/Python 跳脫干擾，改用臨時 JSONL 檔驗證後刪除。
- **設計決策 / 理解**：讀取時保留既有 metadata，壞 JSON、非物件列、未知 role 都只警告並略過，不中斷啟動流程。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] `load_session_jsonl` 與 `_row_to_message` 存在 — ✅ 通過
  - [x] 無 session 檔時回傳空 history — ✅ 通過
  - [x] 既有 session 檔可還原 history 與 metadata — ✅ 通過
  - [x] malformed JSONL row 會警告並跳過 — ✅ 通過
- **Agent 備註**：目前尚未做 token budget 裁切；下一題 WG-17 會處理歷史長度控制。

### Challenge WG-17：Token Budget and Consolidation Boundary

- **題意摘要**：用字元長度估算送模成本，當 history 太長時找出可安全略過的舊回合邊界。
- **實作方式**：新增 `get_token_budget()`、`estimate_message_tokens()`、`message_cost()`、`pick_consolidation_boundary()` 與 `select_past_for_budget()`；主迴圈送模前會依 `TOKEN_BUDGET` 決定 `past` 切片。
- **遇到的問題**：`uv run python` 仍需核准權限存取 uv cache；驗收用假 history 建出工具呼叫回合，確認裁切不落在 tool pair 中間。
- **設計決策 / 理解**：完整 `history` 繼續保留並寫入 JSONL；WG-17 只控制本輪送模型的 `past`，不做長期記憶整併。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] WG-17 必要 budget helper 存在 — ✅ 通過
  - [x] 低於預算時 history 正常送出 — ✅ 通過
  - [x] 超過預算時裁到下一個 user 回合開頭 — ✅ 通過
  - [x] 測試中未切穿 AI tool call / ToolMessage 配對 — ✅ 通過
- **Agent 備註**：目前只是裁掉送模片段；WG-19 才會把舊片段整併進長期記憶。

### Challenge WG-18：Messages Sent to the Model

- **題意摘要**：集中修復送模型的 transcript，避免載入或裁切後的無效 tool 訊息造成模型 API 錯誤。
- **實作方式**：新增 `_known_tool_call_ids()` 與 `messages_for_model()`；送模前建立 deep copy，移除 orphan `ToolMessage`，並為缺失的 tool result 補上 placeholder。
- **遇到的問題**：無明顯卡關；驗收時用假 transcript 同時測 orphan tool 與缺失 tool result。
- **設計決策 / 理解**：修復只發生在送模副本，原始 `history` 不就地修改，避免污染 JSONL 保存內容。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] `messages_for_model` 與 `_known_tool_call_ids` 存在 — ✅ 通過
  - [x] orphan `ToolMessage` 不會送給模型 — ✅ 通過
  - [x] 缺失 tool result 會補送模 placeholder — ✅ 通過
  - [x] adapter 不會修改原始 history list — ✅ 通過
- **Agent 備註**：目前尚未加入長期記憶整併；下一題 WG-19 會處理 memory merge。

### Challenge WG-19：Long-Term Memory Consolidation

- **題意摘要**：當對話超過預算時，把舊 chunk 整併到長期記憶檔，並在之後的 system prompt 讀回。
- **實作方式**：補入缺少的 `prompts/memory_merge.md` 與 `templates/memory/MEMORY.md`；新增 memory path helpers、讀寫 helpers、整併 JSON 解析、`_consolidate_pack()`、`memory_block_for_system()`、`ensure_budget_before_react()`，並在主迴圈 ReAct 前呼叫。
- **遇到的問題**：為避免驗收時真的呼叫模型，測試用 monkeypatch 模擬 `_invoke_consolidation()` 回傳整併 JSON。
- **設計決策 / 理解**：預設 memory template 不注入 system prompt；只有使用者/專案有實際長期記憶時才加入 `## Long-term Memory` 區塊。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] memory helpers 與 `ensure_budget_before_react` 存在 — ✅ 通過
  - [x] 缺少的 memory prompt/template assets 已補齊 — ✅ 通過
  - [x] 預設 memory template 不會進 system prompt — ✅ 通過
  - [x] 自訂 memory 會進 system prompt — ✅ 通過
  - [x] 超過預算時可整併 chunk 並推進 `last_consolidated` — ✅ 通過
- **Agent 備註**：目前尚未加入 SkillsLoader；下一題 WG-20 會處理技能載入與 system prompt 擴充。

### Challenge WG-20：SkillsLoader and System Prompt Injection

- **題意摘要**：載入本機 skill cards，將 always-active skill 內容與可用 skill 摘要注入 system prompt。
- **實作方式**：新增 `SkillEntry`、`split_frontmatter()`、`SkillsLoader`、`build_skills_summary()`、`SKILLS_LOADER`，並更新 `build_system_prompt()` 組合身份、長期記憶、active skills 與 skills summary。
- **遇到的問題**：無明顯卡關；驗收時建立臨時 workspace/builtin skill，確認注入後再移除測試檔。
- **設計決策 / 理解**：workspace skills 優先於 builtin skills；missing/empty skills directory 會回空清單或空 summary，不影響 agent 啟動。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] `SkillsLoader`、`SKILLS_LOADER`、`build_skills_summary` 存在 — ✅ 通過
  - [x] system prompt 保留 Tim 身分 — ✅ 通過
  - [x] active skill body 會進 `# Active Skills` — ✅ 通過
  - [x] 一般 skill 會進 `# Skills` summary — ✅ 通過
  - [x] 空 skills summary 不會崩潰 — ✅ 通過
- **Agent 備註**：目前尚未加入圖片輸入；下一題 WG-21 會處理 `/image` 和 JSONL image_path。

### Challenge WG-21：Image Input and JSONL Image Path

- **題意摘要**：支援每輪一張圖片，只在目前回合送 image_url 給模型，JSONL 僅保存相對 `image_path`。
- **實作方式**：新增 `PROJECT_ROOT`、圖片路徑/media/data URL helpers、history placeholder helpers、JSONL image fields、送模剝歷史圖 helpers，並在 CLI 加入 `/image` 與 `pending_image` 流程。
- **遇到的問題**：無明顯卡關；驗收時使用臨時 png 路徑測試 helper 行為後刪除測試檔。
- **設計決策 / 理解**：絕對路徑和逃出 project root 的圖片路徑都會拒絕；歷史圖片只保留文字 placeholder，不重新送 base64/image_url。
- **驗收結果**：
  - [x] `main.py` 語法可解析 — ✅ 通過
  - [x] image helpers 與 `/image` CLI 流程存在 — ✅ 通過
  - [x] current turn 可建立含 `image_url` 的 `HumanMessage` — ✅ 通過
  - [x] JSONL 只包含 `image_path`，不包含 base64/data URL — ✅ 通過
  - [x] 載入歷史會還原文字 placeholder — ✅ 通過
  - [x] 歷史圖片會在送模層剝除，僅目前 human 可保留圖片 — ✅ 通過
  - [x] `../` 圖片路徑逃逸會被拒絕 — ✅ 通過
- **Agent 備註**：WG-13～21 單檔能力已完成；下一題 WG-22 會進入 core/CLI split contract-first 流程。
