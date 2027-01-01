"""Проверка недавней записи рабочего процесса без запуска миграций."""

import sys
import time

from .config import STATE
from .database import healthy

if __name__ == "__main__":
    sys.exit(0 if healthy(STATE, int(time.time())) else 1)
