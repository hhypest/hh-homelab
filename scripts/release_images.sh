#!/bin/sh
# Таблица «Образ | Версия» для описания выпуска.
#
# Задача выпуска ничего не ставит из сети — это её единственное свойство,
# ради которого она отделена от проверок. Поэтому разбор здесь на awk,
# а не на Python с pyyaml: иначе в задаче с правом записи в репозиторий
# пришлось бы выполнять установку пакетов. По той же причине здесь
# только POSIX sh и латинские имена: этот код должен работать в любой
# оболочке, которая окажется /bin/sh.
#
# Раньше то же делалось однострочником прямо в workflow:
#
#     grep -hoP '(image:|DOCKER_MODS=)\s*\K\S+'
#
# и выпуск 1.1.0 получил в таблице строку «, | ,». Виноват был комментарий
# в media/compose.yaml со словами «он ищет поля image:, а здесь» — после
# «image:» стояла запятая, её и приняли за образ. Теперь ключ ищется
# в начале строки: у комментария там решётка, и до ключа дело не доходит.
#
# Сверяется с разбором через pyyaml в tests/test_release_images.py: тест
# требует, чтобы этот скрипт и scripts/check_image_updates.py видели
# ровно один и тот же список образов.
set -eu

if [ "$#" -eq 0 ]; then
  echo "использование: $0 <compose.yaml> [...]" >&2
  exit 2
fi

# У POSIX sh нет переносимого pipefail. Каждая команда должна завершиться
# успешно, прежде чем читатель увидит даже заголовок таблицы.
export LC_ALL=C
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' HUP INT TERM

for file do
  if [ ! -f "$file" ] || [ ! -r "$file" ]; then
    echo "::error::не удаётся прочитать $file" >&2
    exit 1
  fi
  awk '
    function fail(reason) {
      print "::error::строка " NR ": " reason > "/dev/stderr"
      exit 1
    }
    {
      line = $0
      mods = 0
      if (match(line, /^[[:space:]]*(image|BASE_IMAGE):[[:space:]]*/)) {
        ref = substr(line, RLENGTH + 1)
      } else if (match(line, /^[[:space:]]*-[[:space:]]*(DOCKER_MODS|UNIVERSAL_MODS)=/)) {
        mods = 1
        ref = substr(line, RLENGTH + 1)
      } else {
        next
      }
      sub(/[[:space:]]+#.*$/, "", ref)
      sub(/[[:space:]]+$/, "", ref)
      if (ref ~ /^".*"$/ || ref ~ /^\047.*\047$/) ref = substr(ref, 2, length(ref)-2)
      if (!length(ref)) fail("пустая ссылка на образ")
      parts = split(ref, part, /[|]/)
      if (!mods && parts > 1) fail("несколько образов в одной ссылке")
      for (i = 1; i <= parts; i++) {
        value = part[i]
        if (split(value, pin, "@") > 1 &&
            (pin[2] !~ /^sha256:[a-f0-9]+$/ || length(pin[2]) != 71 || 3 in pin))
          fail("некорректный digest")
        if (!match(pin[1], /:[^:/]*$/)) fail("у образа нет тега")
        image = substr(pin[1], 1, RSTART-1)
        tag = substr(pin[1], RSTART+1)
        if (image !~ /^([a-z0-9._-]+(:[0-9]+)?\/)*[a-z0-9._-]+$/ ||
            tag !~ /^[A-Za-z0-9_][A-Za-z0-9_.-]*$/ || length(tag) > 128)
          fail("некорректный образ или тег")
        print image, substr(value, length(image)+2)
      }
    }
  ' < "$file" > "$work/part" || {
    echo "::error::ошибка разбора $file" >&2
    exit 1
  }
  if [ ! -s "$work/part" ]; then
    echo "::error::в $file не найдено образов" >&2
    exit 1
  fi
  cat "$work/part" >> "$work/refs"
done

sort -u "$work/refs" > "$work/sorted"
awk '
  BEGIN { print "| Образ | Версия |"; print "|---|---|" }
  { printf "| `%s` | `%s` |\n", $1, $2 }
  END { if (!NR) exit 1 }
' "$work/sorted" > "$work/table"
cat "$work/table"
