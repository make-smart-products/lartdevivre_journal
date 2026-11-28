"""Render entry point. Default: check state and queue; never contact Telegram."""
import datetime as dt
import hashlib
import json
import os
import sys

from . import publish

MOSCOW = dt.timezone(dt.timedelta(hours=3))
API = "https://api.github.com/repos/" + publish.REPO


def batch_date(now):
    local = now.astimezone(MOSCOW)
    return local.date() - dt.timedelta(days=int(local.hour * 60 + local.minute < 22 * 60 + 30))


def read_completed(state, day):
    if not isinstance(state, dict) or not {"pending", "publications", "used_object_ids"} <= state.keys():
        raise publish.PublishError("Не удалось подтвердить формат рабочего состояния")
    if state["pending"] is not None:
        raise publish.PublishError("Есть неподтверждённая отправка: требуется сверка с Telegram, автоповтор запрещён")
    batches = state.get("daily_batches", {})
    if not isinstance(batches, dict) or not isinstance(batches.get(day, {}), dict):
        raise publish.PublishError("Некорректный журнал выпусков")
    count = batches.get(day, {}).get("completed", 0)
    receipts = [row for row in state["publications"] if row.get("batch_date") == day]
    if type(count) is not int or not 0 <= count <= publish.DAILY_TARGET or count != len(receipts):
        raise publish.PublishError("Счётчик выпуска не совпадает с журналом Telegram")
    return count


def check_queue_revision(token):
    # Fetch blob metadata, not contents. Compare the exact set of JSON cards.
    # If a queue commit has not reached Render yet, the old image must not post.
    tree = publish.request(API + "/git/trees/main?recursive=1", token=token)
    if tree.get("truncated") is not False or not isinstance(tree.get("tree"), list):
        raise publish.PublishError("GitHub не вернул полное дерево очереди")
    prefix = "cloud/queue/"
    remote = {row["path"]: row["sha"] for row in tree["tree"]
              if row.get("type") == "blob" and row["path"].startswith(prefix)
              and row["path"].count("/") == 2 and row["path"].endswith(".json")}
    local = {}
    for path in (publish.ROOT / "cloud" / "queue").glob("*.json"):
        body = path.read_bytes()
        local[prefix + path.name] = hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest()
    if not remote or remote != local:
        raise publish.PublishError("Очередь в образе отстаёт от main; дождитесь сборки Render")


def run(now, env):
    mode = env.get("JOURNAL_MODE", "preview")
    day = batch_date(now).isoformat()
    if mode not in {"preview", "publish"}:
        raise publish.PublishError("JOURNAL_MODE: ожидается preview или publish")
    token = env.get("JOURNAL_GITHUB_TOKEN", "").strip()
    if mode == "publish":
        local = now.astimezone(MOSCOW)
        if 7 * 60 <= local.hour * 60 + local.minute < 22 * 60 + 30:
            return {"status": "outside_window", "date_moscow": day}
        first = env.get("JOURNAL_FIRST_BATCH_DATE", "")
        try:
            if dt.date.fromisoformat(first).isoformat() != first:
                raise ValueError
        except ValueError:
            raise publish.PublishError("Задайте JOURNAL_FIRST_BATCH_DATE в формате ГГГГ-ММ-ДД") from None
        if day < first:
            return {"status": "before_cutover", "date_moscow": day}
        if not token or not env.get("TELEGRAM_BOT_TOKEN", "").strip():
            raise publish.PublishError("Не заданы секреты публикации в Render")

    # Always read main. The image never contains a fallback state.json.
    state = publish.StateStore(token or None).load()
    completed = read_completed(state, day)
    remaining = publish.DAILY_TARGET - completed
    if not remaining:
        return {"status": "batch_complete", "published_this_run": 0, "date_moscow": day}
    check_queue_revision(token or None)
    if mode == "preview":
        publish.preflight_batch(state, remaining)
        return {"status": "preview_ok", "date_moscow": day, "completed": completed, "remaining": remaining}
    return publish.execute(now=now, scheduled=True)


def main():
    try:
        print(json.dumps(run(dt.datetime.now(dt.timezone.utc), os.environ), ensure_ascii=False))
    except publish.PublishError as exc:
        print("Ошибка: " + str(exc), file=sys.stderr)
        return 1
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        print("Ошибка: не удалось обработать очередь, состояние или ответ сервиса", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
