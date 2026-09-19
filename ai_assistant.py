import json
import os


TOOLS = [
    {
        "name": "get_inventory_summary",
        "description": "Get aggregate inventory totals for the authenticated user.",
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "search_products",
        "description": "Search the authenticated user's active products by name, description, category, or status.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "status": {"type": "string", "enum": ["all", "normal", "low", "out"]},
                "category": {"type": "string"},
            },
            "required": ["query", "status", "category"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "get_product_stock",
        "description": "Get stock, price, category, threshold, and status for one active product.",
        "input_schema": {
            "type": "object",
            "properties": {"product": {"type": "string"}},
            "required": ["product"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "get_stock_history",
        "description": "Get recent stock movements for one product owned by the authenticated user.",
        "input_schema": {
            "type": "object",
            "properties": {
                "product": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["product", "limit"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]

SYSTEM_PROMPT = """Anda adalah MIS Assistant, asisten inventory berbahasa Indonesia.
Jawab hanya berdasarkan hasil tool inventory milik user yang sedang login.
Jangan pernah meminta atau menebak user_id. Jangan mengarang data jika tool tidak menemukan data.
Untuk pertanyaan stok, produk, total unit, nilai inventory, status low/out-of-stock, atau riwayat, gunakan tool yang sesuai.
Jangan mengubah, menghapus, atau membuat data. Jika pertanyaan tidak terkait inventory, jawab singkat bahwa Anda hanya membantu inventory.
Gunakan angka dan nama produk dari tool, dan jawab ringkas dengan format yang mudah dibaca."""


class AssistantNotConfigured(Exception):
    pass


def _text_from_response(response):
    return "".join(block.text for block in response.content if getattr(block, "type", None) == "text").strip()


def run_assistant(message, history, execute_tool):
    try:
        import anthropic
    except ImportError as exc:
        raise AssistantNotConfigured from exc
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise AssistantNotConfigured

    client = anthropic.Anthropic()
    messages = []
    for item in history[-8:]:
        if isinstance(item, dict) and item.get("role") in ("user", "assistant") and isinstance(item.get("content"), str):
            messages.append({"role": item["role"], "content": item["content"][:2000]})
    messages.append({"role": "user", "content": message})

    for _ in range(4):
        response = client.messages.create(
            model="claude-opus-5",
            max_tokens=1200,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
        )
        tool_blocks = [block for block in response.content if getattr(block, "type", None) == "tool_use"]
        if not tool_blocks:
            return _text_from_response(response)
        messages.append({
            "role": "assistant",
            "content": [block.model_dump() if hasattr(block, "model_dump") else block for block in response.content],
        })
        results = []
        for block in tool_blocks:
            try:
                result = execute_tool(block.name, block.input or {})
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(result, ensure_ascii=False)})
            except Exception:
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": "Tool inventory gagal diproses.", "is_error": True})
        messages.append({"role": "user", "content": results})
    return "Saya belum dapat menyelesaikan pertanyaan tersebut. Silakan coba pertanyaan yang lebih spesifik."
