# Критерии приёмки этапа 01 и план этапа 02

## Приёмка этапа 01

| Критерий | Статус | Доказательство |
| --- | --- | --- |
| HTTPS, health, фронтенд стенда проверены независимо | ✅ | stand-audit.md |
| Машинные токены: хеширование, scopes, срок, отзыв, аудит | ✅ | миграция `0026`, test_machine_tokens.py |
| Workspace isolation машинного API | ✅ | тест: чужой UUID → 404, списки только своего workspace |
| Rate limiting (ошибки авторизации и чтение) | ✅ | тесты 429 + Retry-After |
| Cookie/CSRF не ослаблены | ✅ | тест: cookie-сессия → 401 на /machine/*; middleware не изменён |
| MCP-сервер read-only со схемами и тестами | ✅ | test_mcp_server.py (6 тестов, реальный subprocess) |
| Негативные сценарии токенов | ✅ | неверный scope, отозван, истёк, мусор, дубль scopes |
| Проекты интеграций и импорта Twenty без переноса данных | ✅ | integrations-design.md, twenty-import-design.md |
| Миграции up/down/up | ✅ | прогнано на изолированной PostgreSQL 15 |
| Backend-тесты на изолированной PostgreSQL | ✅ | 119 passed (см. ниже) |
| Frontend-тесты и сборка | ✅ | vitest + tsc/vite build (см. ниже) |
| Рабочая Twenty, ноутбук, прод-сервисы не затронуты | ✅ | изменений снаружи репозитория нет |
| Codex-ревью выполнено | ✅ | 5 прогонов: 1-й REQUEST_CHANGES (2 blocker, 5 major), 2-й REQUEST_CHANGES (High/Medium: compose mount, атомарность бюджета, CHECK scopes, устойчивость MCP, USED у лидов, dockerignore), 3-й REQUEST_CHANGES (гонка счётчика, stdin MCP), 5-й **APPROVE**. Исправления в коммитах 3081c3e…15bf1b3 |
| Токены создаются на стенде оператором | ⏸ осознанно вне этапа | стенд не трогаем без бэкапа и подтверждения |

## Итоги прогонов

- Backend: `128 passed` (Python 3.12, PostgreSQL 15, изолированная одноразовая БД; прогон повторён Codex-агентом на своей одноразовой БД) — тестовая PostgreSQL 15 (isolated, порт 54329, одноразовая БД), Python 3.12, тот же код, что в `docker-compose.test.yml`.
- Frontend: `npm run test` и `npm run build` — пройдены (см. отчёт задачи).
- Обновление тестового стенда crm.karpiev.ru **не выполнялось** — по правилам задачи требует бэкапа и подтверждения оператора.

## План этапа 02 (черновик, не реализован)

1. **Скрипт импорта Twenty** (`backend/scripts/import_twenty.py`): extract → transform → dry-run → apply → verify по twenty-import-design.md. Готовность: dry-run на выгрузке демо-данных Twenty, отчёт расхождений.
2. **Webhook n8n end-to-end**: включить `WEBHOOK_DESTINATIONS` на тестовом стенде, n8n-тестовый workflow `deal.created → уведомление`. Готовность: событие доставлено, повтор и HMAC проверены.
3. **Ротация и наблюдаемость токенов**: команда «перевыпустить токен» (новый секрет, старый работает N дней), страница журнала `integration_token_audit` в UI OWNER/ADMIN.
4. **Папка Nextcloud по сделке**: n8n создаёт по `deal.created`, CRM хранит ссылку. Готовность: E2E на демо-студии.
5. **Пwrite-скоупы по потребности**: не добавлять, пока нет подтверждённого сценария записи извне.
6. **Бэкап/откат стенда**: снапшот volume PostgreSQL перед обновлением; откат = снапшот + предыдущий образ.

Границы: без редизайна UI, без переноса рабочей базы Twenty, без записи во внешние системы из production.
