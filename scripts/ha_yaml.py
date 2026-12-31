"""Общий загрузчик YAML для автономных проверок Home Assistant."""

import yaml

# Теги Home Assistant, которых нет в обычном YAML
HA_TAGS = [
    "!secret", "!include", "!include_dir_named", "!include_dir_list",
    "!include_dir_merge_list", "!include_dir_merge_named", "!env_var", "!input",
]


class HALoader(yaml.SafeLoader):
    """Проверяем явные ключи до разворачивания слияний << из YAML-якорей."""

    def __init__(self, stream):
        super().__init__(stream)
        self.checked = set()

    def flatten_mapping(self, node):
        # Один якорь может участвовать в нескольких слияниях. После первого
        # прохода PyYAML уже добавил в node унаследованные пары.
        if node in self.checked:
            return
        self.checked.add(node)
        seen = {}
        for key_node, _ in node.value:
            # Служебные теги обрабатывает сам SafeLoader при слиянии.
            if key_node.tag in {"tag:yaml.org,2002:merge", "tag:yaml.org,2002:value"}:
                key = (key_node.tag,)
            else:
                key = self.construct_object(key_node)
            try:
                hash(key)
            except TypeError:
                # На составной ключ SafeLoader сам вернёт ошибку конструктора.
                continue
            mark = key_node.start_mark
            if key in seen:
                first = seen[key]
                raise yaml.YAMLError(
                    f"повтор ключа «{key_node.value}» в {mark.line + 1}:{mark.column + 1}, "
                    f"первое объявление в {first.line + 1}:{first.column + 1}"
                )
            seen[key] = mark
        super().flatten_mapping(node)


for _tag in HA_TAGS:
    HALoader.add_constructor(_tag, lambda loader, node: None)


CINEMA = {
    "scripts": {"power_xiaomi.yaml", "launch.yaml", "jellyfin.yaml"},
    "templates": {"activity.yaml", "status.yaml", "poster.yaml"},
}


def load_package(path, loader=HALoader):
    """Раскрываем только два каталога кинотеатра. Секреты и локальные профили не читаем."""
    source = path.read_text(encoding="utf-8")
    if path.name != "media_tv.yaml":
        return yaml.load(source, Loader=loader)

    class CinemaLoader(loader):
        """Правила включения действуют только для верхнего уровня пакета ТВ."""

    def merge(parser, node):
        named = node.tag == "!include_dir_merge_named"
        folder = "scripts" if named else "templates"
        root = path.parent.parent / "cinema" / folder
        if parser.construct_scalar(node) != f"../cinema/{folder}":
            raise yaml.YAMLError(f"неожиданный путь к cinema/{folder}")
        files = sorted(root.rglob("*.yaml"))
        if {item.relative_to(root).as_posix() for item in files} != CINEMA[folder]:
            raise yaml.YAMLError(f"проверьте состав cinema/{folder}")
        result = {} if named else []
        for item in files:
            if item.resolve().parent != root.resolve() or item.is_symlink():
                raise yaml.YAMLError(f"недопустимая ссылка в cinema/{folder}")
            data = yaml.load(item.read_text(encoding="utf-8"), Loader=loader)
            if not data or not isinstance(data, type(result)):
                raise yaml.YAMLError(f"неверная структура {item.name}")
            if named:
                if result.keys() & data.keys():
                    raise yaml.YAMLError(f"повтор сценария в {item.name}")
                result.update(data)
            else:
                result.extend(data)
        return result

    for tag in ("!include_dir_merge_named", "!include_dir_merge_list"):
        CinemaLoader.add_constructor(tag, merge)
    return yaml.load(source, Loader=CinemaLoader)
