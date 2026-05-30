from __future__ import annotations

import copy
import base64
import json
import os
import locale
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    message_chunk_to_message,
)
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI


def get_identity() -> str:
    system_text = (
        "你是課堂程式助教，並請使用繁體中文。\n\n"
        "【解題方式】\n"
        "遇到需要修改檔案的任務，要使用 write_file。\n"
        "遇到需要執行指令的任務，要使用 exec。\n"
        "遇到需要執行 Python 腳本的任務，要使用 uv run python。\n\n"
        "【依賴管理】\n"
        "新增 Python 套件時，請使用 uv add <套件名>。\n"
        "不要用 pip install。"
    )
    nick = "Tim"
    return f"{system_text}\n\n【本場次顯示名稱】{nick}"


def _detect_shell_name() -> str:
    shell = os.environ.get("SHELL") or os.environ.get("COMSPEC") or ""
    shell_name = Path(shell).name if shell else ""
    if os.name == "nt":
        if "powershell" in shell_name.lower() or os.environ.get("PSModulePath"):
            return "PowerShell"
        return shell_name or "Windows shell"
    return shell_name or "POSIX shell"


def get_runtime_environment() -> str:
    shell_name = _detect_shell_name()
    if os.name == "nt":
        return (
            f"【執行環境】目前工具執行在 Windows / {shell_name} 環境。\n\n"
            "【平台限制】Windows shell 不支援 heredoc，禁止使用 "
            "`python - <<'PY'` 這類多行 shell 寫法。"
            "需要執行多行 Python 時，請先用 write_file 建立 .py 檔，"
            "再用 uv run python <script.py> 執行。"
        )
    return (
        f"【執行環境】目前工具執行在 Unix-like / {shell_name} 環境。\n\n"
        "需要執行多行 Python 時，建議先用 write_file 建立 .py 檔，"
        "再用 uv run python <script.py> 執行。"
    )


@tool
def add_numbers(a: float, b: float) -> float:
    """兩個數字相加並回傳結果。純算術問題必須呼叫這個工具。"""
    return float(a) + float(b)


WORKSPACE = Path.cwd().resolve()
PROJECT_ROOT = Path(__file__).resolve().parent
MEMORY_DIR = WORKSPACE / "memory"
MEMORY_PATH = MEMORY_DIR / "MEMORY.md"
HISTORY_PATH = MEMORY_DIR / "HISTORY.md"
MEMORY_TEMPLATE_PATH = WORKSPACE / "templates" / "memory" / "MEMORY.md"
MEMORY_MERGE_PROMPT_PATH = WORKSPACE / "prompts" / "memory_merge.md"
LONG_TERM_MEMORY_HEADING = "## Long-term Memory"
CONSOLIDATION_MAX_RETRIES = 3
_IMAGE_PLACEHOLDER_RE = re.compile(
    r"\n\n\[此回合曾附圖，路徑：([^\]]+)\](?:（media_type=([^）]+)）)?\s*$"
)


def resolve_workspace_path(path: str) -> Path:
    raw = Path(path)
    if raw.is_absolute():
        raise PermissionError("absolute paths are not allowed")

    target = (WORKSPACE / raw).resolve()
    try:
        target.relative_to(WORKSPACE)
    except ValueError as exc:
        raise PermissionError(f"path is outside workspace: {path}") from exc
    return target


def guess_media_type(path: Path, fallback: str = "image/png") -> str:
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    return fallback


def image_bytes_to_data_url(data: bytes, media_type: str) -> str:
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{media_type};base64,{encoded}"


def resolve_project_image_path(rel: str) -> Path:
    raw = Path(rel)
    if raw.is_absolute():
        raise PermissionError("absolute image paths are not allowed")

    full = (PROJECT_ROOT / raw).resolve()
    try:
        full.relative_to(PROJECT_ROOT)
    except ValueError as exc:
        raise PermissionError(f"image path is outside project root: {rel}") from exc
    return full


def parse_history_human_content(content: str) -> tuple[str, str | None, str | None]:
    match = _IMAGE_PLACEHOLDER_RE.search(content)
    if not match:
        return content, None, None
    text = content[: match.start()].rstrip()
    return text, match.group(1), match.group(2)


def history_human_placeholder(
    text: str,
    image_rel: str | None,
    media_type: str | None = None,
) -> HumanMessage:
    if not image_rel:
        return HumanMessage(content=text)

    marker = f"[此回合曾附圖，路徑：{image_rel}]"
    if media_type:
        marker += f"（media_type={media_type}）"
    content = f"{text}\n\n{marker}" if text else marker
    return HumanMessage(content=content)


def human_fields_for_jsonl(message: HumanMessage) -> tuple[str, str | None, str | None]:
    if isinstance(message.content, list):
        raise ValueError("do not serialize multimodal HumanMessage directly to JSONL")
    return parse_history_human_content(str(message.content))


def load_user_row_to_history_human(row: dict[str, Any]) -> HumanMessage:
    text = str(row.get("content", ""))
    image_path = row.get("image_path")
    if not image_path:
        return HumanMessage(content=text)
    media_type = row.get("media_type")
    return history_human_placeholder(
        text,
        str(image_path),
        str(media_type) if media_type else None,
    )


def build_human_message_for_current_turn(
    text: str,
    image_rel: str | None,
) -> HumanMessage:
    if not image_rel:
        return HumanMessage(content=text)

    try:
        full = resolve_project_image_path(image_rel)
    except PermissionError as exc:
        print(f"[warn] rejected image path: {exc}")
        return HumanMessage(content=text)

    if not full.is_file():
        print(f"[warn] missing image for current turn: {image_rel}")
        return HumanMessage(content=text)

    media_type = guess_media_type(full)
    data_url = image_bytes_to_data_url(full.read_bytes(), media_type)
    content: list[dict[str, Any]] = []
    if text:
        content.append({"type": "text", "text": text})
    content.append({"type": "image_url", "image_url": {"url": data_url}})
    return HumanMessage(content=content)


def _human_text_length(message: HumanMessage) -> int:
    content = message.content
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                total += len(str(block.get("text", "")))
        return total
    return len(str(content))


def _human_to_text_only_for_model(message: HumanMessage) -> HumanMessage:
    content = message.content
    if isinstance(content, str):
        return copy.deepcopy(message)
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        body = "\n".join(part for part in parts if part).strip()
        if not body:
            body = "[（無文字）此則曾含圖，已於送模層剝除圖區塊]"
        return HumanMessage(content=f"{body}\n\n[送模層已剝除歷史圖區塊]")
    return HumanMessage(content=str(content))


def _last_human_index(messages: list[BaseMessage]) -> int | None:
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return index
    return None


def _keep_image_only_on_current_human(messages: list[BaseMessage]) -> list[BaseMessage]:
    last_human = _last_human_index(messages)
    output: list[BaseMessage] = []
    for index, message in enumerate(messages):
        copied = copy.deepcopy(message)
        if isinstance(copied, HumanMessage) and last_human is not None and index != last_human:
            copied = _human_to_text_only_for_model(copied)
        output.append(copied)
    return output


@tool("read_file")
def read_file(path: str, offset: int = 1, limit: int = 200) -> str:
    """讀取 workspace 內的 UTF-8 文字檔，並回傳帶行號的內容。"""
    try:
        target = resolve_workspace_path(path)
        if not target.is_file():
            return f"Error: not a file: {path}"
        lines = target.read_text(encoding="utf-8").splitlines()
        start = max(offset - 1, 0)
        end = min(start + limit, len(lines))
        return "\n".join(
            f"{line_no}| {line}"
            for line_no, line in enumerate(lines[start:end], start + 1)
        )
    except Exception as exc:
        return f"Error: {exc}"


@tool("write_file")
def write_file(path: str, content: str) -> str:
    """整檔覆寫 workspace 內的 UTF-8 文字檔，必要時建立父資料夾。"""
    try:
        target = resolve_workspace_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"wrote {len(content)} characters to {path}"
    except Exception as exc:
        return f"Error: {exc}"


@tool("edit_file")
def edit_file(path: str, old_text: str, new_text: str, replace_all: bool = False) -> str:
    """在 workspace 內既有檔案中替換文字，預設只替換第一個符合處。"""
    try:
        target = resolve_workspace_path(path)
        text = target.read_text(encoding="utf-8")
        count = text.count(old_text)
        if count == 0:
            return "Error: old_text not found"
        if count > 1 and not replace_all:
            return "Error: old_text appears multiple times"

        target.write_text(
            text.replace(old_text, new_text, -1 if replace_all else 1),
            encoding="utf-8",
        )
        return f"edited {path}"
    except Exception as exc:
        return f"Error: {exc}"


@tool("list_dir")
def list_dir(path: str = ".", recursive: bool = False, max_entries: int = 200) -> str:
    """列出 workspace 內資料夾內容。"""
    try:
        root = resolve_workspace_path(path)
        if not root.is_dir():
            return f"Error: not a directory: {path}"

        iterator = root.rglob("*") if recursive else root.iterdir()
        entries = [str(item.relative_to(WORKSPACE)) for item in iterator][:max_entries]
        return "\n".join(entries) if entries else "(empty)"
    except Exception as exc:
        return f"Error: {exc}"


def _decode_process_output(data: bytes) -> str:
    encodings = ["utf-8", locale.getpreferredencoding(False), "cp950"]
    for encoding in dict.fromkeys(encodings):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


@tool("exec")
def exec_workspace(command: str, timeout: int = 30) -> str:
    """在 workspace 目錄執行 shell 指令，並回傳 stdout/stderr。"""
    if os.name == "nt" and ("<<" in command or "python - <<'PY'" in command):
        return (
            "Error: heredoc syntax is disabled on Windows. "
            "Use write_file to create a .py script, then run "
            "uv run python <script.py>."
        )

    child_env = os.environ.copy()
    child_env.setdefault("PYTHONUTF8", "1")
    child_env.setdefault("PYTHONIOENCODING", "utf-8")

    run_kwargs: dict[str, Any] = {
        "cwd": str(WORKSPACE),
        "shell": True,
        "capture_output": True,
        "timeout": timeout,
        "env": child_env,
    }
    if os.name == "nt":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        result = subprocess.run(command, **run_kwargs)
        stdout = _decode_process_output(result.stdout or b"")
        stderr = _decode_process_output(result.stderr or b"")
        output = (stdout + stderr).strip()
        if len(output) > 4000:
            output = output[:4000] + "\n\n[truncated]"
        if not output:
            output = "(no stdout or stderr; command finished with no captured output)"
        return f"exit_code={result.returncode}\n{output}"
    except Exception as exc:
        return f"Error: {exc}"


TOOLS = [
    add_numbers,
    read_file,
    write_file,
    edit_file,
    list_dir,
    exec_workspace,
]
_TOOL_BY_NAME: dict[str, Any] = {tool_item.name: tool_item for tool_item in TOOLS}


def _default_metadata(created_at: str | None = None) -> dict[str, Any]:
    now = datetime.now().isoformat()
    return {
        "_type": "metadata",
        "key": "session",
        "created_at": created_at or now,
        "updated_at": now,
        "metadata": {},
        "last_consolidated": 0,
    }


def _serialize_tool_calls(tool_calls: Any) -> list[dict[str, Any]]:
    if not tool_calls:
        return []

    serialized: list[dict[str, Any]] = []
    for item in tool_calls:
        if isinstance(item, dict):
            serialized.append(
                {
                    "name": str(item.get("name", "")),
                    "args": dict(item.get("args") or {}),
                    "id": str(item.get("id", "")),
                }
            )
    return serialized


def _message_to_jsonl_line(message: BaseMessage) -> str | None:
    timestamp = datetime.now().isoformat()

    if isinstance(message, HumanMessage):
        text, image_path, media_type = human_fields_for_jsonl(message)
        row: dict[str, Any] = {
            "role": "user",
            "content": text,
            "timestamp": timestamp,
        }
        if image_path:
            row["image_path"] = image_path
            if media_type:
                row["media_type"] = media_type
    elif isinstance(message, AIMessage):
        row = {
            "role": "assistant",
            "content": message.content,
            "timestamp": timestamp,
        }
        tool_calls = _serialize_tool_calls(getattr(message, "tool_calls", None))
        if tool_calls:
            row["tool_calls"] = tool_calls
    elif isinstance(message, ToolMessage):
        row = {
            "role": "tool",
            "content": message.content,
            "tool_call_id": message.tool_call_id,
            "timestamp": timestamp,
        }
        if message.name:
            row["name"] = message.name
    else:
        return None

    return json.dumps(row, ensure_ascii=False)


def save_session_jsonl(
    path: str,
    messages: list[BaseMessage],
    existing_meta: dict[str, Any] | None = None,
    last_consolidated: int = 0,
) -> dict[str, Any]:
    now = datetime.now().isoformat()
    if existing_meta is None:
        meta = _default_metadata(created_at=now)
    else:
        meta = dict(existing_meta)
        meta["_type"] = "metadata"
        meta["key"] = meta.get("key", "session")
        meta.setdefault("created_at", now)
        meta["updated_at"] = now
    meta["last_consolidated"] = max(0, min(last_consolidated, len(messages)))

    lines = [json.dumps(meta, ensure_ascii=False)]
    for message in messages:
        line = _message_to_jsonl_line(message)
        if line is not None:
            lines.append(line)

    target = resolve_workspace_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return meta


def _row_to_message(row: dict[str, Any]) -> BaseMessage | None:
    role = row.get("role")
    content = row.get("content", "")

    if role == "user":
        return load_user_row_to_history_human(row)

    if role == "assistant":
        tool_calls = row.get("tool_calls")
        if tool_calls:
            return AIMessage(
                content=content,
                tool_calls=_serialize_tool_calls(tool_calls),
            )
        return AIMessage(content=content)

    if role == "tool":
        tool_call_id = str(row.get("tool_call_id", ""))
        name = str(row.get("name", "") or "").strip() or None
        return ToolMessage(
            content=str(content),
            tool_call_id=tool_call_id,
            name=name,
        )

    return None


def load_session_jsonl(path: str) -> tuple[list[BaseMessage], dict[str, Any] | None]:
    target = resolve_workspace_path(path)
    if not target.exists():
        return [], None

    messages: list[BaseMessage] = []
    meta: dict[str, Any] | None = None

    with target.open(encoding="utf-8") as file:
        for line_no, raw_line in enumerate(file, 1):
            line = raw_line.strip()
            if not line:
                continue

            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                print(f"Warning: skipped malformed JSONL row {line_no}: {exc}")
                continue

            if not isinstance(row, dict):
                print(f"Warning: skipped non-object JSONL row {line_no}")
                continue

            if row.get("_type") == "metadata":
                meta = row
                continue

            message = _row_to_message(row)
            if message is None:
                print(f"Warning: skipped unsupported JSONL row {line_no}")
                continue
            messages.append(message)

    return messages, meta


def read_memory_md() -> str:
    if not MEMORY_PATH.is_file():
        return ""
    return MEMORY_PATH.read_text(encoding="utf-8").strip()


def write_memory_md(content: str) -> None:
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    MEMORY_PATH.write_text(content.strip() + "\n", encoding="utf-8")


def append_history_log(line: str) -> None:
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    one_line = " ".join(line.split())
    with HISTORY_PATH.open("a", encoding="utf-8") as file:
        file.write(f"[{timestamp}] {one_line}\n")


def load_memory_merge_prompt() -> str:
    return MEMORY_MERGE_PROMPT_PATH.read_text(encoding="utf-8")


def is_default_memory_template(content: str) -> bool:
    if not content.strip():
        return True
    if not MEMORY_TEMPLATE_PATH.is_file():
        return False
    return content.strip() == MEMORY_TEMPLATE_PATH.read_text(encoding="utf-8").strip()


def memory_block_for_system() -> str:
    body = read_memory_md()
    if not body or is_default_memory_template(body):
        return ""
    return f"{LONG_TERM_MEMORY_HEADING}\n\n{body}"


@dataclass
class SkillEntry:
    name: str
    path: str
    source: str
    description: str
    always: bool
    body: str


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text

    lines = text.splitlines()
    end: int | None = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        return {}, text

    meta: dict[str, str] = {}
    for raw_line in lines[1:end]:
        if ":" not in raw_line:
            continue
        key, value = raw_line.split(":", 1)
        meta[key.strip()] = value.strip()

    body = "\n".join(lines[end + 1 :]).strip()
    return meta, body


class SkillsLoader:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve()
        self.workspace_skills = self.workspace / "skills"
        self.builtin_skills = self.workspace / "builtin_skills"
        self.workspace_skills.mkdir(parents=True, exist_ok=True)
        self.builtin_skills.mkdir(parents=True, exist_ok=True)

    def _skill_path_for_read(self, skill_file: Path) -> str:
        return skill_file.resolve().relative_to(self.workspace).as_posix()

    def _entries_from_dir(
        self,
        root: Path,
        source: str,
        skip: set[str],
    ) -> list[SkillEntry]:
        if not root.exists():
            return []

        entries: list[SkillEntry] = []
        for skill_dir in sorted(root.iterdir(), key=lambda path: path.name):
            skill_file = skill_dir / "SKILL.md"
            if not skill_dir.is_dir() or not skill_file.is_file():
                continue
            if skill_dir.name in skip:
                continue

            text = skill_file.read_text(encoding="utf-8")
            meta, body = split_frontmatter(text)
            name = skill_dir.name
            description = meta.get("description") or name
            always = meta.get("always", "false").lower() == "true"
            entries.append(
                SkillEntry(
                    name=name,
                    path=self._skill_path_for_read(skill_file),
                    source=source,
                    description=description,
                    always=always,
                    body=body,
                )
            )
        return entries

    def list_skills(self) -> list[SkillEntry]:
        workspace_entries = self._entries_from_dir(
            self.workspace_skills,
            "workspace",
            set(),
        )
        workspace_names = {entry.name for entry in workspace_entries}
        builtin_entries = self._entries_from_dir(
            self.builtin_skills,
            "builtin",
            workspace_names,
        )
        return workspace_entries + builtin_entries

    def load_skill(self, name: str) -> str | None:
        for root in (self.workspace_skills, self.builtin_skills):
            skill_file = root / name / "SKILL.md"
            if skill_file.is_file():
                return skill_file.read_text(encoding="utf-8")
        return None


def build_skills_summary(entries: list[SkillEntry]) -> str:
    summarized = [entry for entry in entries if not entry.always]
    if not summarized:
        return ""
    return "\n".join(
        f"- **{entry.name}** - {entry.description} `{entry.path}`"
        for entry in summarized
    )


SKILLS_LOADER = SkillsLoader(WORKSPACE)


def build_system_prompt() -> str:
    parts = [get_runtime_environment(), get_identity()]
    memory = memory_block_for_system()
    if memory:
        parts.append(memory)

    entries = SKILLS_LOADER.list_skills()
    active = [entry for entry in entries if entry.always]
    if active:
        body = "\n\n---\n\n".join(
            f"### Skill: {entry.name}\n\n{entry.body}" for entry in active
        )
        parts.append(f"# Active Skills\n\n{body}")

    summary = build_skills_summary(entries)
    if summary:
        intro = (
            "下列技能可擴充你的能力。若要使用某技能，請用 read_file 讀取清單中"
            "該技能路徑下的 SKILL.md。\n"
            "若該技能需額外套件或環境，請先依 SKILL.md 或專案說明安裝相依項目後再操作。\n\n"
        )
        parts.append("# Skills\n\n" + intro + summary)

    return "\n\n---\n\n".join(parts)


def _message_plaintext(message: BaseMessage) -> str:
    if isinstance(message, HumanMessage):
        role = "user"
    elif isinstance(message, AIMessage):
        role = "assistant"
    elif isinstance(message, ToolMessage):
        role = "tool"
    else:
        role = "other"

    content = message.content if isinstance(message.content, str) else str(message.content)
    extra = ""
    if isinstance(message, AIMessage) and message.tool_calls:
        names = [
            str(tool_call.get("name", ""))
            for tool_call in message.tool_calls
            if isinstance(tool_call, dict)
        ]
        extra = f" [tool_calls: {', '.join(names)}]"
    return f"{role}{extra}: {content}"


def _chunk_to_text(chunk: list[BaseMessage]) -> str:
    return "\n".join(_message_plaintext(message) for message in chunk)


def _parse_consolidation_json(text: str) -> dict[str, str] | None:
    text = text.strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            parsed = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None

    if not isinstance(parsed, dict):
        return None
    if "history_entry" not in parsed or "memory_update" not in parsed:
        return None
    return {
        "history_entry": str(parsed["history_entry"]),
        "memory_update": str(parsed["memory_update"]),
    }


def _invoke_consolidation(
    consolidation_llm: ChatOpenAI,
    chunk_text: str,
    existing_memory: str,
) -> dict[str, str] | None:
    system_prompt = load_memory_merge_prompt()
    user_prompt = (
        f"## CURRENT MEMORY\n{existing_memory or '（空）'}\n\n"
        f"## CONVERSATION CHUNK\n{chunk_text}\n\n"
        "僅回傳 JSON，不要其他文字。"
    )
    response = consolidation_llm.invoke(
        [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ]
    )
    content = response.content if isinstance(response.content, str) else str(response.content)
    return _parse_consolidation_json(content)


def _consolidate_pack(
    consolidation_llm: ChatOpenAI,
    chunk: list[BaseMessage],
    existing_memory: str,
) -> None:
    if not chunk:
        return

    chunk_text = _chunk_to_text(chunk)
    for _attempt in range(CONSOLIDATION_MAX_RETRIES):
        parsed = _invoke_consolidation(consolidation_llm, chunk_text, existing_memory)
        if parsed is None:
            continue

        history_entry = " ".join(parsed["history_entry"].split())
        memory_update = parsed["memory_update"].strip()
        write_memory_md(memory_update)
        append_history_log(history_entry or "(nothing)")
        return

    append_history_log(f"[CONSOLIDATION-FAILED] {' '.join(chunk_text.split())[:200]}")


def get_token_budget() -> int:
    raw = os.getenv("TOKEN_BUDGET", "200000")
    try:
        budget = int(raw)
    except ValueError:
        return 200000
    return budget if budget > 0 else 200000


def estimate_message_tokens(message: BaseMessage) -> int:
    if isinstance(message, HumanMessage):
        return _human_text_length(message)
    content = message.content
    if isinstance(content, str):
        return len(content)
    return len(str(content))


def message_cost(messages: list[BaseMessage]) -> int:
    return sum(estimate_message_tokens(message) for message in messages)


def pick_consolidation_boundary(
    messages: list[BaseMessage],
    last_consolidated: int,
    tokens_to_remove: int,
) -> tuple[int, int] | None:
    start = max(0, min(last_consolidated, len(messages)))
    if start >= len(messages) or tokens_to_remove <= 0:
        return None

    removed_tokens = 0
    last_boundary: tuple[int, int] | None = None
    for index in range(start, len(messages)):
        message = messages[index]
        if index > start and isinstance(message, HumanMessage):
            last_boundary = (index, removed_tokens)
            if removed_tokens >= tokens_to_remove:
                return last_boundary
        removed_tokens += estimate_message_tokens(message)

    return last_boundary


def select_past_for_budget(
    system_text: str,
    history: list[BaseMessage],
    human_message: HumanMessage,
    last_consolidated: int,
) -> tuple[list[BaseMessage], int]:
    budget = get_token_budget()
    past = history[last_consolidated:]
    cost = len(system_text) + message_cost([*past, human_message])
    if cost <= budget:
        return past, last_consolidated

    tokens_to_remove = cost - budget
    boundary = pick_consolidation_boundary(history, last_consolidated, tokens_to_remove)
    if boundary is None:
        return past, last_consolidated

    trim_index, removed_tokens = boundary
    print(
        f"（WG-17：本輪輸入超過 TOKEN_BUDGET={budget}，"
        f"暫時略過前 {trim_index} 則舊訊息，約移除 {removed_tokens} 字元。）"
    )
    return history[trim_index:], trim_index


def ensure_budget_before_react(
    consolidation_llm: ChatOpenAI,
    history: list[BaseMessage],
    last_consolidated: int,
    human_message: HumanMessage,
) -> int:
    budget = get_token_budget()

    while True:
        system_text = build_system_prompt()
        past = history[last_consolidated:]
        cost = len(system_text) + message_cost([*past, human_message])
        if cost <= budget:
            return last_consolidated

        boundary = pick_consolidation_boundary(
            history,
            last_consolidated,
            cost - budget,
        )
        if boundary is None or boundary[0] <= last_consolidated:
            return last_consolidated

        final_index, removed_tokens = boundary
        pack = history[last_consolidated:final_index]
        print(
            f"（WG-19：超過 TOKEN_BUDGET={budget}，整併 "
            f"history[{last_consolidated}:{final_index}]，約 {removed_tokens} 字元。）"
        )
        _consolidate_pack(consolidation_llm, pack, read_memory_md())
        last_consolidated = final_index


def _known_tool_call_ids(messages: list[BaseMessage], before_index: int) -> set[str]:
    ids: set[str] = set()
    for message in messages[:before_index]:
        if not isinstance(message, AIMessage):
            continue
        for tool_call in message.tool_calls or []:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = tool_call.get("id")
            if tool_call_id:
                ids.add(str(tool_call_id))
    return ids


def messages_for_model(messages: list[BaseMessage]) -> list[BaseMessage]:
    model_messages: list[BaseMessage] = copy.deepcopy(messages)

    kept: list[BaseMessage] = []
    for message in model_messages:
        if isinstance(message, ToolMessage):
            tool_call_id = str(message.tool_call_id or "")
            known_ids = _known_tool_call_ids(kept, len(kept))
            if tool_call_id and tool_call_id in known_ids:
                kept.append(message)
            continue
        kept.append(message)

    unavailable_tool_text = "[Tool result unavailable - call was interrupted or lost]"
    index = 0
    while index < len(kept):
        message = kept[index]
        if not isinstance(message, AIMessage) or not message.tool_calls:
            index += 1
            continue

        next_index = index + 1
        responded: set[str] = set()
        while next_index < len(kept) and isinstance(kept[next_index], ToolMessage):
            responded.add(str(kept[next_index].tool_call_id or ""))
            next_index += 1

        insert_at = next_index
        for tool_call in message.tool_calls:
            if not isinstance(tool_call, dict):
                continue
            tool_call_id = str(tool_call.get("id", "") or "")
            if not tool_call_id or tool_call_id in responded:
                continue
            name = str(tool_call.get("name", "") or "").strip() or None
            kept.insert(
                insert_at,
                ToolMessage(
                    content=unavailable_tool_text,
                    tool_call_id=tool_call_id,
                    name=name,
                ),
            )
            insert_at += 1
        index += 1

    return _keep_image_only_on_current_human(kept)


def _stream_model_response(
    llm_tools: Any,
    messages: list[BaseMessage],
    on_token: Any | None = None,
) -> AIMessage:
    acc: AIMessageChunk | None = None
    for chunk in llm_tools.stream(messages):
        acc = chunk if acc is None else acc + chunk
        content = chunk.content
        if isinstance(content, str) and content:
            if on_token is not None:
                on_token(content)
            else:
                print(content, end="", flush=True)

    if acc is None:
        return AIMessage(content="")
    return message_chunk_to_message(acc)


def _run_bound_tool(name: str, args: dict[str, Any]) -> str:
    tool_obj = _TOOL_BY_NAME.get(name)
    if tool_obj is None:
        return f"Error: unknown tool {name!r}"
    try:
        return str(tool_obj.invoke(dict(args or {})))
    except Exception as exc:
        return f"Error running tool {name}: {exc}"


def run_react_turn(
    llm_tools: Any,
    system_text: str,
    past: list[BaseMessage],
    human_message: HumanMessage,
    history_human: HumanMessage | None = None,
    on_token: Any | None = None,
) -> tuple[str, list[BaseMessage]]:
    messages: list[BaseMessage] = [
        SystemMessage(content=system_text),
        *past,
        human_message,
    ]
    turn_start = 1 + len(past)

    while True:
        response = _stream_model_response(
            llm_tools,
            messages_for_model(messages),
            on_token,
        )
        messages.append(response)
        print()

        if not response.tool_calls:
            break

        for tool_call in response.tool_calls:
            name = str(tool_call["name"])
            args = dict(tool_call.get("args") or {})
            result = _run_bound_tool(name, args)
            print(f"\n[工具 {name}]\n{result}\n", flush=True)
            messages.append(
                ToolMessage(
                    content=result,
                    tool_call_id=str(tool_call["id"]),
                    name=name,
                )
            )

    final_content = response.content
    final_text = final_content if isinstance(final_content, str) else str(final_content)
    turn_messages = messages[turn_start:]
    if history_human is not None and turn_messages:
        turn_messages = [history_human, *turn_messages[1:]]
    return final_text.strip(), turn_messages


class Agent:
    def __init__(
        self,
        llm: ChatOpenAI,
        session_path: str,
        history: list[BaseMessage],
        session_meta: dict[str, Any] | None,
        last_consolidated: int,
    ) -> None:
        self.llm = llm
        self.llm_tools = llm.bind_tools(TOOLS)
        self.session_path = session_path
        self.history = history
        self.session_meta = session_meta
        self.last_consolidated = last_consolidated

    @classmethod
    def from_env(cls, session_path: str | None = None) -> "Agent":
        load_dotenv()
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("尚未設定 OPENAI_API_KEY。")

        resolved_session_path = session_path or os.getenv(
            "SESSION_JSONL_PATH",
            "session.jsonl",
        )
        history, session_meta = load_session_jsonl(resolved_session_path)
        last_consolidated = (
            int(session_meta.get("last_consolidated", 0) or 0)
            if session_meta
            else 0
        )
        llm = ChatOpenAI(
            model="gpt-5.4-mini",
            temperature=0.2,
            api_key=api_key,
        )
        return cls(
            llm=llm,
            session_path=resolved_session_path,
            history=history,
            session_meta=session_meta,
            last_consolidated=last_consolidated,
        )

    def chat(
        self,
        user_text: str,
        *,
        image_path: str | None = None,
        on_token: Any | None = None,
    ) -> str:
        media_type: str | None = None
        if image_path:
            media_type = guess_media_type(resolve_project_image_path(image_path))

        history_human = history_human_placeholder(user_text, image_path, media_type)
        human_message = build_human_message_for_current_turn(user_text, image_path)

        previous_consolidated = self.last_consolidated
        self.last_consolidated = ensure_budget_before_react(
            self.llm,
            self.history,
            self.last_consolidated,
            history_human,
        )
        if self.last_consolidated != previous_consolidated:
            self.session_meta = save_session_jsonl(
                self.session_path,
                self.history,
                self.session_meta,
                self.last_consolidated,
            )

        system_text = build_system_prompt()
        past, self.last_consolidated = select_past_for_budget(
            system_text,
            self.history,
            human_message,
            self.last_consolidated,
        )
        reply, turn_messages = run_react_turn(
            self.llm_tools,
            system_text,
            past,
            human_message,
            history_human,
            on_token,
        )
        self.history.extend(turn_messages)
        self.session_meta = save_session_jsonl(
            self.session_path,
            self.history,
            self.session_meta,
            self.last_consolidated,
        )
        return reply
