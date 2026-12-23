"""YouTube Shorts package adapter. The shared formatter owns copy and limits."""
from runtime import read_json
from stream_core.metadata import short_card, to_text


def prepare_publication(recipe, manifest):
    card = short_card(recipe, manifest["description_footer"], manifest.get("publication_settings"))
    manifest["publication"] = card
    return to_text(card, "shorts")


def format_publication(recipe, footer):
    return to_text(short_card(recipe, footer), "shorts")


def check_publication(folder, manifest):
    if "description_footer" not in manifest:
        raise ValueError("Missing description footer in package")
    recipe = read_json(folder / "edit.json")
    expected = short_card(recipe, manifest["description_footer"], manifest.get("publication_settings"))
    if manifest.get("publication") != expected:
        raise ValueError(f'{manifest["id"]}: предложение публикации отличается от карты и подписи.')
    actual = (folder / "publication.txt").read_bytes().decode("utf-8-sig")
    wanted = to_text(expected, "shorts")
    if actual != wanted:
        raise ValueError(f'{manifest["id"]}: publication.txt отличается от карты и подписи.')
