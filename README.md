# MXL-MineXLauncer

Лаунчер Minecraft: Java Edition на Python (tkinter), без сторонних зависимостей.

## Возможности
- Все версии из официального манифеста Mojang: релизы, снапшоты, **Beta**, **Alpha** + локальные (Fabric/Forge-профили)
- Фильтры по типу версии и поиск
- Скачивание клиента, библиотек и ассетов (многопоточно, с проверкой SHA-1)
- Офлайн-режим со своим ником или вход через **Ely.by** (ник и скины через authlib-injector)
- Настройка памяти, пути к Java (отдельно Java 8 для старых версий), доп. JVM-аргументы

## Запуск
Нужны Python 3.8+ и Java.

```bash
python MXL-MineXLauncer.py
```

На Linux может понадобиться `sudo apt install python3-tk`.
Список версий без GUI: `python MXL-MineXLauncer.py --list`.

## Данные
`%APPDATA%\.mxl-minexlauncher` (Windows), `~/.mxl-minexlauncher` (Linux), `~/Library/Application Support/mxl-minexlauncher` (macOS).
Токен Ely.by хранится в `mxl_settings.json` открытым текстом, пароль не сохраняется.

## Примечания
- Скины Ely.by работают на версиях с authlib (примерно с 1.7); на Beta/Alpha скина не будет.
- Проект не связан с Mojang AB и Microsoft. Для игры нужна лицензионная копия Minecraft.
