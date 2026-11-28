#!/usr/bin/env python3
"""StudioFlow MCP server (read-only).

Говорит по stdio (newline-delimited JSON-RPC 2.0, спецификация MCP) и читает CRM
через машинные API-токены со scope `crm:read`. Зависимостей нет — только stdlib.

Запуск:
    STUDIOFLOW_URL=https://crm.karpiev.ru \
    STUDIOFLOW_TOKEN=sf_tok_... \
    python3 studioflow_mcp.py

Токен никогда не попадает в stdout, stderr и сообщения об ошибках.
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

PROTOCOL_VERSION = "2024-11-05"
TIMEOUT_SECONDS = 30
MAX_PAGE = 500


def _validate_uuid(value: str, field: str) -> str:
    import uuid as _uuid
    try:
        return str(_uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise RuntimeError(f"Некорректный {field}: ожидается UUID") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # The Bearer token must never be replayed to another host via a redirect.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


class StudioFlowClient:
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.token = token

    def get(self, path: str, **params):
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        url = self.base_url + path + ("?" + query if query else "")
        request = urllib.request.Request(url, headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/json",
        })
        try:
            with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                raise RuntimeError("StudioFlow API: перенаправление отклонено") from None
            detail = "недействителен" if error.code in (401, 403) else "недоступен"
            raise RuntimeError(f"StudioFlow API ({error.code}): {detail}") from None
        except urllib.error.URLError as error:
            raise RuntimeError("StudioFlow API недоступен: " + str(error.reason)) from None


TOOLS = [
    {
        "name": "studioflow_deals",
        "description": "Список сделок CRM StudioFlow (только чтение). Поиск по названию и описанию.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "maxLength": 255, "description": "Подстрока в названии или описании"},
                "pipeline_id": {"type": "string", "format": "uuid"},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE, "default": 100},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
        },
    },
    {
        "name": "studioflow_deal",
        "description": "Карточка одной сделки StudioFlow по UUID.",
        "inputSchema": {"type": "object", "properties": {"deal_id": {"type": "string", "format": "uuid"}},
                        "required": ["deal_id"]},
    },
    {
        "name": "studioflow_clients",
        "description": "Список компаний-клиентов StudioFlow с поиском по названию.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "maxLength": 255},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE, "default": 100},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
        },
    },
    {
        "name": "studioflow_contacts",
        "description": "Список контактных лиц StudioFlow с поиском по имени, телефону и email.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "maxLength": 255},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE, "default": 100},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
        },
    },
    {
        "name": "studioflow_summary",
        "description": "Сводка выбранной студии: сделки по стадиям, число клиентов и контактов.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def make_server(client: StudioFlowClient):
    """Возвращает обработчик JSON-RPC запроса (чистая функция для тестируемости)."""

    def call_tool(name, arguments):
        if name == "studioflow_deals":
            return client.get("/api/v1/machine/deals", search=arguments.get("search"),
                              pipeline_id=arguments.get("pipeline_id"),
                              limit=arguments.get("limit", 100), offset=arguments.get("offset", 0))
        if name == "studioflow_deal":
            deal_id = _validate_uuid(str(arguments.get("deal_id", "")), "deal_id")
            return client.get("/api/v1/machine/deals/" + deal_id)
        if name == "studioflow_clients":
            return client.get("/api/v1/machine/clients", search=arguments.get("search"),
                              limit=arguments.get("limit", 100), offset=arguments.get("offset", 0))
        if name == "studioflow_contacts":
            return client.get("/api/v1/machine/contacts", search=arguments.get("search"),
                              limit=arguments.get("limit", 100), offset=arguments.get("offset", 0))
        if name == "studioflow_summary":
            return client.get("/api/v1/machine/summary")
        raise KeyError(name)

    def handle(message):
        if not isinstance(message, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Not a request"}}
        method = message.get("method")
        request_id = message.get("id")
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": request_id, "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "studioflow-mcp", "version": "0.1.0"},
            }}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}
        if method == "tools/call":
            params = message.get("params") or {}
            name = params.get("name")
            try:
                data = call_tool(name, params.get("arguments") or {})
                return {"jsonrpc": "2.0", "id": request_id, "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}}
            except KeyError:
                return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "Неизвестный инструмент: " + str(name)}}
            except RuntimeError as error:
                return {"jsonrpc": "2.0", "id": request_id, "result": {
                    "content": [{"type": "text", "text": str(error)}], "isError": True}}
            except Exception as error:  # таймаут, некорректный JSON, обрыв соединения — процесс живёт
                return {"jsonrpc": "2.0", "id": request_id, "result": {
                    "content": [{"type": "text", "text": "Ошибка запроса к StudioFlow API"}], "isError": True}}
        if request_id is None:
            return None  # уведомление ответа не требует
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Метод не найден: " + str(method)}}

    return handle


def main():
    base_url = os.environ.get("STUDIOFLOW_URL", "").strip()
    token = os.environ.get("STUDIOFLOW_TOKEN", "").strip()
    if not base_url or not token:
        sys.stderr.write("Задайте STUDIOFLOW_URL и STUDIOFLOW_TOKEN\n")
        raise SystemExit(2)
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        sys.stderr.write("STUDIOFLOW_URL должен быть HTTPS (HTTP допустим только для localhost)\n")
        raise SystemExit(2)
    client = StudioFlowClient(base_url, token)
    handle = make_server(client)
    for raw in sys.stdin.buffer:
        try:
            line = raw.decode("utf-8").strip()
            if not line:
                continue
            message = json.loads(line)
        except Exception:  # UnicodeDecodeError, JSONDecodeError, RecursionError — процесс продолжает работу
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            try:
                response = handle(message)
            except Exception:
                response = {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                            "error": {"code": -32603, "message": "Internal error"}}
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
