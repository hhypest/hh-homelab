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
