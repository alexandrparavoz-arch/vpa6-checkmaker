# PDF-чек-мейкер (VPa06)

CLI-инструмент на Python, который превращает данные из CSV/JSON и HTML-шаблон
в готовый PDF-документ: чек, счёт, акт, справку, сертификат.

> Задание: домашняя работа к уроку «VPa06. Кейс: PDF-чек-мейкер»
> (Профессия вайб-кодер 2.0, Модуль 1. Введение в профессию).

## Что делает

1. Берёт файлы с данными из `./data` (CSV или JSON) и HTML-шаблоны из `./templates`.
2. Подставляет данные в шаблон: `{{ product }}`, `{{ price }}`, `{{ qty }}`
   и повторяемый блок позиций `{{#items}}...{{/items}}`. Значения экранируются как HTML.
3. Печатает HTML в PDF (WeasyPrint, а при его отсутствии — headless Chrome/Edge).
4. Складывает PDF в `./output` и **сразу открывает** файл в системной программе просмотра.
5. Считает сумму по каждой позиции и итог по счёту.
6. Для CSV по умолчанию делает отдельный PDF на каждую строку (флаг `--no-per-item` оставляет только общий счёт).

## Структура проекта

```
vpa6-checkmaker/
├── pdf_generator.py        # основной скрипт (CLI + интерактивное меню)
├── requirements.txt        # зависимости (weasyprint — опционально)
├── README.md
├── OFFERS.md               # офферы для биржи (часть 2 домашнего задания)
├── PROMPT.md               # промпт, по которому сгенерирован этот код
├── data/
│   ├── products.csv             # тестовые позиции: product, price, qty
│   ├── invoice_details.json      # детали счёта: номер, дата, клиент, компания
│   └── orders.json               # расширенный вариант: детали + массив items
├── templates/
│   └── invoice.html         # HTML-шаблон с плейсхолдерами
├── fonts/
│   └── Roboto.ttf           # шрифт с кириллицей, вшивается в PDF
└── output/                 # готовые PDF (создаётся автоматически)
```

## Быстрый старт

### Windows

```powershell
python -m venv venv
.\venv\Scripts\activate.ps1
pip install -r requirements.txt
python pdf_generator.py
```

### macOS / Linux

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python3 pdf_generator.py
```

### WeasyPrint на Windows (необязательно)

Сам скрипт работает и без WeasyPrint — он автоматически печатает через headless
Chrome/Edge. Если хотите именно WeasyPrint:

1. Установите пакет: `pip install weasyprint`.
2. Скачайте **GTK3 Runtime**:
   https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer/releases
   (файл `gtk3-runtime-3.24.31-2022-01-04-to-win64.exe`) → запустите → `Next`.

Без GTK3 скрипт напечатает сообщение и продолжит работу через браузер.

## Запуск

```bash
# интерактивное меню: выбрать файл данных и шаблон
python pdf_generator.py

# без меню, явными аргументами (для CSV: общий счёт + PDF на каждую строку)
python pdf_generator.py --data data/products.csv --template templates/invoice.html

# только общий счёт по CSV, без PDF на каждую строку
python pdf_generator.py --data data/products.csv --template templates/invoice.html --no-per-item

# JSON по умолчанию даёт общий счёт; --per-item добавляет PDF на каждую позицию
python pdf_generator.py --data data/orders.json --template templates/invoice.html --per-item

# JSON с деталями счёта и позициями
python pdf_generator.py --data data/orders.json --template templates/invoice.html

# показать, что лежит в data/ и templates/
python pdf_generator.py --list

# не открывать PDF после генерации
python pdf_generator.py --data data/products.csv --template templates/invoice.html --no-open

# принудительный движок печати
python pdf_generator.py --engine weasyprint ...
python pdf_generator.py --engine chrome ...
```

| Флаг | Назначение |
|---|---|
| `--data` | файл с данными (CSV или JSON); путь от папки проекта или абсолютный |
| `--template` | HTML-шаблон; путь от папки проекта или абсолютный |
| `--details` | отдельный JSON с деталями счёта |
| `--output-dir` | куда складывать PDF (по умолчанию `./output`) |
| `--per-item` | дополнительно создать PDF на каждую позицию (для CSV включено по умолчанию) |
| `--no-per-item` | для CSV: только общий счёт, без PDF на каждую строку |
| `--no-open` | не открывать PDF после генерации |
| `--engine` | `auto` (по умолчанию), `weasyprint`, `chrome` |
| `--list` | показать доступные файлы и выйти |

## Шаблон и плейсхолдеры

```html
{{ company }} {{ inn }} {{ address }}
{{ invoice_id }} {{ date }} {{ customer_name }} {{ payment_method }}
{{ items_count }} {{ total }} {{ footer_note }}

{{#items}}
  {{index}} {{product}} {{price}} {{qty}} {{sum}}
{{/items}}
```

- Блок `{{#items}}...{{/items}}` разворачивается в строку таблицы для каждой позиции.
- Внутри блока доступны `{{index}}`, `{{product}}`, `{{price}}`, `{{qty}}`, `{{sum}}`.
- Вне блока доступны `{{invoice_id}}`, `{{date}}`, `{{customer_name}}`, `{{company}}`,
  `{{inn}}`, `{{address}}`, `{{payment_method}}`, `{{items_count}}`, `{{total}}`,
  `{{footer_note}}`.
- Неизвестные плейсхолдеры не молча теряются — скрипт перечисляет их в консоли.
- Шрифт подключается как `url('fonts/Roboto.ttf')`; скрипт сам превращает путь
  в абсолютный `file:///`-адрес, чтобы PDF печатался одинаково из любой папки.

Свой шаблон добавляется копированием `templates/invoice.html` и правкой
CSS: `@page { size: A4; margin: 16mm 14mm; }`, `table-layout: fixed`,
`overflow-wrap: anywhere` — так длинные названия переносятся, а таблица
не разъезжается.

## Форматы данных

**CSV** — позиции, одна строка = одна позиция:

```csv
product,price,qty
Клавиатура механическая,4990,1
Мышь беспроводная,2490,2
```

**JSON** — детали счёта + массив `items`:

```json
{
  "invoice_id": "INV-2026-0143",
  "date": "26.12.2026",
  "customer_name": "АО «ТехноСфера»",
  "items": [
    { "product": "Ноутбук 16 дюймов", "price": "129 900,00", "qty": 2 }
  ]
}
```

Цена принимается и как `4990`, и как `"4 990,00"`.

## Меню

В меню «файл с данными» показываются только CSV и JSON с массивом `items`.
`invoice_details.json` там не показывается: он подставляется автоматически для CSV
или задаётся отдельно через `--details`.

## Обработка ошибок

| Ситуация | Поведение |
|---|---|
| Кодировка CSV | UTF-8-sig → UTF-8 → Windows-1251, дальше latin-1 с заменой |
| Пустой файл | понятное сообщение «Файл пустой — данных нет», без traceback |
| Нет колонок | сообщение со списком нужных и имеющихся колонок |
| Невидимые символы, нулевые байты | вычищаются перед подстановкой |
| Длинные строки | переносятся по словам в таблице (`overflow-wrap`) |
| Нет WeasyPrint | автоматический переход на headless Chrome/Edge |
| Нет браузера и WeasyPrint | понятное сообщение с инструкцией по установке |

## Функции (по уроку)

| Функция | Назначение |
|---|---|
| `load_data()` → `read_csv_rows()` / `read_json_data()` | чтение и разбор данных |
| `normalize_items()` | проверка колонок, подсчёт сумм |
| `render_html()` | подстановка значений и разворот блока `{{#items}}` |
| `render_weasyprint()` | печать через WeasyPrint |
| `render_chromium()` | печать через headless Chrome/Edge |
| `open_pdf()` | открытие PDF в программе просмотра |
| `run()` | CLI: разбор аргументов, меню, запуск |

## Проверка перед сдачей

- [x] `python pdf_generator.py` — меню работает, PDF создаётся.
- [x] На каждую строку CSV — свой PDF в `./output`.
- [x] В PDF есть шапка (номер, дата, клиент), таблица позиций и итог.
- [x] Кириллица корректна, длинные строки переносятся, таблица с границами.
- [x] PDF открывается сам после генерации (флаг `--no-open` отключает).
- [x] Ошибки выводятся человеческим языком, а не traceback.

## Лицензия и автор

Учебный проект. Шрифт Roboto — лицензия SIL Open Font License 1.1 (файл в `fonts/`).
