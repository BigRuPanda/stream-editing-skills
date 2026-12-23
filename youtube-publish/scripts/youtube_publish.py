"""Local publication journal. Studio actions are performed by the calling agent."""

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from journal_io import file_stamp, journal_lock, read_json, require, show, write_json

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "stream-core"))
from stream_core.metadata import (
    title, description as text, full_description as description, load_profile, validate_tags,
)


ACTIONS = ("schedule", "now", "hold")
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
VERSION = 1
KIND = "youtube-publications"


def slot(value):
    if value is None:
        return None
    require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?:Z|[+-]\d\d:\d\d)", value),
            "Укажи дату, время и UTC-смещение, например 2030-01-02T18:30+03:00")
    return datetime.fromisoformat(value).isoformat(timespec="minutes")


def future(value):
    return value is not None and datetime.fromisoformat(value) > datetime.now(timezone.utc)


def channel(value):
    require(value is None or CHANNEL_ID.fullmatch(value), "Укажи точный ID канала YouTube (UC...)")
    return value


def approval(item, selected_title, copy=None, at=None, made_for_kids=None, *, agree_slot=True):
    proposed_slot = item["at"] if at is None else slot(at)
    return {
        "kind": "approved",
        "title": selected_title,
        "description": description(item, selected_title) if copy is None else text(copy),
        "at": proposed_slot,
        "slot_agreed": agree_slot and proposed_slot is not None,
        "made_for_kids": item["made_for_kids"] if made_for_kids is None else made_for_kids,
    }


def load_item(raw, base):
    identifier = raw["id"]
    number = raw["number"]
    require(isinstance(identifier, str) and identifier.strip(), "Укажи стабильный ID ролика")
    require(type(number) is int and number > 0, "Номер ролика должен быть положительным целым")
    require(isinstance(raw["titles"], list), "Передай список вариантов названия")
    titles = [title(value) for value in raw["titles"]]
    for field in ("approved", "prepend_title", "made_for_kids", "comments_enabled", "fixed_slot"):
        require(field not in raw or type(raw[field]) is bool, f"{field} должно быть true или false")
    final = raw.get("approved", False)
    require(len(titles) == (1 if final else 3),
            "Передай три варианта или одно окончательное название с approved:true")
    files = {key: str((base / value).resolve()) for key, value in raw["files"].items()}
    require("video" in files, "Укажи файл видео")
    stamps = {key: file_stamp(Path(path)) for key, path in files.items() if key in ("video", "thumbnail")}
    tags = validate_tags(raw.get("tags", []))
    item = {
        "id": identifier, "number": number, "files": files, "stamps": stamps, "titles": titles,
        "description": text(raw["description"]), "prepend_title": not final and raw.get("prepend_title", False),
        "tags": tags, "at": slot(raw.get("at")), "fixed_slot": raw.get("fixed_slot", False),
        "made_for_kids": raw.get("made_for_kids", False),
        "comments_enabled": raw.get("comments_enabled", True),
        "selected": False, "decision": None, "studio": {},
    }
    if final:
        item["decision"] = approval(item, titles[0], agree_slot=item["fixed_slot"])
    else:
        for option in titles:
            description(item, option)
    return item


def read_journal(path):
    data = read_json(path)
    require(data.get("kind") == KIND and data.get("version") == VERSION,
            "Используй журнал youtube-publish соответствующей версии")
    return data


def choose(data, numbers, slots):
    known = {item["number"] for item in data["items"]}
    wanted = known if numbers == "all" else {int(number.strip()) for number in numbers.split(",")}
    require(wanted and wanted <= known, "Выбери номера из таблицы")
    require(set(slots) <= {item["id"] for item in data["items"] if item["number"] in wanted},
            "Слоты можно задать только выбранным роликам")
    for item in data["items"]:
        selected = item["number"] in wanted
        require(not item["studio"].get("started") or selected, "Сохрани в серии уже начатые загрузки")
        item["selected"] = selected
        if item["id"] in slots and not item["fixed_slot"]:
            value = slot(slots[item["id"]])
            if item["decision"] and item["decision"]["kind"] == "approved":
                decision = item["decision"]
                agreed = decision.get("slot_agreed", decision["at"] is not None)
                require(decision["at"] == value or not agreed and not item["studio"].get("started"),
                        "Используй reschedule для замены утверждённого слота")
                decision["at"] = value
            item["at"] = value
    data["selection_done"] = True


def initialize(args):
    raw = read_json(args.input)
    profile = load_profile(getattr(args, "profile", None))
    items = [load_item(item, args.input.resolve().parent) for item in raw["items"]]
    require(items, "В серии нет роликов")
    for values in ([item["id"] for item in items], [item["number"] for item in items],
                   [Path(item["files"]["video"]) for item in items]):
        require(len(set(values)) == len(items), "ID, номера и файлы видео в серии должны быть уникальными")
    action = raw.get("action", "schedule")
    require(action in ACTIONS, "Используй schedule, now или hold")
    data = {"kind": KIND, "version": VERSION, "channel_id": channel(raw.get("channel_id", profile.get("channel_id"))),
            "action": action, "selection_done": False, "items": items}
    if raw.get("selected") is not None:
        choose(data, raw["selected"], {})
    if args.journal.exists():
        old = read_journal(args.journal)
        identity = lambda value: [(item["id"], item["number"], Path(item["files"]["video"]))
                                  for item in value["items"]]
        require(identity(old) == identity(data), "Для другой серии укажи новый журнал")
        return summary(old)
    write_json(args.journal, data)
    return summary(data)


def waiting(data):
    if not data["selection_done"]:
        return "selection"
    return next((item["id"] for item in data["items"]
                 if item["selected"] and item["decision"] is None), None)


def status(data, item):
    decision, studio = item["decision"], item["studio"]
    if not item["selected"]:
        return "unselected"
    if not decision:
        return "review"
    if decision["kind"] == "skip":
        return "skipped"
    if studio.get("published"):
        return "published"
    if studio.get("scheduled"):
        if studio.get("uploaded"):
            return "scheduled"
        return "scheduled-blocked" if studio.get("problem") else "scheduled-uploading"
    if studio.get("save_pending"):
        return "reconcile"
    if data["action"] == "hold":
        return "held"
    if data["action"] == "schedule" and not future(decision["at"]):
        return "expired" if decision["at"] else "needs-slot"
    if studio.get("problem"):
        return "blocked"
    if studio.get("video_id"):
        return "resume"
    return "recover" if studio.get("started") else "upload"


def summary(data):
    rows = []
    for item in data["items"]:
        decision, studio = item["decision"] or {}, item["studio"]
        video_id = studio.get("video_id")
        rows.append({
            "id": item["id"], "number": item["number"], "files": item["files"],
            "title": decision.get("title", item["titles"][0]),
            "description": decision["description"] if "description" in decision else description(item, item["titles"][0]),
            "status": status(data, item), "slot": decision.get("at", item["at"]),
            "observed_at": studio.get("published_at") or studio.get("observed_at") or studio.get("scheduled"),
            "video_id": video_id, "link": f"https://youtu.be/{video_id}" if video_id else None,
            "problem": studio.get("problem"),
        })
    return {"wait_for_channel": data["action"] != "hold" and not data["channel_id"],
            "waiting_for": waiting(data), "channel_id": data["channel_id"],
            "action": data["action"], "items": rows}


def pending_items(data):
    return [item for item in data["items"] if item["selected"] and item["decision"] is None]


def review_card(data, item):
    return {"id": item["id"], "number": item["number"], "files": item["files"],
            "titles": item["titles"], "description": description(item, item["titles"][0]),
            "at": item["at"] if data["action"] != "now" else None, "tags": item["tags"]}


def read_only(args, data):
    if args.command in ("queue", "report"):
        return summary(data)
    pending = pending_items(data) if data["selection_done"] else []
    result = {"waiting_for": waiting(data)}
    if getattr(args, "all", False):
        result["cards"] = [review_card(data, item) for item in pending]
    else:
        result["card"] = review_card(data, pending[0]) if pending else None
    return result


def verify_files(item):
    for key, stamp in item["stamps"].items():
        path = Path(item["files"][key])
        require(path.is_file() and path.stat().st_size > 0 and file_stamp(path) == stamp,
                f"Файл изменился после подготовки карточки — {path}")


def find_item(data, identifier):
    item = next((item for item in data["items"] if item["id"] == identifier), None)
    require(item is not None and item["selected"], "Найди ролик в выбранной серии")
    return item


def configure(args, data):
    if args.channel is not None:
        value = channel(args.channel)
        if data["channel_id"] != value:
            require(not any(item["studio"].get("started") for item in data["items"]),
                    "Для другого канала после начала загрузки создай отдельную серию")
            if data["channel_id"] is not None:
                for item in data["items"]:
                    if not item["fixed_slot"]:
                        item["at"] = None
                        if item["decision"] and item["decision"]["kind"] == "approved":
                            item["decision"]["at"] = None
                            item["decision"]["slot_agreed"] = False
            data["channel_id"] = value
    if args.action is not None:
        data["action"] = args.action


def apply_decision(args, item):
    require(item["decision"] is None, "Решение уже записано. Для правки используй revise или reschedule")
    if args.skip:
        require(not item["studio"].get("started"), "Сначала проверь состояние начатой загрузки в Studio")
        item["decision"] = {"kind": "skip"}
        return
    verify_files(item)
    picked_title = item["titles"][args.option - 1] if args.option else title(args.title)
    item["decision"] = approval(item, picked_title, args.description, args.at, args.made_for_kids)
    if args.at is not None:
        item["at"], item["fixed_slot"] = item["decision"]["at"], True


def batch_decision_args(choice):
    fields = {"id", "option", "title", "skip", "description", "at", "made_for_kids"}
    require(choice.keys() <= fields, "В решении есть неизвестные поля")
    methods = choice.keys() & {"option", "title", "skip"}
    require(len(methods) == 1, "Укажи ровно одно поле option, title или skip")
    if "option" in methods:
        require(type(choice["option"]) is int and choice["option"] in (1, 2, 3),
                "Номер варианта должен быть от 1 до 3")
    if "skip" in methods:
        require(choice["skip"] is True and choice.keys() == {"id", "skip"},
                "Для пропуска передай только id и skip: true")
    for field in ("description", "at", "title"):
        if field in choice:
            require(isinstance(choice[field], str), f"Поле {field} должно быть строкой")
    if "made_for_kids" in choice:
        require(type(choice["made_for_kids"]) is bool, "Поле made_for_kids должно быть true или false")
    return argparse.Namespace(**{
        field: choice.get(field) for field in fields - {"id"}
    })


def apply_batch(data, choices):
    require(data["selection_done"], "Сначала выбери выпуски серии")
    require(isinstance(choices, list) and choices, "Передай непустой список решений")
    by_id = {}
    for choice in choices:
        require(isinstance(choice, dict) and isinstance(choice.get("id"), str) and choice["id"],
                "Укажи id в каждом решении")
        identifier = choice["id"]
        require(identifier not in by_id, f"{identifier}: укажи решение один раз")
        by_id[identifier] = choice
    pending = {item["id"]: item for item in pending_items(data)}
    extra = by_id.keys() - pending.keys()
    missing = pending.keys() - by_id.keys()
    require(not extra, "Нет ожидающих карточек для: " + ", ".join(sorted(extra)))
    require(not missing, "Не хватает решений для: " + ", ".join(sorted(missing)))
    for identifier, item in pending.items():
        try:
            apply_decision(batch_decision_args(by_id[identifier]), item)
        except (OSError, ValueError, TypeError) as error:
            raise ValueError(f"{identifier}: {error}") from error


def revise(args, data, item):
    require(not item["studio"].get("scheduled") and not item["studio"].get("published"),
            "Ролик уже запланирован или опубликован")
    require(not item["studio"].get("save_pending"), "Сначала сверь результат сохранения по ID в Studio")
    replacement = load_item(read_json(args.input), args.input.resolve().parent)
    require(replacement["id"] == item["id"] and replacement["number"] == item["number"],
            "В правке сохрани ID и номер")
    require(not any(other is not item and Path(other["files"]["video"]) == Path(replacement["files"]["video"])
                    for other in data["items"]), "Файл уже относится к другому ролику серии")
    if item["studio"].get("started"):
        require(item["studio"].get("video_id") and args.checked_draft,
                "Сначала найди и проверь закрытый черновик в Studio")
        require(Path(replacement["files"]["video"]) == Path(item["files"]["video"])
                and replacement["stamps"]["video"] == item["stamps"]["video"],
                "Загруженное видео заменить нельзя. Для новой версии отмени старую выкладку в Studio и создай отдельную серию")
    replacement["selected"] = item["selected"]
    replacement["studio"] = item["studio"]
    item.update(replacement)


def reschedule(args, item):
    require(item["decision"] and item["decision"]["kind"] == "approved", "Сначала согласуй текст")
    require(not item["studio"].get("scheduled") and not item["studio"].get("published"),
            "Ролик уже запланирован или опубликован")
    require(not item["studio"].get("save_pending"), "Сначала сверь результат сохранения по ID в Studio")
    require(not item["studio"].get("started") or args.checked_draft and item["studio"].get("video_id"),
            "Сначала сверь закрытый черновик в Studio")
    value = slot(args.at)
    require(future(value), "Указанный слот уже прошёл")
    item["decision"]["at"] = item["at"] = value
    item["decision"]["slot_agreed"] = True
    item["fixed_slot"] = True


def studio_command(args, data, item):
    command = args.command
    studio, decision = item["studio"], item["decision"]
    require(data["channel_id"] and data["channel_id"] == args.channel,
            "Канал Studio не совпадает с каналом назначения в журнале")
    if command in ("start", "before-save"):
        require(data["action"] != "hold", "выкладка отключена для этой серии")
        require(waiting(data) is None, "Сначала согласуй или пропусти все выбранные ролики")
        require(not studio.get("save_pending"), "Сначала сверь результат предыдущего сохранения по ID в Studio")
    require(decision and decision["kind"] == "approved", "Сначала согласуй этот ролик")
    if command not in ("uploaded", "published", "blocked"):
        require(not studio.get("scheduled") and not studio.get("published"),
                "Ролик уже запланирован или опубликован")
    if command in ("start", "before-save"):
        verify_files(item)
        if data["action"] == "schedule":
            require(decision["at"] is not None, "Укажи согласованный слот через reschedule")
            require(future(decision["at"]), "Слот уже прошёл. Согласуй новое время")
    if command == "start":
        video_id = studio.get("video_id")
        require(video_id or not studio.get("started"),
                "Загрузка уже начата. Сначала найди черновик в Studio")
        studio["started"] = True
        studio.pop("problem", None)
        return {**decision, "action": "resume" if video_id else "upload", "video_id": video_id,
                "channel_id": data["channel_id"], "release": data["action"], "files": item["files"],
                "tags": item["tags"],
                "comments_enabled": item["comments_enabled"] and not decision["made_for_kids"]}
    if command == "blocked":
        require(studio.get("started") and args.reason.strip(), "Укажи причину начатой загрузки из Studio")
        studio["problem"] = args.reason.strip()
        if args.at is not None:
            studio["observed_at"] = slot(args.at)
        return
    if command == "cancel-unsent":
        require(studio.get("started") and not studio.get("video_id"), "Загрузка уже имеет ID либо не запускалась")
        studio.clear()
        return
    require(studio.get("started"), "Сначала зафиксируй начало загрузки")
    video_id = args.video_id
    require(VIDEO_ID.fullmatch(video_id), "Укажи ID ролика YouTube из Studio")
    if command == "draft":
        require(studio.get("video_id", video_id) == video_id
                and not any(other is not item and other["studio"].get("video_id") == video_id
                            for other in data["items"]), "Этот ID относится к другому ролику")
        studio["video_id"] = video_id
        return
    require(studio.get("video_id") == video_id, "Сверь ID Studio и запиши его через draft")
    if command == "before-save":
        intent = {"release": data["action"], "at": decision["at"], "video_id": video_id,
                  "channel_id": data["channel_id"]}
        studio["save_pending"] = intent
        return intent
    if command == "unsaved":
        require(studio.get("save_pending"), "Нет незавершённого сохранения")
        studio.pop("save_pending")
        studio.pop("observed_at", None)
        studio.pop("problem", None)
        return
    if command == "scheduled":
        intent = studio.get("save_pending", {"release": data["action"], "at": decision["at"]})
        require(intent["release"] == "schedule", "Текущий режим серии — публикация сразу")
        observed = slot(args.at)
        require(intent["at"] and datetime.fromisoformat(observed) == datetime.fromisoformat(intent["at"]),
                "Studio сохранила другое время. Сверь дату, время и пояс")
        studio["scheduled"] = observed
        studio["uploaded"] = studio.get("uploaded", False) or not args.upload_in_progress
    elif command == "published":
        studio["published"] = studio["uploaded"] = True
        if args.at is not None:
            studio["published_at"] = slot(args.at)
    else:
        studio["uploaded"] = True
    if command in ("scheduled", "published"):
        studio.pop("save_pending", None)
        studio.pop("observed_at", None)
    studio.pop("problem", None)


def mutate(args, data):
    if args.command == "configure":
        return configure(args, data)
    if args.command == "select":
        return choose(data, args.numbers, read_json(args.slots) if args.slots else {})
    if args.command == "approve-batch":
        return apply_batch(data, read_json(args.input))
    item = find_item(data, args.item)
    if args.command == "decide":
        return apply_decision(args, item)
    if args.command == "revise":
        return revise(args, data, item)
    if args.command == "reschedule":
        return reschedule(args, item)
    return studio_command(args, data, item)


def parser():
    root = argparse.ArgumentParser(description="Журнал согласования и публикации YouTube")
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("init", "configure", "select", "review", "queue", "report", "decide", "approve-batch",
                 "revise", "reschedule", "start", "draft", "before-save", "scheduled", "uploaded", "published",
                 "blocked", "cancel-unsent", "unsaved"):
        command = commands.add_parser(name)
        command.add_argument("journal", type=Path)
        if name == "init":
            command.add_argument("--profile", type=Path, help="Channel ID default from the supplied JSON profile")
        if name in ("init", "revise", "approve-batch"):
            if name == "revise":
                command.add_argument("item")
                command.add_argument("--checked-draft", action="store_true")
            command.add_argument("input", type=Path)
        elif name == "configure":
            command.add_argument("--action", choices=ACTIONS)
            command.add_argument("--channel")
        elif name == "select":
            command.add_argument("numbers")
            command.add_argument("--slots", type=Path)
        elif name == "review":
            command.add_argument("--all", action="store_true")
        elif name == "decide":
            command.add_argument("item")
            choice = command.add_mutually_exclusive_group(required=True)
            choice.add_argument("--option", type=int, choices=(1, 2, 3))
            choice.add_argument("--title")
            choice.add_argument("--skip", action="store_true")
            command.add_argument("--description")
            command.add_argument("--at")
            command.add_argument("--made-for-kids", action=argparse.BooleanOptionalAction)
        elif name == "reschedule":
            command.add_argument("item")
            command.add_argument("--at", required=True)
            command.add_argument("--checked-draft", action="store_true")
        elif name not in ("queue", "report"):
            command.add_argument("item")
            command.add_argument("--channel", required=True)
            if name in ("draft", "before-save", "scheduled", "uploaded", "published", "unsaved"):
                command.add_argument("--video-id", required=True)
            if name == "scheduled":
                command.add_argument("--at", required=True)
                command.add_argument("--upload-in-progress", action="store_true")
            if name == "blocked":
                command.add_argument("--reason", required=True)
            if name in ("published", "blocked"):
                command.add_argument("--at")
    return root


def main():
    args = parser().parse_args()
    try:
        if args.command in ("review", "queue", "report"):
            show(read_only(args, read_journal(args.journal)))
            return
        with journal_lock(args.journal):
            if args.command == "init":
                show(initialize(args))
                return
            data = read_journal(args.journal)
            result = mutate(args, data)
            write_json(args.journal, data)
            show(result if result is not None else summary(data))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        sys.exit(f"YouTube: {error}")


if __name__ == "__main__":
    main()
