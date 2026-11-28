# MCP-сервер StudioFlow (read-only, этап 01)

`mcp-server/studioflow_mcp.py` — сервер Model Context Protocol для работы ассистентов (Hermes, Claude, Codex) с данными CRM без выдачи им лишних прав.

## Принципы

- **Только чтение.** Инструменты вызывают исключительно `GET /api/v1/machine/*`, требующий scope `crm:read`. Изменить данные через этот сервер нельзя.
- **Минимальные секреты.** Серверу нужны два значения из окружения: `STUDIOFLOW_URL` и `STUDIOFLOW_TOKEN` (`sf_tok_...`). Токен не пишется в stdout/stderr/сообщения об ошибках; ответы API при 401/403 заменяются на «недействителен».
- **Без зависимостей.** Только stdlib Python 3.12: транспорт — newline-delimited JSON-RPC 2.0 по stdio (спецификация MCP), HTTP — `urllib`.
- **Отказы безопасны.** Недоступность CRM → инструмент возвращает `isError: true` с человекочитаемым текстом, а не стек.

## Инструменты

| Инструмент | Аргументы | API |
| --- | --- | --- |
| `studioflow_deals` | search, pipeline_id, limit≤500, offset | `GET /machine/deals` |
| `studioflow_deal` | deal_id (обязателен) | `GET /machine/deals/{id}` |
| `studioflow_clients` | search, limit, offset | `GET /machine/clients` |
| `studioflow_contacts` | search, limit, offset | `GET /machine/contacts` |
| `studioflow_summary` | — | `GET /machine/summary` |

## Запуск

```bash
STUDIOFLOW_URL=https://crm.karpiev.ru \
STUDIOFLOW_TOKEN=sf_tok_... \
python3 mcp-server/studioflow_mcp.py
```

Токен создаётся в CRM: «Интеграции» → «Новый токен» → «Только чтение CRM». Выдача токена фиксируется в `integration_token_audit`, чтение — записями `USED`, лимит чтения — 600 запросов/час на токен (настраивается).

## Пример конфигурации клиента (Hermes / Claude Desktop)

```json
{
  "mcpServers": {
    "studioflow": {
      "command": "python3",
      "args": ["/opt/itg/studioflow/mcp-server/studioflow_mcp.py"],
      "env": {"STUDIOFLOW_URL": "https://crm.karpiev.ru", "STUDIOFLOW_TOKEN": "sf_tok_..."}
    }
  }
}
```

Значение токена подставляется из менеджера секретов на хосте, не из Git.

## Тесты

`backend/tests/test_mcp_server.py` — поднимает заглушку HTTP и настоящий дочерний процесс сервера: initialize/handshake, `tools/list` со схемами, вызов инструмента с проверкой Bearer-заголовка, неизвестный инструмент → `-32602`, ошибка API → `isError` без секрета в тексте, отсутствие окружения → exit 2.
