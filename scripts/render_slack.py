"""Собрать карточки на локальных примерах без сетевого доступа."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "slack"))
from notifier.cards import SERVICES, card, event, route  # noqa: E402

SAMPLES=ROOT/"slack"/"samples"

def main():
    errors=total=0
    for service in SERVICES:
        paths=sorted(SAMPLES.glob(service+"-*.json"))
        if not paths:
            print("Нет примеров",service)
            errors+=1
        for path in paths:
            try:
                payload=json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload,dict) or not payload:
                    raise ValueError
                result=card(service,payload)
                channel=route(service,event(service,payload),"verbose")
                for block in result["blocks"]:
                    text=block["text"]["text"]
                    if not text.strip() or "{{" in text or "}}" in text or len(text)>3000:
                        raise ValueError
                if "--check" not in sys.argv:
                    print(path.name,channel,json.dumps(result,ensure_ascii=False))
                total+=1
            except (ValueError,KeyError,TypeError):
                errors+=1
                print(path.name,"не разбирается")
    print(f"Отрендерено: {total}. Проблем: {errors}")
    return int(bool(errors or not total))

if __name__=="__main__":
    sys.exit(main())
