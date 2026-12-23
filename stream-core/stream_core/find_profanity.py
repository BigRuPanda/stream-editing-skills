import argparse
import json
import math
import re
import sys
import tempfile
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path


TOKEN = re.compile(r"[\w\u0300-\u036f]+(?:['‘’ʼ][\w\u0300-\u036f]+)*")
STRESS = re.compile(r"([а-яіїєґ][\u0306\u0308]?)[\u0300\u0301]+")
LETTERS = r"[а-яіїєґ]"
# Match whole tokens with explicit prefixes and inflections to avoid benign
# substrings such as страхуй and such words as бляха or гребля.
WORD_FORMS = tuple(re.compile(form, re.VERBOSE) for form in (
    rf"""
    # хуй / хуйня / охуеть
    (?:а|в|ви|вы|до|за|на|не|недо|ни|ні|о|об|от|пере|під|по|под|при|про|раз|рас|роз|с|у|від)?
    ху(?:й(?:(?:н|л|ч|ов){LETTERS}*)?|я(?:(?:к|л|р|с|ч){LETTERS}*|м[иі]?)?|ю(?:шк{LETTERS}*)?
        |[иї](?:(?:в|зм|л|н|ст|т|щ){LETTERS}*)?|[еє](?:в|л|н|р|сос|т|ц|ч|плет){LETTERS}*|ем|ли)
    """,
    rf"""
    # пизда / пиздец / спиздить
    (?:в|від|ви|вы|до|за|з|на|об|от|пере|під|по|под|при|про|раз|рас|роз|с|у)?п[иі]зд{LETTERS}*
    """,
    rf"""
    # ебать / ёбнутый / їбати
    (?:въ|в'|ви|вы|від'|взъ|до|долб[ао]|довбо|з'|за|изъ|мозго|на|надо|недо|объ?|отъ?
       |пере|під'|по|подъ?|подза|при|про|разъ?|роз'|съ|у)?
    (?:[еєії]б|й[ео]б)
    (?:а(?:[вєлмнстхш]{LETTERS}*|р(?:ь|я|ю|ем|ям(?:и)?|ях|і|ей)?)?|е(?:м|т|ш){LETTERS}*
       |ен(?:я(?:ми|т|та)?|ь|и(?:на|ще)?|ей|а)?|е|и(?:сь|ся|т{LETTERS}*|щ{LETTERS}*)?|ів
       |к[аеіиоу]{LETTERS}*|л[аеиіоу]{LETTERS}*|н[уів]{LETTERS}*|ов|ок|ом|он{LETTERS}*|очк{LETTERS}*|ош{LETTERS}*
       |сь|ся|у(?:сь|т{LETTERS}*|ч{LETTERS}*)?|ы(?:[вшр]{LETTERS}*)?|щ{LETTERS}+)?
    """,
    rf"""
    # блядь / блять / блядский
    (?:за|из|о|от|про|раз|с|у)?бля(?:[дт]ь?|д(?:ью|и|ей|[ая]м(?:и)?|ях
       |(?:ин|ищ|ов|ск|ств|ун|юг|юк){LETTERS}*))?|блеать
    """,
    rf"сук(?:а|ам|ами|ах|е|и|ой|ою|у)|суці|сучар{LETTERS}+",
    r"(?:cluster|mother|m[ou]tha|un)?fuck(?:s|ed|in(?:g)?|ers?|faces?|heads?|wits?|ups?)?",
    r"(?:bat|bull|dip|dog|horse|jack)?shit(?:s|ted|tin(?:g)?|ty|tier|tiest|ters?|heads?|holes?|shows?|storms?|faced)?",
    r"(?:arsehole|asshole|cocksucker|cunt|dickhead|twat|wanker)s?|bitch(?:es|ed|in(?:g)?|y)?",
))
WORD_TRANSLATION = str.maketrans("ё‘’ʼ", "е'''")
SPELLING_VARIANTS = dict.fromkeys(("бля", "бляд", "блят", "блять", "блеать"), "блядь")
NON_PROFANE = {"пиздач", "пиздача", "пиздачу", "пиздачем", "пиздаче", "хуйхай", "хуйхань", "хуйхэ"}


@dataclass(frozen=True)
class Candidate:
    start: float
    end: float
    word: str
    context: str
    confidence: float | None
    key: str
    window: int

    def as_record(self):
        record = {"in": self.start, "out": self.end, "word": self.word, "context": self.context}
        if self.confidence is not None:
            record["confidence"] = self.confidence
        return record


def normalized_word(word):
    decomposed = unicodedata.normalize("NFKD", word).casefold()
    return unicodedata.normalize("NFC", STRESS.sub(r"\1", decomposed)).translate(WORD_TRANSLATION)


def match_key(word, extra_words):
    normalized = normalized_word(word)
    base = normalized.removesuffix("'s")
    if base not in NON_PROFANE and any(pattern.fullmatch(base) for pattern in WORD_FORMS):
        if base.endswith(("fuckin", "shittin", "bitchin")):
            return base + "g"
        return SPELLING_VARIANTS.get(base, base)
    return normalized if normalized in extra_words else None


def load_word_list(path):
    extra_words = set()
    if path is None:
        return extra_words
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        word = line.strip()
        if word and not word.startswith("#"):
            if not TOKEN.fullmatch(word):
                raise ValueError(f"{path}:{line_number}: expected one word")
            extra_words.add(normalized_word(word))
    return extra_words


def is_number(value):
    if type(value) is int:
        return -sys.float_info.max <= value <= sys.float_info.max
    return type(value) is float and math.isfinite(value)


def read_transcript(path, window, extra_words):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        raise ValueError(f"{path}: expected a transcript with a segments array")
    source = data.get("source")
    if source is not None and (not isinstance(source, str) or not source.strip()):
        raise ValueError(f"{path}: expected a source filename")

    matches = []
    for number, segment in enumerate(data["segments"], 1):
        if not isinstance(segment, dict):
            raise ValueError(f"{path}: expected an object for segment {number}")
        words = segment.get("words")
        if words is None:
            continue
        if not isinstance(words, list):
            raise ValueError(f"{path}: expected a words array in segment {number}")
        context = segment.get("text")
        context = context.strip() if isinstance(context, str) else ""
        for item in words:
            if not isinstance(item, dict):
                raise ValueError(f"{path}: expected word objects in segment {number}")
            start, end, value = (item.get(field) for field in ("start", "end", "text"))
            if not (is_number(start) and is_number(end) and 0 <= start < end and isinstance(value, str)):
                continue
            confidence = item.get("probability")
            if not is_number(confidence) or not 0 <= confidence <= 1:
                confidence = None
            for token in TOKEN.finditer(value.strip(" \t\r\n'‘’ʼ")):
                word = token.group().strip("ʼ")
                key = match_key(word, extra_words)
                if key is not None:
                    matches.append(Candidate(start, end, word, context or value.strip(), confidence, key, window))
    return source, matches


def time_order(candidate):
    return candidate.start, candidate.end, candidate.word, candidate.context, candidate.window


def overlap_score(candidates):
    shared = min(item.end for item in candidates) - max(item.start for item in candidates)
    if shared < max(item.end - item.start for item in candidates) / 2:
        return 0
    span = max(item.end for item in candidates) - min(item.start for item in candidates)
    return shared / span


def deduplicate(candidates):
    ordered = sorted(candidates, key=time_order)
    active_by_word = defaultdict(list)
    pairs = []
    for index, candidate in enumerate(ordered):
        active = active_by_word[candidate.key]
        active[:] = [earlier for earlier in active if ordered[earlier].end > candidate.start]
        for earlier in active:
            previous = ordered[earlier]
            if previous.window != candidate.window:
                score = overlap_score((previous, candidate))
                if score:
                    pairs.append((-score, earlier, index))
        active.append(index)

    # Reconcile the strongest overlaps first. A group can contain only one word
    # per window, and every member must still share substantial time with the group.
    group_ids = list(range(len(ordered)))
    groups = {index: [index] for index in group_ids}
    for _, left, right in sorted(pairs):
        left, right = group_ids[left], group_ids[right]
        if left == right:
            continue
        combined = groups[left] + groups[right]
        members = [ordered[index] for index in combined]
        if len({item.window for item in members}) == len(members) and overlap_score(members):
            for index in groups[right]:
                group_ids[index] = left
            groups[left] = combined
            del groups[right]

    def preference(index):
        candidate = ordered[index]
        return candidate.confidence if candidate.confidence is not None else -1, len(candidate.context)

    return sorted((ordered[max(group, key=preference)] for group in groups.values()), key=time_order)


def main():
    parser = argparse.ArgumentParser(description="Find possible profanity in local transcripts for editorial review")
    parser.add_argument("transcripts", nargs="+", type=Path, help="Transcript JSON files from one media source")
    parser.add_argument("--output", required=True, type=Path, help="Output JSON with source-time word candidates")
    parser.add_argument("--word-list", type=Path, help="UTF-8 list of extra exact words, one per line")
    args = parser.parse_args()

    transcripts = sorted({path.resolve(strict=True) for path in args.transcripts})
    output = args.output.resolve()
    word_list = args.word_list.resolve(strict=True) if args.word_list else None
    if output in transcripts or output == word_list:
        raise ValueError("--output must differ from every input file")
    extra_words = load_word_list(word_list)
    source = None
    candidates = []
    for window, path in enumerate(transcripts):
        window_source, matches = read_transcript(path, window, extra_words)
        if window_source is not None:
            if source is not None and window_source != source:
                raise ValueError(f"{path}: all windows must come from the same source")
            source = window_source
        candidates.extend(matches)

    results = [candidate.as_record() for candidate in deduplicate(candidates)]
    content = json.dumps({"source": source, "candidates": results}, ensure_ascii=False, indent=2) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stream-profanity-", dir=output.parent) as temp:
        staged = Path(temp) / "candidates.json"
        staged.write_text(content, encoding="utf-8")
        staged.replace(output)
    print(f"Saved {len(results)} profanity candidates to {output}")


if __name__ == "__main__":
    if __package__:
        from .cli_text import configure_text_streams
    else:
        from cli_text import configure_text_streams
    configure_text_streams()
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"find_profanity: {error}")
