"""YouTube copy for local packages and the publication journal. No media or network I/O."""
import json
import re
import sys
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from . import read_json


def load_profile(path):
    if path is None:
        return {}
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("Expected a channel profile object")
    for kind in ("shorts", "highlights"):
        if not isinstance(data.get(kind, {}), dict):
            raise ValueError(f"Invalid profile section: {kind}")
    if not isinstance(data.get("footer", ""), str):
        raise ValueError("Invalid footer")
    validate_tags(data.get("tags", []))
    return data


def title(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 100
            or re.search(r"[<>\x00-\x1f\r\n]", value)):
        raise ValueError("Укажи однострочный заголовок до 100 знаков без < и >")
    return value


def description(value):
    if not isinstance(value, str) or len(value) > 5000 or "<" in value or ">" in value:
        raise ValueError("Описание должно содержать до 5000 знаков без < и >")
    return value


def _tag_cost(tag):
    if not isinstance(tag, str) or not tag.strip() or not tag.isprintable() or "," in tag or tag.startswith("#"):
        raise ValueError(f"Ожидается тег Studio отдельной строкой без запятых и начального #: {tag!r}")
    return len(tag) + (2 if " " in tag else 0)


def validate_tags(values):
    if not isinstance(values, list):
        raise ValueError("Ожидается список тегов Studio")
    length = max(0, len(values)-1) + sum(_tag_cost(v) for v in values)
    if length > 500:
        raise ValueError(f"Теги Studio занимают {length} знаков при лимите 500")
    return values


def tags(values, mandatory=None, *, exact=False):
    """Preserve the ranked order, reserving room for mandatory tags first."""
    if type(exact) is not bool:
        raise ValueError("tags_exact must be boolean")
    if exact:
        return validate_tags(values)
    fixed = validate_tags([] if mandatory is None else mandatory)
    if not isinstance(values, list):
        raise ValueError("Ожидается список тегов")
    used, result, omitted = set(), [], []
    budget = 500
    for raw in [*fixed, *values]:
        if not isinstance(raw, str):
            raise ValueError("Тег должен быть строкой")
        value = " ".join(raw.split())
        cost = _tag_cost(value) + bool(result)
        if value.casefold() in used:
            continue
        used.add(value.casefold())
        if cost > budget:
            omitted.append(value)
            continue
        result.append(value)
        budget -= cost
    if omitted:
        print("Не вошли в бюджет тегов: " + ", ".join(omitted), file=sys.stderr)
    return result


def hashtags(values):
    if not isinstance(values, list) or not all(isinstance(v, str) and re.fullmatch(r"#\w+", v) for v in values):
        raise ValueError("Передай hashtags списком хэштегов без пробелов")
    return values


def title_options(values):
    if not isinstance(values, list) or len(values) != 3:
        raise ValueError("Укажи три варианта названия")
    return [title(t).strip() for t in values]


def _join(*parts):
    return "\n\n".join(p for p in parts if p)


def full_description(card, selected):
    body = card["description"]
    return description(_join(selected, body) if card.get("prepend_title") else body)


def _card(titles, body, keywords, prepend):
    if type(prepend) is not bool:
        raise ValueError("prepend_title must be boolean")
    result = dict(titles=title_options(titles), description=description(body), tags=validate_tags(keywords),
                  prepend_title=prepend)
    for option in result["titles"]:
        full_description(result, option)
    return result


def short_settings(profile):
    count = profile.get("shorts", {}).get("youtube_title_hashtag_count", 0)
    if type(count) is not int or count < 0:
        raise ValueError("Invalid youtube_title_hashtag_count")
    return dict(tags=profile.get("tags", []), youtube_title_hashtag_count=count)


def short_card(recipe, footer, settings=None):
    settings = settings or {}
    if not isinstance(footer, str):
        raise ValueError("Зафиксируй подпись или пустую строку")
    alternatives = recipe.get("title_variants")
    if not isinstance(alternatives, list):
        raise ValueError("Укажи title_variants")
    titles = title_options([recipe.get("title"), *alternatives])
    raw = hashtags(recipe.get("hashtags"))
    count = recipe.get("youtube_title_hashtag_count", settings.get("youtube_title_hashtag_count", 0))
    if type(count) is not int or not 0 <= count <= len(raw):
        raise ValueError("Для суффикса названия укажи нужные хэштеги в начале hashtags")
    body = recipe.get("description")
    if not isinstance(body, str) or not body.strip():
        raise ValueError("Добавь короткий анонс клипа")
    body = body.strip()
    if any(re.search(r"(?<!\w)#\w+", re.sub(r"https?://\S+", "", s))
           for s in [body, *(titles if count else [])]):
        raise ValueError("Перенеси хэштеги в hashtags")
    if count:
        first, _, tail = body.partition("\n")
        if first.strip() == titles[0]:
            body = tail.strip()
        if not body:
            raise ValueError("Добавь текст после заголовка")
        titles = [" ".join([t, *raw[:count]]) for t in titles]
    keywords = tags(recipe.get("tags", []), settings.get("tags"), exact=recipe.get("tags_exact", False))
    if not keywords and not recipe.get("tags_exact"):
        raise ValueError("Добавь теги Studio")
    return _card(titles, _join(body, footer, " ".join(raw[count:])), keywords, bool(count))


def long_body(episode):
    """Build the body independently of the title; keep credits even for direct submission."""
    body = episode.get("description","")
    if not isinstance(body,str):
        raise ValueError("Expected a text description")
    body = body.strip()
    if episode.get("prepend_title") and body.partition("\n")[0].strip() == episode["titles"][0]:
        body = body.partition("\n")[2].strip()
    urls = _rows(episode, "source_videos")
    if any(not re.fullmatch(r"https?://\S+", url) for url in urls):
        raise ValueError("Укажи прямые ссылки в source_videos")
    sources = "\n".join("Оригинал видео — " + url for url in urls if url not in body.split())
    credits = [r for r in _rows(episode, "music_credits") if r not in body.splitlines()]
    music = "\n".join(["Музыка", *credits]) if credits else ""
    return _join(body, sources, music)


def long_card(episode, footer, chapters):
    suffix = " ".join(hashtags(episode.get("hashtags", [])))
    return _card(episode["titles"], _join(long_body(episode), footer, chapters, suffix),
                 episode["tags"], episode.get("prepend_title", False))


def to_text(card, kind):
    names = "\n".join(f"{i}. {t}" for i, t in enumerate(card["titles"], 1))
    body = "Описание\n" + full_description(card, card["titles"][0])
    keywords = "Теги\n" + ", ".join(card["tags"])
    if kind == "shorts":
        return _join("Названия\n" + names, body, keywords) + "\n"
    if kind == "highlights":
        return _join("Варианты названия\n" + names, keywords, body) + "\n"
    raise ValueError("Unknown format")


def chapter_text(episode, rate):
    """Use the final edit clock. Keep technical notes out of the upload copy."""
    fps = Fraction(rate)
    end = int(episode["frames"] / fps)
    last = -(-episode["frames"] // fps) - 1
    chapters = []
    for row in episode.get("chapters", []):
        t = min(round(row["at"] / fps), last)
        if not chapters or t > chapters[-1][0]:
            chapters.append((t, row["title"]))
    times = [n for n, _ in chapters] + [end]
    points = [r["at"] for r in episode.get("chapters", [])] + [episode["frames"]]
    eligible = (len(chapters) >= 3 and all(b-a >= 10 for a,b in zip(times,times[1:]))
                and all(b-a >= 10*fps for a,b in zip(points,points[1:])))
    def label(t):
        h, rem = divmod(int(t), 3600)
        minutes, sec = divmod(rem, 60)
        return (f"{h}:{minutes:02}:" if h else f"{minutes:02}:") + f"{sec:02}"
    return "\n".join(f"{label(t)} {name}" for t,name in chapters), eligible


def _rows(data, key):
    rows = data.get(key, [])
    if not isinstance(rows, list) or any(not isinstance(s,str) or not s.strip()
                                        or "\n" in s or "\r" in s for s in rows):
        raise ValueError(f"Expected {key} as a list of non-empty lines")
    return list(dict.fromkeys(s.strip() for s in rows))


def prepare_plan(plan, profile):
    """Materialize channel defaults in an editable long-form copy before submission."""
    from .material_select import check_editorial_fields
    check_editorial_fields(plan, *plan.get('episodes', []))
    prepared = deepcopy(plan)
    if not prepared.get("episodes"):
        raise ValueError("Передай карту выпусков с episodes")
    footer = prepared.setdefault("description_footer", profile.get("footer", ""))
    if not isinstance(footer, str):
        raise ValueError("Invalid description_footer")
    for ep in prepared["episodes"]:
        ep["titles"] = title_options(ep["titles"])
        ep["tags"] = tags(ep.get("tags", []), profile.get("tags"), exact=ep.get("tags_exact",False))
        ep.setdefault("prepend_title", profile.get("highlights", {}).get("prepend_title", False))
        ep.setdefault("description", "")
        # Keep structured credits editable. The final timeline materializes them once.
        if ep["prepend_title"] and ep["description"].partition("\n")[0].strip() == ep["titles"][0]:
            ep["description"] = ep["description"].partition("\n")[2].strip()
        long_card(ep, footer, "")
    return prepared


def save_plan(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def for_package(timeline, *, episode=None):
    """Use the exact proposal produced by the selected export."""
    from .package import check_schema
    check_schema(timeline)
    row = episode if episode is not None else timeline
    if not isinstance(row.get("publication"), dict):
        raise ValueError("Missing publication card for selected package")
    return deepcopy(row["publication"])


def configure(commands):
    p = commands.add_parser("metadata", help="Prepare a new working map or read package publication cards")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--plan", type=Path)
    src.add_argument("--timeline", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--profile", type=Path)
    p.add_argument("--id", action="append")


def command(args):
    profile = load_profile(args.profile)
    if args.plan:
        if not args.out or args.id or args.out.resolve().parent != args.plan.resolve().parent:
            raise ValueError("Для карты нужен новый --out рядом с исходной картой, без --id")
        prepared = prepare_plan(read_json(args.plan), profile)
        save_plan(args.out, prepared)
        return args.out
    if args.out or args.profile:
        raise ValueError("Use --profile and --out only when preparing a plan")
    timeline = read_json(args.timeline)
    ids = set(args.id or [])
    rows = []
    for ep in timeline.get("episodes", [timeline]):
        if ids and ep["id"] not in ids:
            continue
        if "episodes" in timeline:
            card = for_package(timeline,episode=ep)
        else:
            recipe = read_json(args.timeline.with_name("edit.json"))
            if recipe["id"] != ep["id"]:
                raise ValueError("Clip ID mismatch")
            card = for_package(timeline)
        rows.append(dict(id=ep["id"],**card))
    if not rows or ids - {r["id"] for r in rows}:
        raise ValueError("Unknown ID for package")
    return json.dumps(rows,ensure_ascii=False,indent=2)
