# src/mail — чтение писем из IMAP

Модуль для чтения писем из IMAP-сервера. Точка входа — `fetch_mail.py` в корне проекта.

## Структура

| Файл | Назначение |
|------|-----------|
| `client.py`  | `ImapClient` — подключение, чтение писем, действия (прочитано/удалить/переместить) |
| `message.py` | `EmailMessage` — модель письма (заголовки, тело, вложения, флаги) |
| `filters.py` | `EmailFilter` — опциональные фильтры (непрочитанные, дата, regex по теме/телу) |
| `handlers.py`| `FolderHandler` — логика обработки, зависящая от папки |

## Конфигурация (config.py / .env)

| Переменная | Описание |
|-----------|----------|
| `IMAP_HOST` | адрес IMAP-сервера |
| `IMAP_PORT` | порт (993 для TLS, 143 без) |
| `IMAP_USE_TLS` | `1`/`0` — использовать TLS |
| `IMAP_LOGIN` | логин |
| `IMAP_PASSWORD` | пароль |
| `IMAP_FOLDERS` | список папок через запятую (`INBOX,Sent`) |
| `IMAP_ARCHIVE_FOLDER` | папка для перемещения (пусто — не перемещать) |

## Логика обработки по папкам

Для каждой папки из `IMAP_FOLDERS` можно задать своего обработчика:

```python
from src.mail.handlers import FolderHandler, register_handler

class MyHandler(FolderHandler):
    def handle(self, msg, client):
        # msg — EmailMessage, client — активный ImapClient
        client.mark_read(msg)          # отметить прочитанным
        # client.delete_message(msg)   # удалить
        # client.move_message(msg, "Processed")  # переместить (ошибка, если папки нет)

register_handler("INBOX", MyHandler())
```

Если обработчик для папки не задан — используется `DefaultHandler`
(логирует письмо и отмечает прочитанным).

## Фильтры

```python
from src.mail.filters import EmailFilter
from datetime import datetime

flt = EmailFilter(
    unread_only=True,                              # только непрочитанные
    since=datetime(2024, 1, 1),                    # с этой даты (включительно)
    after=datetime(2024, 6, 30),                   # строго после этой даты
    subject_regex=r".*счёт.*",                     # поиск по теме (regex)
    body_regex=r".*договор.*",                     # поиск по телу (regex)
)
```

Все условия комбинируются через AND. Пустой фильтр — проходят все письма.

## Запуск

```bash
python fetch_mail.py                          # все папки из config
python fetch_mail.py --folder INBOX           # одна папка
python fetch_mail.py --unread                 # только непрочитанные
python fetch_mail.py --since 2024-01-01       # с даты
python fetch_mail.py --subject '.*счёт.*'     # regex по теме
python fetch_mail.py --dry-run                # только показать, ничего не менять
```
