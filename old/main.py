from __future__ import annotations

from agent_core import Agent, get_token_budget


def main() -> None:
    try:
        agent = Agent.from_env()
    except RuntimeError as exc:
        print(exc)
        return

    if agent.history:
        print(
            f"已從 {agent.session_path!r} 載入 {len(agent.history)} 則歷史訊息；"
            f" last_consolidated={agent.last_consolidated}。"
        )
    else:
        print("尚無可載入歷史；從空對話開始。")
    print(f"（WG-17 TOKEN_BUDGET={get_token_budget()}，以字元長度估算。）")
    print("（WG-21 附圖：輸入 `/image 相對路徑` 後再輸入文字；或 `/image 路徑 問題`。）")

    pending_image: str | None = None

    while True:
        user_line = input("你的問題:").strip()
        if user_line.lower() in ("end", "quit", "exit", "q"):
            break
        if not user_line:
            print("你沒輸入問題啊!")
            continue

        image_path: str | None = None
        user_text = user_line

        if user_line.startswith("/image "):
            rest = user_line[len("/image ") :].strip()
            if not rest:
                print("（用法：`/image 相對路徑`，下一行輸入文字；或 `/image 路徑 問題`）")
                continue
            parts = rest.split(maxsplit=1)
            image_path = parts[0]
            if len(parts) > 1:
                user_text = parts[1].strip()
            else:
                pending_image = image_path
                print(f"（已選附圖 {image_path!r}，請輸入本輪文字）")
                continue
        elif pending_image is not None:
            image_path = pending_image
            pending_image = None

        print("助手:", end="", flush=True)
        try:
            agent.chat(user_text, image_path=image_path, on_token=lambda token: print(token, end="", flush=True))
        except PermissionError as exc:
            print(f"\n[warn] rejected image path: {exc}")
            continue
        print()
        print(f"（已寫入 {agent.session_path!r}，共 {len(agent.history)} 則累積訊息。）")


if __name__ == "__main__":
    main()
