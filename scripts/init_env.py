"""Создаёт локальный файл .env из .env.example со случайным DJANGO_SECRET_KEY.

Запуск из папки проекта:  python scripts/init_env.py
Ключ не выводится на экран. Существующий .env не перезаписывается.
Внешние ключи (Anthropic, OpenAI, Google) скрипт не запрашивает и не заполняет.
"""
import os
import secrets
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / ".env.example"
TARGET = ROOT / ".env"


def main() -> int:
    if TARGET.exists():
        print("Файл .env уже существует — оставляю его без изменений.")
        return 0
    if not EXAMPLE.exists():
        print("Не найден .env.example — проверьте, что вы в папке проекта.", file=sys.stderr)
        return 1

    key = secrets.token_urlsafe(64)
    lines = []
    for line in EXAMPLE.read_text(encoding="utf-8").splitlines():
        if line.startswith("DJANGO_SECRET_KEY="):
            line = f"DJANGO_SECRET_KEY={key}"
        elif line.startswith("DJANGO_DEBUG="):
            line = "DJANGO_DEBUG=true"
        lines.append(line)

    TARGET.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if os.name == "posix":
        TARGET.chmod(stat.S_IRUSR | stat.S_IWUSR)  # доступ только владельцу (600)
    print("Создан .env со случайным DJANGO_SECRET_KEY (значение не показывается).")
    print("Внешние ключи пока пустые — это нормально для этапов 00–01.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
