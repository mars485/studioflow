# Этап 01 — StudioFlow Business OS как самостоятельная CRM

Статус: в работе. Стенд: https://crm.karpiev.ru (VPS SWEB 195.208.61.169, `/opt/itg/studioflow`, compose `studioflow-crm`). Базовый commit `4d42877`. Зависимости от Twenty на уровне продукта нет — Twenty остаётся только источником исторических данных для будущего импорта.

## Состав этапа

| Часть | Документ | Статус |
| --- | --- | --- |
| Независимая проверка стенда | [stand-audit.md](stand-audit.md) | готово |
| Машинные API-токены | [machine-api-tokens.md](machine-api-tokens.md) | реализовано, тесты пройдены |
| MCP-сервер (read-only) | [mcp-server.md](mcp-server.md) | реализовано, тесты пройдены |
| Интеграции: n8n, OpenProject, Nextcloud, аналитика | [integrations-design.md](integrations-design.md) | проект готов, не подключено |
| Импорт из Twenty | [twenty-import-design.md](twenty-import-design.md) | проект готов, переноса данных нет |
| Архитектура, ADR, угрозы | [adr.md](adr.md), [threat-model.md](threat-model.md) | готово |
| Критерии приёмки и план этапа 02 | [acceptance-and-stage-02.md](acceptance-and-stage-02.md) | готово |

## Что реализовано в коде (этап 01)

- **Миграция `0026`**: колонка `scopes` у `integration_tokens` и журнал `integration_token_audit` (CREATED / REVOKED / AUTH_FAILED / USED) без FK на токен — история переживает удаление.
- **Машинные API-токены**: префикс `sf_tok_` (легаси `sf_lead_` принимается), scope `crm:read` наряду с `leads:create`, срок действия, отзыв, лимиты, аудит. Cookie-авторизация и CSRF-защита (`X-StudioFlow-Request`, origin) не изменены.
- **Read-only машинный API** `/api/v1/machine/...`: pipelines, deals (+поиск, +карточка), clients, contacts, summary — только по Bearer-токену со scope `crm:read`, с изоляцией по workspace, почасовым лимитом чтения и записью `USED` в журнал.
- **MCP-сервер** `mcp-server/studioflow_mcp.py` без внешних зависимостей: initialize / tools/list / tools/call, 5 read-only инструментов, секрет не попадает в ответы и логи.

## Проверки

- Backend: 119 тестов на изолированной PostgreSQL (миграции up/down, негативные сценарии токенов, MCP-протокол).
- Frontend: vitest + сборка — см. README-раздел ниже.
- См. итоги в [acceptance-and-stage-02.md](acceptance-and-stage-02.md).
