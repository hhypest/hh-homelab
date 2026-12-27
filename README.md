# hh-homelab

[![Проверки](https://github.com/hhypest/hh-homelab/actions/workflows/validate.yml/badge.svg)](https://github.com/hhypest/hh-homelab/actions/workflows/validate.yml)
[![Выпуск](https://img.shields.io/github/v/release/hhypest/hh-homelab?label=выпуск&color=0d6b75)](https://github.com/hhypest/hh-homelab/releases/latest)
[![Код — MIT](https://img.shields.io/badge/код-MIT-0d6b75)](LICENSE)
[![Текст — CC BY 4.0](https://img.shields.io/badge/текст-CC%20BY%204.0-0d6b75)](LICENSES/CC-BY-4.0.txt)

Домашний медиасервер с Jellyfin, заявками через Seerr, автоматизацией Home Assistant и уведомлениями Slack. В базовой конфигурации два проекта Docker Compose работают на одном сервере. Медиатеку можно оставить на NAS и вынести приложения на отдельный мини-ПК.

**[Открыть документацию](https://hhypest.github.io/hh-homelab/)** · [Страницы этой ветки](docs/index.html) · [Выпуски](https://github.com/hhypest/hh-homelab/releases)

## Выбор схемы

Для первой установки откройте [выбор маршрута](docs/index.html#designs) и [подготовку узла](docs/prepare.html). Для каждой из шести платформ указаны доступные материалы и границы проверки. При добавлении готовой коллекции начните со [сверки файлов](docs/prepare.html#existing).

| Оборудование | Где работают сервисы | Статус |
|---|---|---|
| [Synology с Container Manager](docs/synology.html) | Docker Compose на NAS, данные в одном томе | Базовая конфигурация проекта |
| [QNAP с Container Station](docs/qnap.html) | QTS и QuTS hero | Инструкция без испытания на физическом QNAP |
| [TerraMaster с TOS](docs/tos.html) | Docker Engine, Projects или Compose по SSH | Инструкция без испытания на физическом TNAS |
| [XPEnology с работающей DSM](docs/xpenology.html) | Физический компьютер или ВМ с Container Manager и Compose v2 | Установка на оборудовании и в ВМ пока не проверена |
| [TrueNAS Community Edition](docs/truenas.html) | Custom App через YAML или Linux-ВМ с NFS | Инструкция для 25.10 без испытаний на TrueNAS |
| [Другой NAS](docs/portability.html) | Другая Synology или Linux-сервер | Описана адаптация путей, прав и мониторинга |
| [Мини-ПК с Linux и Podman](docs/podman.html) | Приложения и базы на SSD, библиотека на NAS через NFS или SMB | Генератор Quadlet, предстоит проверка на стенде |

Если нужны жёсткие ссылки, храните загрузки и готовую библиотеку в пределах одной файловой системы и одного монтирования. При загрузке на локальный SSD и импорте на NAS закладывайте время и место для копирования.

```mermaid
flowchart TB
    Request[Seerr]
    Managers[Radarr и Sonarr]
    Search[Prowlarr]
    Client[qBittorrent]
    Media[Библиотека на NAS]
    Player[Jellyfin]
    HA[Home Assistant]
    Notify[Slack]

    Request --> Managers
    Search --> Managers
    Managers --> Client
    Client -->|импорт через Arr| Media
    Media --> Player
    HA -. мониторинг .-> Player
    HA --> Notify
```

В [обзоре архитектуры](docs/overview.html) приведены порты, имена сервисов и границы доступа. Схема показывает логический путь файла. За импорт из каталога загрузок отвечают Radarr и Sonarr.

## Установка на Synology DSM 7

Сначала пройдите [подготовку NAS](docs/synology.html). Затем выберите [медиастек](docs/synology-media.html) или [Home Assistant](docs/synology-homeassistant.html). Для совместной установки сначала проверьте медиасервисы и очередь уведомлений. Для отдельного дома есть [первый запуск HA без пакетов мониторинга](docs/synology-homeassistant.html#standalone).

## Установка на QNAP

Начните с [хранилища, архитектуры и Container Station](docs/qnap.html). Для [медиастека](docs/qnap-media.html) выберите новую или существующую библиотеку. [Home Assistant на QNAP](docs/qnap-homeassistant.html) можно запустить отдельно и подключить штатные датчики NAS. Для полной панели проекта требуется адаптация привязок DSM.

## Установка на TerraMaster TOS

Проверьте [версию TOS, том и приложения](docs/tos.html). Для [медиастека](docs/tos-media.html) выберите структуру библиотеки и проверьте права на импорт. В [руководстве Home Assistant](docs/tos-homeassistant.html) описаны первый запуск без пакетов DSM и отдельный датчик контейнеров.

## Установка на XPEnology

На уже работающей DSM [сверьте ресурсы, тома и права](docs/xpenology.html). Начните с [медиастека без ускорения](docs/xpenology-media.html) или [автономного Home Assistant](docs/xpenology-homeassistant.html). Для виртуальной машины отдельно проверьте доступ гостя к дискам, сети и GPU.

## Установка на TrueNAS

[Выберите Apps или виртуальную машину](docs/truenas.html), подготовьте наборы данных ZFS и права. Для [медиастека](docs/truenas-media.html) держите загрузки и коллекцию в одной файловой системе. Для [Home Assistant](docs/truenas-homeassistant.html) начните с отдельного контейнера и проверьте доступность датчиков NAS.

## Установка на мини-ПК с Podman

[Подготовьте Linux и сетевое хранилище](docs/podman.html). Для [медиастека](docs/podman-media.html) начните с просмотра через Jellyfin. [Home Assistant](docs/podman-homeassistant.html) запускается отдельно от имени обычного пользователя. Примеры создают модули вне Git, без доступа к управляющему сокету.

## Запуск и эксплуатация

Для первой установки [сверьте редакцию и способ получения файлов](docs/prepare.html#source). В [выпуске 1.6.0](https://github.com/hhypest/hh-homelab/releases/tag/v1.6.0) ещё нет HH Cinema и генератора Quadlet. Для Home Assistant с Podman потребуется клон Git.

**Если сервер уже работает**, сначала проверьте [где находятся базы, секреты и очередь](docs/prepare.html#recovery). В исходной схеме Compose они могут лежать прямо в каталоге проекта. Не очищайте игнорируемые файлы в рабочей копии. Используйте отдельную папку для проверки новой версии.


| Задача | Документация | Исходники |
|---|---|---|
| Подготовить пути, подключить фильмы и сериалы | [Медиатека](docs/media-stack.html) | [Compose](media/compose.yaml) · [Переменные](media/.env.example) |
| Настроить приложения после установки | [Jellyfin](docs/jellyfin.html) → [Загрузка и импорт](docs/downloads.html) → [Seerr](docs/seerr.html) | [Проверка заявки](docs/seerr.html#trial) · [Причины сбоев](docs/seerr.html#trouble) |
| Проверить первый вход и дополнительные сервисы | [Владелец и датчики HA](docs/homeassistant.html#owner) | [Уведомления и HH Cinema](docs/slack.html#start) |
| Разместить медиатеку на сетевом томе | [Монтаж, права и отказ NAS](docs/podman.html#mount) | [Образец путей](media/.env.example) |
| Настроить мониторинг, панель и внешний контроль | [Home Assistant](docs/homeassistant.html) | [Compose](homeassistant/compose.yaml) · [Профили](homeassistant/config/profiles/) |
| Связать LG, Android TV и Jellyfin | [Телевизор](docs/homeassistant.html#tv) | [Пакет ТВ](homeassistant/config/packages/media_tv.yaml) · [ADB и запуск приложений](homeassistant/adb/README.md) |
| Управлять кинотеатром через Алису | [Голосовые сценарии](docs/homeassistant.html#alice-tv) | [Запуск](homeassistant/config/packages/alice_tv.yaml) · [Остановка и перемотка](homeassistant/config/packages/alice_playback.yaml) |
| Подключить каналы уведомлений | [Slack](docs/slack.html) | [Обработчик](slack/notifier/) |
| Найти фильм или сериал в Slack | [Поиск в Seerr](docs/slack.html#cinema-search) | [Клиент каталога](slack/cinema/seerr.py) |
| Подготовить запрос в HH Cinema | [Личный диалог и Home](docs/slack.html#cinema-dialog) | [Меню](slack/cinema/menu.py) |
| Проверить HH Cinema без подключения к Slack | [Автономная диагностика](docs/slack.html#cinema) | [Приложение](slack/cinema/) |
| Разобрать сбой, проверить журналы | [Диагностика](docs/logs.html) | [Проверки](scripts/) |
| Обновить работающий сервер | [Сравнение настроек](docs/homeassistant.html#upgrade) | [История версий](docs/changelog.html) |

Проекты Compose запускаются отдельно. До запуска HA сопоставьте [профили и цели мониторинга](docs/prepare.html#profiles) с выбранными сервисами. Базовые пакеты ожидают медиастек и обработчик Slack. Для полного запуска в каталоге каждого подготовленного проекта выполните `docker compose config -q`, затем `docker compose up -d`. Для очереди уведомлений сначала настройте [профиль Slack](docs/slack.html#queue). Команды Docker относятся к исходной схеме. Для Podman используйте отдельный [генератор Quadlet](scripts/render_quadlet.py).

## Что репозиторий восстанавливает

Git хранит конфигурацию, исходники обработчика, шаблоны, панели и проверки. Восстановление рабочего состояния требует отдельных данных.

| Данные | Расположение |
|---|---|
| Переменные и секреты | `media/.env`, `homeassistant/.env`, `homeassistant/config/secrets.yaml`, `healthchecks.token` |
| Интеграции, пользователи и история HA | `config/.storage/`, `home-assistant_v2.db`, `config/profiles/local.yaml` |
| Базы медиасервисов, очередь и ключи Slack | `media/config/` |
| Медиатека и раздачи | Фактический `MEDIA_ROOT`, например `/volume1/data`. Локальный `media/data/` тоже исключён из Git |
| Сопряжение с Android TV через ADB | Том `hh-adb_keys` |

Не складывайте секреты в публичные файлы или отчёты. Адреса в примерах замените своими. Управляющие сокеты и служебные порты оставьте локальными. Сверяйте права на запись из контейнера перед подключением существующих файлов.

## Разработка

[Планы](docs/roadmap.html) · [Участие в проекте](CONTRIBUTING.md) · [Проверки CI](.github/workflows/validate.yml)

В проверку входят линтер и 1438 тестов на Python, валидация конфигурации, сущностей, ссылок и обезличивания. Для локального запуска см. [команды проекта](AGENTS.md). В CI отдельно проверяются [голосовые профили кинотеатра](docs/homeassistant.html#alice-tv) с закреплённой версией Yandex Smart Home.

## Лицензия

Код и фрагменты конфигурации распространяются по [MIT](LICENSE), документация — по [CC BY 4.0](LICENSES/CC-BY-4.0.txt). Подробности и сведения о стороннем ПО приведены в [NOTICE.md](NOTICE.md).
