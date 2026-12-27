#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PDF-чек-мейкер (VPa06) — CLI-инструмент для генерации PDF-документов
(чек, счёт, акт, сертификат) из данных CSV/JSON и HTML-шаблона.

Что делает этот скрипт:
  1. Находит файлы с данными в ./data (CSV и JSON) и HTML-шаблоны в ./templates.
  2. Подставляет данные в шаблон: {{ product }}, {{ price }}, {{ qty }}
     и повторяемый блок {{#items}}...{{/items}}.
  3. Конвертирует HTML в PDF: сначала WeasyPrint, а если он недоступен
     (на Windows нужен GTK3 Runtime) — headless Chrome/Edge.
  4. Кладёт PDF в ./output и сразу открывает его в системной программе просмотра PDF.
  5. Работает на Windows и macOS, аккуратно обрабатывает кодировки
     (UTF-8 / UTF-8-sig / Windows-1251), пустые файлы, отсутствующие колонки,
     невидимые символы и длинные строки.

Запуск:
  python pdf_generator.py                       # интерактивное меню
  python pdf_generator.py --data data/products.csv --template templates/invoice.html
  python pdf_generator.py --list                # что доступно в data/ и templates/
  python pdf_generator.py --data data/products.csv --template templates/invoice.html --no-open

Используются только стандартные библиотеки Python; WeasyPrint — дополнительный
движок печати (см. requirements.txt).
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
TEMPLATES_DIR = BASE_DIR / "templates"
OUTPUT_DIR = BASE_DIR / "output"

REQUIRED_COLUMNS = ("product", "price", "qty")
ENCODINGS = ("utf-8-sig", "utf-8", "cp1251")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ITEMS_BLOCK_RE = re.compile(r"\{\{#items\}\}(.*?)\{\{/items\}\}", re.S)
PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
NBSP = "\u00a0"

BROWSER_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


class CheckmakerError(Exception):
    """Ошибка уровня пользователя: показываем сообщение, а не traceback."""


# --------------------------------------------------------------------------
# Работа с файлами и данными
# --------------------------------------------------------------------------

def find_files(directory: Path, suffixes: tuple[str, ...]) -> list[Path]:
    """Возвращает файлы каталога с нужными расширениями (отсортированные)."""
    if not directory.exists():
        return []
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in suffixes
    )


def read_text_auto(path: Path) -> str:
    """Читает файл, определяя кодировку: UTF-8-sig -> UTF-8 -> Windows-1251."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CheckmakerError(f"Не удалось прочитать «{path.name}»: {exc}") from exc

    if not raw.strip():
        raise CheckmakerError(f"Файл «{path.name}» пустой — данных нет.")

    for encoding in ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    # крайний случай: читаем как latin-1 с заменой нечитаемых байтов
    return raw.decode("latin-1", errors="replace")


def clean_text(value: object) -> str:
    """Убирает невидимые символы, нулевые байты и лишние пробелы."""
    text = "" if value is None else str(value)
    text = CONTROL_CHARS_RE.sub("", text)
    text = text.replace("\u200b", "").replace("\ufeff", "")
    return " ".join(text.split())


def parse_number(value: object) -> float:
    """Понимает и 4990, и '4 990,50', и 4990.50."""
    text = clean_text(value).replace(NBSP, " ").replace(" ", "").replace(",", ".")
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def parse_qty(value: object) -> int:
    """Количество — целое число; нечисловое значение читаем как 0."""
    text = clean_text(value).replace(NBSP, " ").replace(",", ".")
    try:
        return int(float(text))
    except ValueError:
        return 0


def fmt_money(value: float) -> str:
    """38220.0 -> '38 220,00' (неразрывный пробел + запятая)."""
    return f"{value:,.2f}".replace(",", NBSP).replace(".", ",")


def read_csv_rows(path: Path) -> list[dict]:
    """Читает CSV в список словарей с нормализованными именами колонок."""
    import csv as _csv

    text = read_text_auto(path)
    reader = _csv.DictReader(text.splitlines())
    if reader.fieldnames is None:
        raise CheckmakerError(f"В «{path.name}» нет строки заголовков.")

    names = [clean_text(n).lower() for n in reader.fieldnames]
    rows = []
    for raw in reader:
        row = {}
        for key, value in zip(names, [raw.get(f) for f in reader.fieldnames]):
            row[key] = value
        rows.append(row)
    return rows


def read_json_data(path: Path) -> dict:
    """Читает JSON-файл с деталями счёта и/или позициями."""
    text = read_text_auto(path)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CheckmakerError(f"«{path.name}» не является корректным JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise CheckmakerError(f"В «{path.name}» ожидался JSON-объект, а получено: {type(data).__name__}.")
    return data


def normalize_items(rows: list[dict], source: str) -> list[dict]:
    """Проверяет колонки и превращает строки в позиции с посчитанной суммой."""
    if not rows:
        raise CheckmakerError(f"В «{source}» нет строк с данными.")

    header = set(rows[0].keys())
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise CheckmakerError(
            f"В «{source}» не хватает колонок: {', '.join(missing)}. "
            f"Нужны product, price, qty. Есть: {', '.join(sorted(header)) or '—'}."
        )

    items = []
    for number, row in enumerate(rows, start=1):
        product = clean_text(row.get("product", ""))
        if not product:
            continue
        price = parse_number(row.get("price"))
        qty = parse_qty(row.get("qty"))
        items.append({
            "index": number,
            "product": product,
            "price": price,
            "qty": qty,
            "sum": price * qty,
        })

    if not items:
        raise CheckmakerError(f"В «{source}» нет ни одной строки с заполненным полем product.")
    return items


def build_context(details: dict, items: list[dict]) -> dict:
    """Собирает значения для плейсхолдеров верхнего уровня."""
    total = sum(i["sum"] for i in items)
    invoice_id = clean_text(details.get("invoice_id", "")) or (
        "INV-" + datetime.now().strftime("%Y-%m-%d-%H%M%S")
    )
    return {
        "company": clean_text(details.get("company", "")) or "ООО «Компания»",
        "inn": clean_text(details.get("inn", "")) or "—",
        "address": clean_text(details.get("address", "")) or "—",
        "invoice_id": invoice_id,
        "date": clean_text(details.get("date", "")) or datetime.now().strftime("%d.%m.%Y"),
        "customer_name": clean_text(details.get("customer_name", "")) or "—",
        "payment_method": clean_text(details.get("payment_method", "")) or "—",
        "footer_note": clean_text(details.get("footer_note", "")) or "Счёт сформирован автоматически.",
        "items_count": len(items),
        "total": fmt_money(total),
    }


# --------------------------------------------------------------------------
# Рендеринг HTML
# --------------------------------------------------------------------------

def fill_placeholders(text: str, values: dict) -> str:
    """Заменяет {{ ключ }} на значения; неизвестные ключи оставляет как есть.

    Значения экранируются как HTML, чтобы символы <, >, & и кавычки
    в данных выводились как текст, а не ломали разметку.
    """
    def replace(match: re.Match) -> str:
        key = match.group(1)
        return html_lib.escape(str(values[key]), quote=True) if key in values else match.group(0)
    return PLACEHOLDER_RE.sub(replace, text)


def render_html(template: str, context: dict, items: list[dict]) -> tuple[str, list[str]]:
    """Разворачивает блок {{#items}}...{{/items}} и подставляет остальные значения."""
    def expand_block(match: re.Match) -> str:
        inner = match.group(1)
        rows_html = []
        for item in items:
            values = {
                "index": item["index"],
                "product": item["product"],
                "price": fmt_money(item["price"]),
                "qty": item["qty"],
                "sum": fmt_money(item["sum"]),
            }
            rows_html.append(fill_placeholders(inner, values))
        return "\n".join(rows_html)

    html = ITEMS_BLOCK_RE.sub(expand_block, template)
    html = fill_placeholders(html, context)

    warnings: list[str] = []
    leftover = sorted({m.group(1) for m in PLACEHOLDER_RE.finditer(html)})
    if leftover:
        warnings.append("неизвестные плейсхолдеры: " + ", ".join(leftover))

    # абсолютный file:/// путь к шрифту — иначе движок печати не найдёт fonts/
    # (Path.as_uri() оставляет двоеточие в букве диска и кодирует пробелы)
    fonts_url = BASE_DIR.as_uri()
    html = html.replace("url('fonts/", f"url('{fonts_url}/fonts/")
    return html, warnings


# --------------------------------------------------------------------------
# Генерация PDF
# --------------------------------------------------------------------------

def find_browser() -> str | None:
    """Ищет Chrome или Edge для печати HTML в PDF."""
    for candidate in BROWSER_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    for name in ("chrome", "chrome.exe", "msedge", "msedge.exe", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def render_weasyprint(html: str, out_path: Path) -> None:
    """Печать через WeasyPrint (нужен пакет weasyprint, на Windows — GTK3 Runtime)."""
    try:
        from weasyprint import HTML
    except ImportError as exc:
        raise CheckmakerError(
            "WeasyPrint не установлен (pip install weasyprint). "
            "На Windows дополнительно нужен GTK3 Runtime."
        ) from exc
    HTML(string=html, base_url=str(BASE_DIR)).write_pdf(str(out_path))


def render_chromium(html: str, out_path: Path) -> None:
    """Печать через headless Chrome/Edge — запасной движок без GTK3."""
    browser = find_browser()
    if not browser:
        raise CheckmakerError(
            "Не найден ни WeasyPrint, ни Chrome/Edge. Установите weasyprint "
            "(pip install weasyprint) или откройте проект на машине с браузером."
        )

    html_path = out_path.with_suffix(".html")
    html_path.write_text(html, encoding="utf-8")

    # Chrome держит файлы в профиле, поэтому чистим папку "мягко" (ignore_errors),
    # иначе очистка падает с "Папка не пуста" уже после успешной генерации PDF.
    profile = tempfile.mkdtemp(prefix="pdfcheck-")
    try:
        for headless_flag in ("--headless=new", "--headless"):
            cmd = [
                browser, headless_flag, "--disable-gpu", "--no-sandbox",
                "--no-first-run", "--no-default-browser-check",
                f"--user-data-dir={profile}",
                "--virtual-time-budget=10000",
                "--run-all-compositor-stages-before-draw",
                "--no-pdf-header-footer",
                f"--print-to-pdf={out_path}",
                html_path.as_uri(),
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            except subprocess.TimeoutExpired as exc:
                raise CheckmakerError(f"Браузер не ответил за 180 секунд: {exc}") from exc

            if out_path.exists() and out_path.stat().st_size > 0:
                return
            message = (proc.stderr or "").strip()[:300]
            if headless_flag == "--headless":
                raise CheckmakerError(
                    "Браузер не смог сохранить PDF. "
                    + (f"Вывод: {message}" if message else "")
                )
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    raise CheckmakerError("Не удалось создать PDF.")


_ENGINE_CACHE: dict[str, str] = {}


def pick_engine(engine: str) -> str:
    """Один раз на запуск выбирает движок печати: WeasyPrint или headless Chrome/Edge."""
    if engine != "auto":
        return engine
    if "resolved" in _ENGINE_CACHE:
        return _ENGINE_CACHE["resolved"]
    try:
        import weasyprint  # noqa: F401
        _ENGINE_CACHE["resolved"] = "weasyprint"
    except Exception as exc:  # noqa: BLE001 — нет пакета или не хватает GTK3 Runtime
        print(f"  ! WeasyPrint не готов: {exc}")
        print("  → печатаю через headless Chrome/Edge")
        _ENGINE_CACHE["resolved"] = "chrome"
    return _ENGINE_CACHE["resolved"]


def render_pdf(html: str, out_path: Path, engine: str = "auto") -> str:
    """Создаёт PDF выбранным движком. Возвращает имя движка."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    if pick_engine(engine) == "weasyprint":
        try:
            render_weasyprint(html, out_path)
            if out_path.exists() and out_path.stat().st_size > 0:
                return "WeasyPrint"
            raise CheckmakerError("WeasyPrint создал пустой файл")
        except CheckmakerError as exc:
            if engine == "weasyprint":
                raise
            print(f"  ! WeasyPrint не справился: {exc} → печатаю через Chrome/Edge")
        except Exception as exc:  # noqa: BLE001 — WeasyPrint падает по-разному
            if engine == "weasyprint":
                raise CheckmakerError(f"WeasyPrint не смог собрать PDF: {exc}") from exc
            print(f"  ! WeasyPrint не справился: {exc} → печатаю через Chrome/Edge")

    render_chromium(html, out_path)
    return Path(find_browser() or "browser").name


def open_pdf(path: Path) -> bool:
    """Открывает PDF в системной программе просмотра."""
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Не удалось открыть PDF автоматически: {exc}")
        return False


# --------------------------------------------------------------------------
# Сборка документов
# --------------------------------------------------------------------------

def safe_name(value: str, fallback: str = "invoice") -> str:
    """Чистит строку для имени файла."""
    cleaned = re.sub(r"[^\w\-.А-Яа-яЁё]+", "_", value).strip("_")
    return cleaned[:60] or fallback


def resolve_details(data_file: Path, details_arg: str | None, data_files: list[Path]) -> dict:
    """Определяет, откуда взять детали счёта (номер, дата, клиент, компания)."""
    if details_arg:
        path = Path(details_arg)
        if not path.is_absolute():
            path = BASE_DIR / path
        if not path.exists():
            raise CheckmakerError(f"Файл с деталями счёта не найден: {path}")
        return read_json_data(path)

    if data_file.suffix.lower() == ".json":
        return read_json_data(data_file)

    for candidate in data_files:
        if candidate.suffix.lower() == ".json" and (
            "invoice" in candidate.name.lower() or "detail" in candidate.name.lower()
        ):
            return read_json_data(candidate)
    return {}


def build_documents(
    data_file: Path,
    template_file: Path,
    output_dir: Path,
    details_arg: str | None,
    per_item: bool,
    engine: str,
    auto_open: bool,
) -> list[Path]:
    """Готовит и печатает PDF-файлы. Возвращает список созданных файлов."""
    data_files = find_files(DATA_DIR, (".csv", ".json"))
    details = resolve_details(data_file, details_arg, data_files)

    if data_file.suffix.lower() == ".csv":
        items = normalize_items(read_csv_rows(data_file), data_file.name)
    else:
        payload = read_json_data(data_file)
        raw_items = payload.get("items") or []
        if not raw_items:
            raise CheckmakerError(
                f"В «{data_file.name}» нет списка items — добавьте массив positions/items."
            )
        items = normalize_items(raw_items, data_file.name)
        details = {**details, **{k: v for k, v in payload.items() if k != "items"}}

    context = build_context(details, items)
    template = read_text_auto(template_file)

    output_dir.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = f"invoice_{safe_name(context['invoice_id'])}_{stamp}"

    def emit(html: str, name: str) -> Path:
        path = output_dir / name
        engine_name = render_pdf(html, path, engine=engine)
        print(f"  + {path.name}  ({path.stat().st_size // 1024} КБ, {engine_name})")
        created.append(path)
        return path

    # 1) сводный счёт по всем позициям
    html, warnings = render_html(template, context, items)
    for warning in warnings:
        print(f"  ! {warning}")
    emit(html, f"{base_name}.pdf")

    # 2) по одному PDF на позицию (режим урока: отдельный PDF на каждую запись)
    if per_item:
        for item in items:
            single_context = dict(context)
            single_context["items_count"] = 1
            single_context["total"] = fmt_money(item["sum"])
            item_html, item_warnings = render_html(template, single_context, [item])
            for warning in item_warnings:
                print(f"  ! {warning}")
            emit(item_html, f"{base_name}_pos{item['index']}.pdf")

    if auto_open:
        for path in created:
            open_pdf(path)
    return created


# --------------------------------------------------------------------------
# Интерактивное меню
# --------------------------------------------------------------------------

def choose_file(files: list[Path], title: str) -> Path | None:
    """Показывает список файлов и просит выбрать номер."""
    if not files:
        print(f"  Нет файлов в папке {title}.")
        return None
    print()
    for number, path in enumerate(files, start=1):
        print(f"   {number}) {path.name}")
    while True:
        answer = input(f"  Номер файла ({title}) [0 — отмена]: ").strip()
        if answer in ("0", ""):
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(files):
            return files[int(answer) - 1]
        print("  Нет такого номера, попробуйте ещё раз.")


def usable_data_files(data_files: list[Path]) -> list[Path]:
    """Оставляет файлы, из которых можно собрать позиции.

    JSON только с деталями счёта (без items) в меню не показываем:
    он подставляется автоматически или через --details.
    """
    result = []
    for path in data_files:
        if path.suffix.lower() == ".csv":
            result.append(path)
            continue
        try:
            payload = read_json_data(path)
        except CheckmakerError:
            result.append(path)
            continue
        if payload.get("items"):
            result.append(path)
    return result


def interactive_mode(data_files: list[Path], templates: list[Path]) -> tuple[Path, Path] | None:
    """Меню выбора файла данных и шаблона."""
    print("\n  Шаг 1/2 — файл с данными")
    data_file = choose_file(data_files, "данные")
    if data_file is None:
        print("  Отменено.")
        return None
    print("\n  Шаг 2/2 — HTML-шаблон")
    template_file = choose_file(templates, "шаблон")
    if template_file is None:
        print("  Отменено.")
        return None
    return data_file, template_file


def print_listing() -> None:
    """Показывает, что доступно для работы."""
    print("\n  Данные (./data):")
    for path in find_files(DATA_DIR, (".csv", ".json")):
        print(f"    - {path.name}")
    print("  Шаблоны (./templates):")
    for path in find_files(TEMPLATES_DIR, (".html", ".htm")):
        print(f"    - {path.name}")
    print("  Готовые PDF (./output):")
    for path in sorted(OUTPUT_DIR.glob("*.pdf")):
        print(f"    - {path.name}  ({path.stat().st_size // 1024} КБ)")


# --------------------------------------------------------------------------
# Точка входа
# --------------------------------------------------------------------------

def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="PDF-чек-мейкер: CSV/JSON + HTML-шаблон -> PDF.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--data", help="файл с данными (CSV или JSON); путь от папки проекта или абсолютный")
    parser.add_argument("--template", help="HTML-шаблон; путь от папки проекта или абсолютный")
    parser.add_argument("--details", help="JSON с деталями счёта (номер, дата, клиент)")
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR), help="куда складывать PDF")
    parser.add_argument("--per-item", action="store_true",
                        help="дополнительно: PDF на каждую позицию (для CSV включено по умолчанию)")
    parser.add_argument("--no-per-item", action="store_true",
                        help="для CSV: только общий счёт, без PDF на каждую строку")
    parser.add_argument("--no-open", action="store_true", help="не открывать PDF после генерации")
    parser.add_argument("--engine", choices=("auto", "weasyprint", "chrome"), default="auto",
                        help="движок печати: auto (по умолчанию), weasyprint или chrome")
    parser.add_argument("--list", action="store_true", help="показать доступные файлы и выйти")
    args = parser.parse_args(argv)

    print("=" * 62)
    print("  PDF-чек-мейкер — генератор чеков и счетов в PDF")
    print("=" * 62)

    if args.list:
        print_listing()
        return 0

    data_files = usable_data_files(find_files(DATA_DIR, (".csv", ".json")))
    templates = find_files(TEMPLATES_DIR, (".html", ".htm"))

    data_file = Path(args.data) if args.data else None
    template_file = Path(args.template) if args.template else None

    if data_file is None or template_file is None:
        if not data_files or not templates:
            print_listing()
            print("\n  Нужны файлы в ./data и ./templates — смотрите список выше.")
            return 1
        chosen = interactive_mode(data_files, templates)
        if chosen is None:
            return 0
        data_file, template_file = chosen

    if not data_file.is_absolute():
        data_file = BASE_DIR / data_file
    if not template_file.is_absolute():
        template_file = BASE_DIR / template_file

    if not data_file.exists():
        raise_check(f"Файл с данными не найден: {data_file}")
    if not template_file.exists():
        raise_check(f"Шаблон не найден: {template_file}")

    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = BASE_DIR / output_dir

    print(f"\n  Данные:  {data_file.relative_to(BASE_DIR) if data_file.is_relative_to(BASE_DIR) else data_file}")
    print(f"  Шаблон:  {template_file.name}")
    print("\n  Генерирую PDF...")

    # CSV по заданию: отдельный PDF на каждую строку (если не указан --no-per-item).
    use_per_item = args.per_item or (
        data_file.suffix.lower() == ".csv" and not args.no_per_item
    )
    created = build_documents(
        data_file=data_file,
        template_file=template_file,
        output_dir=output_dir,
        details_arg=args.details,
        per_item=use_per_item,
        engine=args.engine,
        auto_open=not args.no_open,
    )

    if not created:
        print("\n  PDF не созданы.")
        return 1
    print(f"\n  Готово: {len(created)} файл(ов) в {output_dir}")
    if args.no_open:
        print("  Автооткрытие отключено флагом --no-open.")
    return 0


def raise_check(message: str) -> None:
    """Печатает понятную ошибку вместо traceback."""
    print(f"\n  ✗ {message}")
    raise SystemExit(1)


if __name__ == "__main__":
    try:
        sys.exit(run())
    except CheckmakerError as error:
        print(f"\n  ✗ {error}")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n  Прервано.")
        sys.exit(130)
